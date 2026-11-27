"""Stateless domain service for decisions, superseding chains, decision search, and HITL grilling packs."""

from __future__ import annotations

from sqlmodel import Session

from wr.commons.errors import ConflictError, NotFoundError, ValidationError
from wr.commons.markdown import extract_query_keywords
from wr.commons.types import (
    DecisionStatus,
    EntityKind,
    LinkType,
    SearchEntityKind,
    SearchResultKind,
    utc_now_iso,
)
from wr.database.meta_repository import meta_repository
from wr.modules.decisions.core.models import (
    Decision,
    DecisionCreateInput,
    DecisionStub,
    DecisionSupersedeResult,
    GrillPack,
    LinkedDecision,
)
from wr.modules.decisions.database.decision_repository import decision_repository
from wr.modules.decisions.database.tables import DecisionRow
from wr.modules.docs.public import LinkedSectionGist, LinkEntry, RankedSearchHit, SearchHit, doc_service
from wr.modules.tickets.public import Ticket, ticket_service

_DECISION_COUNTER_KEY = "last_decision_id"
_MAX_GRILL_LINKED_DECISIONS = 6
_MAX_GRILL_LINKED_SECTIONS = 6
_MAX_GRILL_SEARCH_HITS = 5


class DecisionService:
    """Stateless service managing monotonic decisions, supersede links, decision FTS5, and grilling packs."""

    def record_decision(
        self: DecisionService,
        session: Session,
        payload: DecisionCreateInput,
    ) -> Decision:
        """Allocate the next `D#` identifier, persist an active decision, and link evidence."""
        clean_summary = payload.summary.strip()
        if not clean_summary:
            raise ValidationError(
                "Decision summary cannot be empty.",
                hint='Pass `--summary "Short decision statement"`.',
            )

        source_ticket: Ticket | None = None
        if payload.ticket_public_id:
            source_ticket = ticket_service.require_ticket_by_public_id(session, payload.ticket_public_id)

        next_number = meta_repository.allocate_next_counter(session, _DECISION_COUNTER_KEY)
        decision_id = f"D{next_number}"
        now = utc_now_iso()

        row = DecisionRow(
            id=decision_id,
            summary=clean_summary,
            detail=payload.detail.strip(),
            status=DecisionStatus.ACTIVE.value,
            superseded_by=None,
            topic=payload.topic.strip(),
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
    ) -> DecisionSupersedeResult:
        """Mark an existing decision as superseded by another decision or a freshly created one."""
        normalized_old = old_decision_id.strip().upper()
        old_row = decision_repository.get_by_id(session, normalized_old)
        if old_row is None:
            raise NotFoundError(
                f"Decision '{normalized_old}' not found.",
                hint="Run `wr resume` to view active decision IDs.",
            )

        has_by = bool(by_decision_id and by_decision_id.strip())
        has_replacement = bool(replacement_summary and replacement_summary.strip())
        if has_by == has_replacement:
            raise ValidationError(
                "Provide exactly one of `--by <D#>` or `--replacement-summary <TEXT>`.",
                hint=f'Example: `wr supersede {normalized_old} --replacement-summary "Updated choice"`.',
            )

        created_new = False
        if has_by:
            normalized_new = (by_decision_id or "").strip().upper()
            if normalized_new == normalized_old:
                raise ValidationError(
                    "A decision cannot supersede itself.",
                    hint="Pass a different decision ID to `--by`.",
                )
            new_row = decision_repository.get_by_id(session, normalized_new)
            if new_row is None:
                raise NotFoundError(
                    f"Replacement decision '{normalized_new}' not found.",
                    hint="Create it first with `wr decide` or use `--replacement-summary`.",
                )
            replacement_id = new_row.id
            replacement_text = new_row.summary
        else:
            new_decision = self.record_decision(
                session,
                DecisionCreateInput(
                    summary=(replacement_summary or "").strip(),
                    detail=replacement_detail.strip(),
                    topic=(replacement_topic if replacement_topic is not None else old_row.topic),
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

        old_row.status = DecisionStatus.SUPERSEDED.value
        old_row.superseded_by = replacement_id
        old_row.updated_at = utc_now_iso()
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

    def search_decisions(
        self: DecisionService,
        session: Session,
        *,
        query: str,
        limit: int = 5,
    ) -> list[RankedSearchHit]:
        """Search active decisions using `D#` ID boost and `decisions_fts` BM25."""
        matches = decision_repository.search_active_decisions(session, raw_query=query, limit=limit)
        return [
            RankedSearchHit(
                hit=SearchHit(
                    entity_kind=SearchEntityKind.DECISION,
                    id=match.decision_id,
                    kind=SearchResultKind.DECISION,
                    heading=match.heading,
                    gist=match.gist,
                    section_id=None,
                    token_est=match.token_est,
                ),
                rank=match.rank,
            )
            for match in matches
        ]

    def build_grill_pack(
        self: DecisionService,
        session: Session,
        *,
        ticket_public_id: str | None = None,
        full: bool = False,
    ) -> GrillPack:
        """Assemble a compact HITL grilling bundle around a target or open grilling ticket."""
        open_grilling = ticket_service.list_open_grilling_stubs(session)

        target_ticket: Ticket | None = None
        if ticket_public_id:
            target_ticket = ticket_service.require_ticket_by_public_id(session, ticket_public_id)
        elif open_grilling:
            target_ticket = ticket_service.get_ticket_by_public_id(session, open_grilling[0].public_id)

        active_rows = decision_repository.list_by_status(session, DecisionStatus.ACTIVE)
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
            active_by_id = {row.id: row for row in active_rows}
            dec_limit = len(linked_ids) if full else _MAX_GRILL_LINKED_DECISIONS
            for dec_id in linked_ids:
                row = active_by_id.get(dec_id)
                if row is None:
                    continue
                linked_decision_ids.add(row.id)
                linked_decisions.append(
                    LinkedDecision(id=row.id, summary=row.summary, detail=row.detail, topic=row.topic)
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
            topic_words = set(row.topic.lower().split()) if row.topic else set()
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
        )


decision_service = DecisionService()
