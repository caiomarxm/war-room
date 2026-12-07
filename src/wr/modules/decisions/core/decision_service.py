"""Stateless domain service for decisions, strict topics, superseding chains, conflicts, and grilling packs."""

from __future__ import annotations

import difflib

from sqlmodel import Session

from wr.commons.errors import ConflictError, NotFoundError, ValidationError
from wr.commons.limits import MAX_DECISION_SUMMARY_CHARS, enforce_max_length
from wr.commons.markdown import extract_query_keywords, normalize_slug
from wr.commons.types import (
    DecisionStatus,
    EntityKind,
    LinkType,
    RuleScope,
    SearchEntityKind,
    SearchResultKind,
    utc_now_iso,
)
from wr.database.meta_repository import meta_repository
from wr.modules.decisions.core.models import (
    Decision,
    DecisionCreateInput,
    DecisionListResult,
    DecisionReadResult,
    DecisionStub,
    DecisionSupersedeResult,
    DecisionTopic,
    DecisionTopicAddResult,
    DecisionTopicListResult,
    DecisionTopicMergeResult,
    GrillPack,
    LinkedDecision,
)
from wr.modules.decisions.database.decision_repository import decision_repository
from wr.modules.decisions.database.tables import DecisionRow, DecisionTopicRow
from wr.modules.docs.public import LinkedSectionGist, LinkEntry, RankedSearchHit, SearchHit, doc_service
from wr.modules.rules.public import rule_service
from wr.modules.tickets.public import Ticket, ticket_service

_DECISION_COUNTER_KEY = "last_decision_id"
_MAX_GRILL_LINKED_DECISIONS = 6
_MAX_GRILL_LINKED_SECTIONS = 6
_MAX_GRILL_SEARCH_HITS = 5


class DecisionService:
    """Stateless service managing strict topics, monotonic decisions, conflicts, and grilling packs."""

    def resolve_topic(
        self: DecisionService,
        session: Session,
        raw_topic: str,
        *,
        new_topic: bool = False,
    ) -> str:
        """Normalize and validate a decision topic against `decision_topics` (or register with `new_topic`)."""
        if not raw_topic or not raw_topic.strip():
            return ""
        slug = normalize_slug(raw_topic)
        if not slug:
            raise ValidationError(
                f"Invalid decision topic '{raw_topic}'.",
                hint="Use alphanumeric words separated by dashes (e.g. `storage`, `api-auth`).",
            )
        existing = decision_repository.get_topic(session, slug)
        if existing is not None:
            return slug
        if new_topic:
            decision_repository.save_topic(
                session,
                DecisionTopicRow(slug=slug, description="", created_at=utc_now_iso()),
            )
            return slug

        registered = [row.slug for row in decision_repository.list_topics(session)]
        closest = difflib.get_close_matches(slug, registered, n=3, cutoff=0.4)
        suggestion = f" Did you mean '{closest[0]}'?" if closest else ""
        existing_str = ", ".join(registered) if registered else "(none registered yet)"
        raise ValidationError(
            f"Unknown decision topic '{slug}'.{suggestion} Existing topics: {existing_str}.",
            hint=f"Pass `--new-topic` to register '{slug}', or run `wr decision topics` to inspect topics.",
        )

    def list_topics(self: DecisionService, session: Session) -> DecisionTopicListResult:
        """Return all registered topics with their active decision counts."""
        rows = decision_repository.list_topics(session)
        counts = decision_repository.count_active_by_topic(session)
        return DecisionTopicListResult(
            topics=[
                DecisionTopic(
                    slug=row.slug,
                    description=row.description,
                    active_count=counts.get(row.slug, 0),
                    created_at=row.created_at,
                )
                for row in rows
            ]
        )

    def add_topic(
        self: DecisionService,
        session: Session,
        *,
        slug: str,
        description: str = "",
    ) -> DecisionTopicAddResult:
        """Register a canonical decision topic explicitly (idempotent if already registered)."""
        norm = normalize_slug(slug)
        if not norm:
            raise ValidationError(
                f"Invalid decision topic '{slug}'.",
                hint="Pass a slug such as `storage` or `api-auth`.",
            )
        existing = decision_repository.get_topic(session, norm)
        counts = decision_repository.count_active_by_topic(session)
        if existing is not None:
            if description.strip() and existing.description != description.strip():
                existing.description = description.strip()
                decision_repository.save_topic(session, existing)
            return DecisionTopicAddResult(
                topic=DecisionTopic(
                    slug=existing.slug,
                    description=existing.description,
                    active_count=counts.get(existing.slug, 0),
                    created_at=existing.created_at,
                ),
                already_existed=True,
            )

        row = decision_repository.save_topic(
            session,
            DecisionTopicRow(slug=norm, description=description.strip(), created_at=utc_now_iso()),
        )
        return DecisionTopicAddResult(
            topic=DecisionTopic(
                slug=row.slug,
                description=row.description,
                active_count=counts.get(row.slug, 0),
                created_at=row.created_at,
            ),
            already_existed=False,
        )

    def merge_topics(
        self: DecisionService,
        session: Session,
        *,
        old_slug: str,
        new_slug: str,
    ) -> DecisionTopicMergeResult:
        """Atomically merge `old_slug` into `new_slug`, rewriting decisions and deleting `old_slug`."""
        norm_old = normalize_slug(old_slug)
        norm_new = normalize_slug(new_slug)
        if not norm_old or not norm_new:
            raise ValidationError(
                "Both old and new topic slugs must be non-empty.",
                hint="Example: `wr decision topics merge old-topic canonical-topic`.",
            )
        if norm_old == norm_new:
            raise ValidationError(
                f"Cannot merge topic '{norm_old}' into itself.",
                hint="Pass two distinct topic slugs.",
            )
        if decision_repository.get_topic(session, norm_old) is None:
            raise NotFoundError(
                f"Decision topic '{norm_old}' not found.",
                hint="Run `wr decision topics` to list registered topics.",
            )

        if decision_repository.get_topic(session, norm_new) is None:
            decision_repository.save_topic(
                session,
                DecisionTopicRow(slug=norm_new, description="", created_at=utc_now_iso()),
            )
        moved = decision_repository.rewrite_topic(session, old_slug=norm_old, new_slug=norm_new)
        decision_repository.delete_topic(session, norm_old)
        return DecisionTopicMergeResult(old_slug=norm_old, new_slug=norm_new, decisions_moved=moved)

    def record_decision(
        self: DecisionService,
        session: Session,
        payload: DecisionCreateInput,
    ) -> Decision:
        """Allocate the next `D#` identifier, validate topic/conflicts, persist, and link evidence."""
        clean_summary = payload.summary.strip()
        if not clean_summary:
            raise ValidationError(
                "Decision summary cannot be empty.",
                hint='Example: `wr decision add "Use SQLite WAL" --topic storage --new-topic`.',
            )
        enforce_max_length(clean_summary, limit=MAX_DECISION_SUMMARY_CHARS, field="Decision summary")

        canonical_topic = self.resolve_topic(session, payload.topic, new_topic=payload.new_topic)

        source_ticket: Ticket | None = None
        if payload.ticket_public_id:
            source_ticket = ticket_service.require_ticket_by_public_id(session, payload.ticket_public_id)

        conflict_targets: list[str] = []
        for raw_conflict in payload.contradicts:
            norm_conflict = raw_conflict.strip().upper()
            if not norm_conflict:
                continue
            target_row = decision_repository.get_by_id(session, norm_conflict)
            if target_row is None:
                raise NotFoundError(
                    f"Conflicting decision '{norm_conflict}' not found.",
                    hint="Run `wr decision list` to see valid decision IDs.",
                )
            if target_row.id not in conflict_targets:
                conflict_targets.append(target_row.id)

        next_number = meta_repository.allocate_next_counter(session, _DECISION_COUNTER_KEY)
        decision_id = f"D{next_number}"
        now = utc_now_iso()

        row = DecisionRow(
            id=decision_id,
            summary=clean_summary,
            detail=payload.detail.strip(),
            status=DecisionStatus.ACTIVE.value,
            superseded_by=None,
            topic=canonical_topic,
            source_ticket_id=source_ticket.id if source_ticket is not None else None,
            created_at=now,
            updated_at=now,
        )
        saved = decision_repository.save_row(session, row)

        if source_ticket is not None:
            doc_service.record_link(
                session,
                src_kind=EntityKind.DECISION,
                src_id=decision_id,
                dst_kind=EntityKind.TICKET,
                dst_id=source_ticket.public_id,
                link_type=LinkType.EVIDENCE,
            )

        for conflict_id in conflict_targets:
            doc_service.record_link(
                session,
                src_kind=EntityKind.DECISION,
                src_id=decision_id,
                dst_kind=EntityKind.DECISION,
                dst_id=conflict_id,
                link_type=LinkType.CONTRADICTS,
            )

        citation_text = f"{saved.summary}\n{saved.detail}".strip()
        doc_service.record_citations_from_prose(
            session,
            src_kind=EntityKind.DECISION,
            src_id=decision_id,
            content=citation_text,
            known_ticket_ids=ticket_service.list_all_ticket_public_ids(session),
        )

        return self._to_model(saved)

    def mark_decision_superseded(
        self: DecisionService,
        session: Session,
        *,
        old_decision_id: str,
        by_decision_id: str | None = None,
        replacement_summary: str | None = None,
        replacement_detail: str = "",
        replacement_topic: str | None = None,
        new_topic: bool = False,
    ) -> DecisionSupersedeResult:
        """Mark an existing decision superseded, recording `valid_until` and `invalidated_at`."""
        normalized_old = old_decision_id.strip().upper()
        old_row = decision_repository.get_by_id(session, normalized_old)
        if old_row is None:
            raise NotFoundError(
                f"Decision '{normalized_old}' not found.",
                hint="Run `wr decision list` to view active decision IDs.",
            )

        has_by = bool(by_decision_id and by_decision_id.strip())
        has_replacement = bool(replacement_summary and replacement_summary.strip())
        if has_by == has_replacement:
            raise ValidationError(
                "Provide either `<new_id>` or `--summary <TEXT>`, not both.",
                hint=f'Example: `wr decision supersede {normalized_old} --summary "Updated choice"`.',
            )

        created_new = False
        if has_by:
            normalized_new = (by_decision_id or "").strip().upper()
            if normalized_new == normalized_old:
                raise ValidationError(
                    "A decision cannot supersede itself.",
                    hint="Pass a different decision ID.",
                )
            new_row = decision_repository.get_by_id(session, normalized_new)
            if new_row is None:
                raise NotFoundError(
                    f"Replacement decision '{normalized_new}' not found.",
                    hint="Create it first with `wr decision add` or use `--summary`.",
                )
            replacement_id = new_row.id
            replacement_text = new_row.summary
        else:
            effective_topic = replacement_topic if replacement_topic is not None else old_row.topic
            effective_new_topic = new_topic if replacement_topic is not None else bool(old_row.topic)
            new_decision = self.record_decision(
                session,
                DecisionCreateInput(
                    summary=(replacement_summary or "").strip(),
                    detail=replacement_detail.strip(),
                    topic=effective_topic,
                    new_topic=effective_new_topic,
                ),
            )
            replacement_id = new_decision.id
            replacement_text = new_decision.summary
            created_new = True

        if old_row.status == DecisionStatus.SUPERSEDED.value and old_row.superseded_by != replacement_id:
            raise ConflictError(
                f"Decision '{normalized_old}' was already superseded by '{old_row.superseded_by}'.",
                hint=f"Supersede '{old_row.superseded_by}' instead.",
            )

        now = utc_now_iso()
        old_row.status = DecisionStatus.SUPERSEDED.value
        old_row.superseded_by = replacement_id
        old_row.valid_until = now
        old_row.invalidated_at = now
        old_row.updated_at = now
        decision_repository.save_row(session, old_row)

        doc_service.record_link(
            session,
            src_kind=EntityKind.DECISION,
            src_id=replacement_id,
            dst_kind=EntityKind.DECISION,
            dst_id=normalized_old,
            link_type=LinkType.SUPERSEDES,
        )

        return DecisionSupersedeResult(
            superseded_id=normalized_old,
            replaced_by_id=replacement_id,
            replacement_summary=replacement_text,
            created_new_decision=created_new,
        )

    def list_decisions(
        self: DecisionService,
        session: Session,
        *,
        topic: str | None = None,
        recent: int | None = None,
        query: str | None = None,
        include_history: bool = False,
    ) -> DecisionListResult:
        """List decisions filtered by optional topic, search query, recency, and history visibility."""
        if recent is not None and recent < 1:
            raise ValidationError("`--recent` must be at least 1.", hint="Pass `--recent 10`.")

        if query and query.strip():
            matched_pairs = decision_repository.search_decisions(
                session,
                raw_query=query.strip(),
                limit=200,
                include_history=include_history,
            )
            rows = [row for row, _rank in matched_pairs]
            if not rows:
                q_low = query.strip().lower()
                candidates = (
                    decision_repository.list_all(session)
                    if include_history
                    else decision_repository.list_by_status(session, DecisionStatus.ACTIVE)
                )
                rows = [
                    r
                    for r in candidates
                    if q_low in r.summary.lower()
                    or q_low in r.detail.lower()
                    or q_low in r.topic.lower()
                    or q_low == r.id.lower()
                ]
        else:
            rows = (
                decision_repository.list_all(session)
                if include_history
                else decision_repository.list_by_status(session, DecisionStatus.ACTIVE)
            )

        if topic and topic.strip():
            norm_topic = normalize_slug(topic)
            rows = [row for row in rows if row.topic == norm_topic]

        if recent is not None:
            rows = sorted(rows, key=lambda r: int(r.id[1:]) if r.id[1:].isdigit() else 0, reverse=True)[:recent]

        return DecisionListResult(
            decisions=[self._to_model(row) for row in rows],
            include_history=include_history,
        )

    def get_decision_read_result(
        self: DecisionService,
        session: Session,
        decision_id: str,
        *,
        include_history: bool = False,
    ) -> DecisionReadResult | None:
        """Build a rich `DecisionReadResult` surfacing live supersession truth and `contradicts` partners."""
        row = decision_repository.get_by_id(session, decision_id.strip().upper())
        if row is None:
            return None

        decision = self._to_model(row)
        chain: list[Decision] = [decision]
        current_truth: Decision | None = None

        visited: set[str] = {decision.id}
        cursor = row
        while cursor.superseded_by and cursor.superseded_by not in visited:
            nxt = decision_repository.get_by_id(session, cursor.superseded_by)
            if nxt is None:
                break
            visited.add(nxt.id)
            nxt_model = self._to_model(nxt)
            chain.append(nxt_model)
            cursor = nxt

        if decision.status == DecisionStatus.SUPERSEDED and len(chain) > 1:
            current_truth = chain[-1]

        conflicts = self.list_conflicting_decisions(session, decision.id)

        return DecisionReadResult(
            decision=decision,
            current_truth=current_truth,
            supersession_chain=chain if (include_history or len(chain) > 1) else [],
            conflicts=conflicts,
            include_history=include_history,
        )

    def list_conflicting_decisions(self: DecisionService, session: Session, decision_id: str) -> list[Decision]:
        """Return all partner decisions linked via outbound or inbound `contradicts` edges."""
        norm_id = decision_id.strip().upper()
        outbound, inbound = doc_service.list_links_for_entity(
            session,
            entity_kind=EntityKind.DECISION,
            entity_id=norm_id,
            cap=100,
        )
        partner_ids: list[str] = []
        seen: set[str] = {norm_id}
        for link in outbound:
            if (
                link.link_type == LinkType.CONTRADICTS
                and link.dst_kind == EntityKind.DECISION
                and link.dst_id not in seen
            ):
                seen.add(link.dst_id)
                partner_ids.append(link.dst_id)
        for link in inbound:
            if (
                link.link_type == LinkType.CONTRADICTS
                and link.src_kind == EntityKind.DECISION
                and link.src_id not in seen
            ):
                seen.add(link.src_id)
                partner_ids.append(link.src_id)

        partners: list[Decision] = []
        for pid in partner_ids:
            row = decision_repository.get_by_id(session, pid)
            if row is not None:
                partners.append(self._to_model(row))
        return partners

    def search_decisions(
        self: DecisionService,
        session: Session,
        *,
        query: str,
        limit: int = 5,
        include_history: bool = False,
    ) -> list[RankedSearchHit]:
        """Search decisions using `D#` ID boost and `decisions_fts` BM25 with live hydration."""
        matches = decision_repository.search_decisions(
            session,
            raw_query=query,
            limit=limit,
            include_history=include_history,
        )
        return [
            RankedSearchHit(
                hit=SearchHit(
                    entity_kind=SearchEntityKind.DECISION,
                    id=row.id,
                    kind=SearchResultKind.DECISION,
                    status=row.status,
                    superseded_by=row.superseded_by,
                    heading=row.topic or row.id,
                    gist=row.summary,
                    section_id=None,
                    token_est=max(1, (len(row.summary) + len(row.detail)) // 4),
                ),
                rank=rank,
            )
            for row, rank in matches
        ]

    def build_grill_pack(
        self: DecisionService,
        session: Session,
        *,
        ticket_public_id: str | None = None,
        full: bool = False,
    ) -> GrillPack:
        """Assemble a compact HITL grilling bundle with `grilling` rules and conflict/supersession awareness."""
        open_grilling = ticket_service.list_open_grilling_stubs(session)
        grilling_rules = rule_service.list_active_rules_for_scope(session, RuleScope.GRILLING)

        target_ticket: Ticket | None = None
        if ticket_public_id:
            target_ticket = ticket_service.require_ticket_by_public_id(session, ticket_public_id)
        elif open_grilling:
            target_ticket = ticket_service.get_ticket_by_public_id(session, open_grilling[0].public_id)

        active_rows = decision_repository.list_by_status(session, DecisionStatus.ACTIVE)
        all_rows_by_id = {row.id: row for row in decision_repository.list_all(session)}
        linked_decisions: list[LinkedDecision] = []
        linked_decision_ids: set[str] = set()
        search_hits: list[SearchHit] = []
        linked_sections: list[LinkedSectionGist] = []

        if target_ticket is not None:
            outbound, inbound = doc_service.list_links_for_entity(
                session,
                entity_kind=EntityKind.TICKET,
                entity_id=target_ticket.public_id,
            )
            alias_out, alias_in = doc_service.list_links_for_entity(
                session,
                entity_kind=EntityKind.DOC,
                entity_id=target_ticket.public_id,
            )
            linked_ids = self._extract_linked_decision_ids(outbound + alias_out, inbound + alias_in)
            dec_limit = len(linked_ids) if full else _MAX_GRILL_LINKED_DECISIONS
            for dec_id in linked_ids:
                row = all_rows_by_id.get(dec_id)
                if row is None or row.status == DecisionStatus.ARCHIVED.value:
                    continue
                linked_decision_ids.add(row.id)
                conflict_stubs = [
                    DecisionStub(id=c.id, summary=c.summary, topic=c.topic)
                    for c in self.list_conflicting_decisions(session, row.id)
                ]
                linked_decisions.append(
                    LinkedDecision(
                        id=row.id,
                        summary=row.summary,
                        detail=row.detail,
                        topic=row.topic,
                        superseded_by=row.superseded_by,
                        conflicts=conflict_stubs,
                    )
                )
                if len(linked_decisions) >= dec_limit:
                    break

            seed_text = f"{target_ticket.question} {target_ticket.title}".strip()
            keyword_query = extract_query_keywords(seed_text)
            hit_limit = 10 if full else _MAX_GRILL_SEARCH_HITS
            if keyword_query:
                ranked = doc_service.search_sections(session, query=keyword_query, limit=hit_limit) + (
                    self.search_decisions(session, query=keyword_query, limit=hit_limit + len(linked_decision_ids))
                )
                ranked.sort(key=lambda item: (item.rank, item.hit.id, item.hit.section_id or 0))
                search_hits = [
                    item.hit
                    for item in ranked
                    if not (item.hit.entity_kind == SearchEntityKind.DECISION and item.hit.id in linked_decision_ids)
                ][:hit_limit]

            section_limit = 20 if full else _MAX_GRILL_LINKED_SECTIONS
            linked_sections = doc_service.list_linked_doc_section_gists(
                session,
                entity_kind=EntityKind.TICKET,
                entity_id=target_ticket.public_id,
                limit=section_limit,
            )

        active_decisions = self._prioritize_decisions_for_ticket(
            active_rows,
            target_ticket,
            linked_ids=linked_decision_ids,
            limit=None if full else 15,
        )

        return GrillPack(
            target_ticket=target_ticket,
            open_grilling_tickets=open_grilling,
            rules=grilling_rules,
            linked_decisions=linked_decisions,
            active_decisions=active_decisions,
            search_hits=search_hits,
            linked_sections=linked_sections,
        )

    def get_decision_by_id(self: DecisionService, session: Session, decision_id: str) -> Decision | None:
        """Return a decision domain model by `D#`, or None when not found."""
        row = decision_repository.get_by_id(session, decision_id.strip().upper())
        return self._to_model(row) if row is not None else None

    def list_active_decisions(self: DecisionService, session: Session, *, limit: int | None = None) -> list[Decision]:
        """Return all `active` decisions ordered numerically, optionally capped to `limit`."""
        rows = decision_repository.list_by_status(session, DecisionStatus.ACTIVE)
        models = [self._to_model(row) for row in rows]
        return models[:limit] if limit is not None else models

    def list_active_decision_stubs(
        self: DecisionService,
        session: Session,
        *,
        limit: int | None = 15,
    ) -> list[DecisionStub]:
        """Return up to `limit` compact stubs of active decisions."""
        rows = decision_repository.list_by_status(session, DecisionStatus.ACTIVE)
        capped = rows if limit is None else rows[:limit]
        return [DecisionStub(id=row.id, summary=row.summary, topic=row.topic) for row in capped]

    def count_active_decisions(self: DecisionService, session: Session) -> int:
        """Return total count of active decisions."""
        return len(decision_repository.list_by_status(session, DecisionStatus.ACTIVE))

    def list_all_decisions(self: DecisionService, session: Session) -> list[Decision]:
        """Return every decision stored in the war room."""
        return [self._to_model(row) for row in decision_repository.list_all(session)]

    def mark_decision_archived(self: DecisionService, session: Session, decision_id: str) -> Decision:
        """Transition a superseded unprotected decision to `archived` during cleanse archival."""
        row = decision_repository.get_by_id(session, decision_id.strip().upper())
        if row is None:
            raise NotFoundError(f"Decision '{decision_id}' not found.")
        row.status = DecisionStatus.ARCHIVED.value
        row.updated_at = utc_now_iso()
        saved = decision_repository.save_row(session, row)
        return self._to_model(saved)

    @staticmethod
    def _extract_linked_decision_ids(outbound: list[LinkEntry], inbound: list[LinkEntry]) -> list[str]:
        """Return unique decision IDs referenced by either outbound or inbound link edges."""
        ids: list[str] = []
        seen: set[str] = set()
        for link in outbound:
            if link.dst_kind == EntityKind.DECISION and link.dst_id not in seen:
                seen.add(link.dst_id)
                ids.append(link.dst_id)
        for link in inbound:
            if link.src_kind == EntityKind.DECISION and link.src_id not in seen:
                seen.add(link.src_id)
                ids.append(link.src_id)
        return ids

    @staticmethod
    def _prioritize_decisions_for_ticket(
        rows: list[DecisionRow],
        target_ticket: Ticket | None,
        *,
        linked_ids: set[str] | None = None,
        limit: int | None = 15,
    ) -> list[DecisionStub]:
        """Put linked decisions first, then topic-word overlap, keeping active decisions ordered."""
        if target_ticket is None:
            capped = rows if limit is None else rows[:limit]
            return [DecisionStub(id=row.id, summary=row.summary, topic=row.topic) for row in capped]

        ticket_words = set(extract_query_keywords(f"{target_ticket.title} {target_ticket.question}").lower().split())
        linked = linked_ids or set()

        def relevance_key(row: DecisionRow) -> tuple[int, int, str]:
            is_linked = 0 if row.id in linked else 1
            topic_words = set(row.topic.lower().replace("-", " ").split()) if row.topic else set()
            overlap = len(ticket_words & topic_words)
            return (is_linked, -overlap, row.id)

        ordered = sorted(rows, key=relevance_key)
        capped = ordered if limit is None else ordered[:limit]
        return [DecisionStub(id=row.id, summary=row.summary, topic=row.topic) for row in capped]

    @staticmethod
    def _to_model(row: DecisionRow) -> Decision:
        """Convert a `DecisionRow` persistence record into a Pydantic `Decision` model."""
        return Decision(
            id=row.id,
            summary=row.summary,
            detail=row.detail,
            status=DecisionStatus(row.status),
            superseded_by=row.superseded_by,
            topic=row.topic,
            source_ticket_id=row.source_ticket_id,
            created_at=row.created_at,
            updated_at=row.updated_at,
            valid_until=row.valid_until,
            invalidated_at=row.invalidated_at,
        )


decision_service = DecisionService()
