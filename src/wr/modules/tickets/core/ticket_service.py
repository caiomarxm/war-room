"""Stateless domain service for tickets, dependency edges, deferral/wake, ready queue, and atomic claiming."""

from __future__ import annotations

from sqlmodel import Session

from wr.commons.errors import ConflictError, NotFoundError, ValidationError
from wr.commons.limits import MAX_TICKET_QUESTION_CHARS, enforce_max_length
from wr.commons.markdown import allocate_unique_slug, compute_text_hash
from wr.commons.similarity import reject_near_duplicate
from wr.commons.ticket_modes import execution_mode_for_type, resolve_execution_mode
from wr.commons.types import (
    TICKET_TYPE_PRIORITY,
    EntityKind,
    SearchEntityKind,
    SearchResultKind,
    TicketEdgeType,
    TicketStatus,
    TicketType,
    UntilKind,
    utc_now_iso,
)
from wr.modules.docs.public import RankedSearchHit, SearchHit, doc_service
from wr.modules.rules.public import rule_service
from wr.modules.tickets.core.models import (
    ReadyTicketsResult,
    Ticket,
    TicketClaimResult,
    TicketCloseDecisionResult,
    TicketCloseResult,
    TicketCreateInput,
    TicketCreateResult,
    TicketDeferResult,
    TicketEdge,
    TicketListItem,
    TicketListResult,
    TicketReadResult,
    TicketReopenResult,
    TicketStub,
    TicketUnclaimResult,
)
from wr.modules.tickets.database.tables import TicketRow
from wr.modules.tickets.database.ticket_repository import ticket_repository


class TicketService:
    """Stateless service orchestrating ticket lifecycle, deferral/auto-wake, edges, and priority scheduling."""

    def add_ticket(
        self: TicketService,
        session: Session,
        payload: TicketCreateInput,
    ) -> TicketCreateResult:
        """Create a ticket in a chosen phase (or deferred with `until`), attach edges, and index citations.

        Requires exactly one of `phase` / `until`; refuses near-duplicate active tickets unless `force`.
        """
        clean_title = payload.title.strip()
        if not clean_title:
            raise ValidationError("Ticket title cannot be empty.", hint='Pass `--title "Short task title"`.')
        enforce_max_length(payload.question.strip(), limit=MAX_TICKET_QUESTION_CHARS, field="Ticket question")

        until_kind, until_target = self._resolve_placement(session, payload)
        if not payload.force:
            active = ticket_repository.list_tickets_by_statuses(
                session, [TicketStatus.OPEN, TicketStatus.IN_PROGRESS, TicketStatus.DEFERRED]
            )
            reject_near_duplicate(
                clean_title, [(row.public_id, row.title) for row in active], noun="ticket", show_cmd="wr read"
            )

        public_id = self._allocate_public_id(session, clean_title, explicit_id=payload.public_id)
        mode = resolve_execution_mode(payload.ticket_type, payload.execution_mode)

        source_fog_id = (payload.source_fog_id or "").strip() or None
        if source_fog_id:
            from wr.modules.fog.public import fog_service

            fog_service.get_fog(session, source_fog_id)

        blocks_targets = [self._require_ticket_row(session, target_id) for target_id in payload.blocks]
        blocked_by_targets = [self._require_ticket_row(session, target_id) for target_id in payload.blocked_by]
        discovered_target = (
            self._require_ticket_row(session, payload.discovered_from) if payload.discovered_from else None
        )

        now = utc_now_iso()
        initial_status = TicketStatus.DEFERRED.value if until_kind is not None else TicketStatus.OPEN.value
        row = TicketRow(
            public_id=public_id,
            title=clean_title,
            ticket_type=payload.ticket_type.value,
            status=initial_status,
            question=payload.question.strip(),
            answer="",
            created_at=now,
            token_budget_hint=payload.token_budget_hint,
            execution_mode=mode.value,
            source_fog_id=source_fog_id,
            until_kind=until_kind.value if until_kind is not None else None,
            until_target=until_target,
            deferred_at=now if until_kind is not None else None,
        )
        created = ticket_repository.save_row(session, row)
        created_id = int(created.id or 0)

        edges_added = 0
        for target in blocks_targets:
            target_id = int(target.id or 0)
            if target_id == created_id:
                raise ValidationError("A ticket cannot block itself.", hint="Pass a different target ticket ID.")
            ticket_repository.add_edge(
                session,
                from_ticket_id=created_id,
                to_ticket_id=target_id,
                edge_type=TicketEdgeType.BLOCKS,
            )
            edges_added += 1

        for blocker in blocked_by_targets:
            blocker_id = int(blocker.id or 0)
            if blocker_id == created_id:
                raise ValidationError("A ticket cannot be blocked by itself.", hint="Pass a different blocker ID.")
            ticket_repository.add_edge(
                session,
                from_ticket_id=blocker_id,
                to_ticket_id=created_id,
                edge_type=TicketEdgeType.BLOCKS,
            )
            edges_added += 1

        if discovered_target is not None:
            parent_id = int(discovered_target.id or 0)
            ticket_repository.add_edge(
                session,
                from_ticket_id=created_id,
                to_ticket_id=parent_id,
                edge_type=TicketEdgeType.DISCOVERED_FROM,
            )
            edges_added += 1

        if created.question:
            doc_service.record_citations_from_prose(
                session,
                src_kind=EntityKind.TICKET,
                src_id=created.public_id,
                content=created.question,
                known_ticket_ids=self.list_all_ticket_public_ids(session),
            )

        hint = None
        if until_kind is None and not blocked_by_targets:
            hint = f"Nothing blocks it. If it waits on a ticket: `wr ticket defer {created.public_id} --until <id>`."
        return TicketCreateResult(
            public_id=created.public_id,
            title=created.title,
            ticket_type=TicketType(created.ticket_type),
            status=TicketStatus(created.status),
            edges_added=edges_added,
            until_kind=UntilKind(created.until_kind) if created.until_kind else None,
            until_target=created.until_target,
            hint=hint,
        )

    def _resolve_placement(
        self: TicketService,
        session: Session,
        payload: TicketCreateInput,
    ) -> tuple[UntilKind | None, str | None]:
        """Turn `phase` / `until` into a deferral gate; the current phase means open now (no gate)."""
        from wr.modules.rooms.public import room_service

        has_phase = bool(payload.phase and payload.phase.strip())
        has_until = bool(payload.until and payload.until.strip())
        current = room_service.get_room(session).phase
        if has_phase == has_until:
            problem = "Pass --phase or --until, not both." if has_phase else "Pick where this ticket goes."
            raise ValidationError(
                problem,
                hint=(
                    f"--phase {current} to work on it now, --phase <later-phase>, or --until <ticket|phase>. "
                    "Search for overlap first (`wr search`), and add --blocked-by <id> if it waits on another ticket."
                ),
            )
        if has_phase:
            phase = room_service.resolve_phase(session, payload.phase or "", new_phase=payload.new_phase)
            return (None, None) if phase == current else (UntilKind.PHASE, phase)
        return room_service.resolve_until_target(session, payload.until or "", new_phase=payload.new_phase)

    def defer_ticket(
        self: TicketService,
        session: Session,
        *,
        public_id: str,
        until: str,
        new_phase: bool = False,
    ) -> TicketDeferResult:
        """Defer an open, in-progress, or already-deferred ticket until a phase or another active ticket."""
        from wr.modules.rooms.public import room_service

        row = self._require_ticket_row(session, public_id)
        if row.status in (TicketStatus.CLOSED.value, TicketStatus.ARCHIVED.value):
            raise ConflictError(
                f"Ticket '{row.public_id}' is {row.status} and cannot be deferred.",
                hint="Only open, in_progress, or deferred tickets can be deferred.",
            )

        until_kind, until_target = room_service.resolve_until_target(
            session,
            until,
            new_phase=new_phase,
            self_ticket_id=row.public_id,
        )
        now = utc_now_iso()
        row.status = TicketStatus.DEFERRED.value
        row.assignee = None
        row.claimed_at = None
        row.until_kind = until_kind.value
        row.until_target = until_target
        row.deferred_at = now
        saved = ticket_repository.save_row(session, row)
        return TicketDeferResult(
            public_id=saved.public_id,
            title=saved.title,
            status=TicketStatus.DEFERRED,
            until_kind=until_kind,
            until_target=until_target,
            deferred_at=saved.deferred_at or now,
        )

    def wake_by_target(
        self: TicketService,
        session: Session,
        *,
        until_kind: UntilKind,
        until_target: str,
    ) -> list[str]:
        """Wake all deferred tickets gated on `(until_kind, until_target)` back to `open`."""
        rows = ticket_repository.list_deferred_by_target(session, until_kind=until_kind, until_target=until_target)
        woken: list[str] = []
        for row in rows:
            row.status = TicketStatus.OPEN.value
            row.until_kind = None
            row.until_target = None
            row.deferred_at = None
            ticket_repository.save_row(session, row)
            woken.append(row.public_id)
        return woken

    def claim_ticket(
        self: TicketService,
        session: Session,
        *,
        public_id: str,
        assignee: str,
    ) -> TicketClaimResult:
        """Atomically claim an `open`, unclaimed ticket and auto-inject active rules for its type."""
        clean_id = public_id.strip()
        clean_assignee = assignee.strip()
        if not clean_assignee:
            raise ValidationError("Assignee cannot be empty.", hint="Pass `--assignee <name>`.")

        claimed_at = utc_now_iso()
        claimed_row = ticket_repository.claim_open_ticket_atomically(
            session,
            public_id=clean_id,
            assignee=clean_assignee,
            claimed_at=claimed_at,
        )
        if claimed_row is not None:
            t_type = TicketType(claimed_row.ticket_type)
            scoped_rules = rule_service.list_active_rules_for_ticket_type(session, t_type)
            return TicketClaimResult(
                public_id=claimed_row.public_id,
                title=claimed_row.title,
                ticket_type=t_type,
                status=TicketStatus(claimed_row.status),
                assignee=claimed_row.assignee or clean_assignee,
                claimed_at=claimed_row.claimed_at or claimed_at,
                question=claimed_row.question,
                rules=scoped_rules,
            )

        existing = ticket_repository.get_by_public_id(session, clean_id)
        if existing is None:
            raise NotFoundError(
                f"Ticket '{clean_id}' not found.",
                hint="Run `wr ready` to see available open tickets.",
            )
        raise ConflictError(
            f"Ticket '{clean_id}' cannot be claimed (status='{existing.status}', assignee='{existing.assignee}').",
            hint="Run `wr ready` to pick an unclaimed open ticket.",
        )

    def close_ticket(
        self: TicketService,
        session: Session,
        *,
        public_id: str,
        answer: str = "",
        decide_summary: str | None = None,
        decide_detail: str | None = None,
        decide_topic: str = "",
        decide_new_topic: bool = False,
        out_what: str | None = None,
        out_why: str | None = None,
    ) -> TicketCloseResult:
        """Close a ticket, optionally record D#/O#, and auto-wake deferred items gated on this ticket."""
        has_decide = bool(decide_summary and decide_summary.strip())
        has_out = bool((out_what and out_what.strip()) or (out_why and out_why.strip()))
        if has_decide and has_out:
            raise ValidationError(
                "Provide only one of `--decide` or `--out` when closing a ticket.",
                hint="Close with an answer only, or add a decision, or mark out of scope.",
            )

        row = self._require_ticket_row(session, public_id)
        cleaned_answer = answer.strip()

        if row.status == TicketStatus.CLOSED.value:
            existing_hash = compute_text_hash(row.answer)
            incoming_hash = compute_text_hash(cleaned_answer)
            if existing_hash == incoming_hash:
                return TicketCloseResult(
                    public_id=row.public_id,
                    title=row.title,
                    status=TicketStatus.CLOSED,
                    closed_at=row.closed_at or utc_now_iso(),
                    answer=row.answer,
                    idempotent=True,
                )
            raise ConflictError(
                f"Ticket '{row.public_id}' is already closed with a different answer.",
                hint="Inspect it with `wr read <public_id>` before making changes.",
            )

        now = utc_now_iso()
        row.status = TicketStatus.CLOSED.value
        row.closed_at = now
        row.until_kind = None
        row.until_target = None
        row.deferred_at = None
        if cleaned_answer:
            row.answer = cleaned_answer
        saved = ticket_repository.save_row(session, row)

        if saved.answer:
            doc_service.record_citations_from_prose(
                session,
                src_kind=EntityKind.TICKET,
                src_id=saved.public_id,
                content=saved.answer,
                known_ticket_ids=self.list_all_ticket_public_ids(session),
            )

        decision_result: TicketCloseDecisionResult | None = None
        out_entry_id: str | None = None
        if has_decide:
            from wr.modules.decisions.public import DecisionCreateInput, decision_service

            effective_detail = (decide_detail if decide_detail is not None else cleaned_answer).strip()
            created = decision_service.record_decision(
                session,
                DecisionCreateInput(
                    summary=(decide_summary or "").strip(),
                    detail=effective_detail,
                    topic=decide_topic,
                    new_topic=decide_new_topic,
                    ticket_public_id=saved.public_id,
                ),
            )
            decision_result = TicketCloseDecisionResult(decision_id=created.id, summary=created.summary)
        elif has_out:
            from wr.modules.out.public import out_service

            if out_what and out_what.strip() and out_why and out_why.strip():
                resolved_what = out_what.strip()
                resolved_why = out_why.strip()
            elif out_what and out_what.strip():
                resolved_what = saved.title
                resolved_why = out_what.strip()
            else:
                resolved_what = saved.title
                resolved_why = (out_why or "").strip()

            out_created = out_service.add_from_ticket_close(
                session,
                what=resolved_what,
                why=resolved_why,
                ticket_public_id=saved.public_id,
            )
            out_entry_id = out_created.id

        woken_tickets = self.wake_by_target(session, until_kind=UntilKind.TICKET, until_target=saved.public_id)
        from wr.modules.fog.public import fog_service

        woken_fog = fog_service.wake_by_target(session, until_kind=UntilKind.TICKET, until_target=saved.public_id)

        return TicketCloseResult(
            public_id=saved.public_id,
            title=saved.title,
            status=TicketStatus.CLOSED,
            closed_at=saved.closed_at or now,
            answer=saved.answer,
            idempotent=False,
            decision=decision_result,
            out_entry_id=out_entry_id,
            woken_tickets=woken_tickets,
            woken_fog=woken_fog,
        )

    def list_tickets(
        self: TicketService,
        session: Session,
        *,
        include_all_statuses: bool = False,
        deferred_only: bool = False,
        status_filters: list[TicketStatus] | None = None,
        type_filters: list[TicketType] | None = None,
    ) -> TicketListResult:
        """Return tickets filtered by status and type for `wr ticket list`."""
        if status_filters:
            statuses = status_filters
        elif deferred_only:
            statuses = [TicketStatus.DEFERRED]
        elif include_all_statuses:
            statuses = list(TicketStatus)
        else:
            statuses = [TicketStatus.OPEN, TicketStatus.IN_PROGRESS]

        rows = ticket_repository.list_tickets_by_statuses(session, statuses)
        if type_filters:
            allowed_types = {ticket_type.value for ticket_type in type_filters}
            rows = [row for row in rows if row.ticket_type in allowed_types]

        blocker_map = self._blocker_public_ids_by_ticket_id(session)
        items = [
            TicketListItem(
                public_id=row.public_id,
                title=row.title,
                ticket_type=TicketType(row.ticket_type),
                status=TicketStatus(row.status),
                assignee=row.assignee,
                execution_mode=execution_mode_for_type(TicketType(row.ticket_type), row.execution_mode),
                blocked_by=blocker_map.get(int(row.id or 0), []),
                until_kind=UntilKind(row.until_kind) if row.until_kind else None,
                until_target=row.until_target,
            )
            for row in rows
        ]
        return TicketListResult(tickets=items)

    def reopen_ticket(
        self: TicketService,
        session: Session,
        *,
        public_id: str,
        reason: str = "",
    ) -> TicketReopenResult:
        """Reopen a `closed` ticket, clearing assignee metadata and optionally appending a reopen note."""
        clean_reason = reason.strip()

        row = self._require_ticket_row(session, public_id)
        if row.status == TicketStatus.ARCHIVED.value:
            raise ConflictError(
                f"Ticket '{row.public_id}' is archived and cannot be reopened.",
                hint="Archived tickets are historical; create a new ticket instead.",
            )
        if row.status != TicketStatus.CLOSED.value:
            raise ConflictError(
                f"Ticket '{row.public_id}' cannot be reopened (status='{row.status}').",
                hint="Only closed tickets can be reopened.",
            )

        row.status = TicketStatus.OPEN.value
        row.assignee = None
        row.claimed_at = None
        row.closed_at = None
        row.folded_phase = None
        if clean_reason:
            row.answer = self._append_ticket_lifecycle_note(row.answer, label="Reopened", reason=clean_reason)
        saved = ticket_repository.save_row(session, row)
        return TicketReopenResult(
            public_id=saved.public_id,
            title=saved.title,
            status=TicketStatus(saved.status),
            answer=saved.answer,
        )

    def unclaim_ticket(
        self: TicketService,
        session: Session,
        *,
        public_id: str,
        reason: str | None = None,
    ) -> TicketUnclaimResult:
        """Return an `in_progress` ticket to `open`, clearing assignee metadata."""
        row = self._require_ticket_row(session, public_id)
        if row.status != TicketStatus.IN_PROGRESS.value:
            raise ConflictError(
                f"Ticket '{row.public_id}' cannot be unclaimed (status='{row.status}').",
                hint="Only in_progress tickets can be unclaimed.",
            )

        row.status = TicketStatus.OPEN.value
        row.assignee = None
        row.claimed_at = None
        if reason and reason.strip():
            row.answer = self._append_ticket_lifecycle_note(row.answer, label="Unclaimed", reason=reason.strip())
        saved = ticket_repository.save_row(session, row)
        return TicketUnclaimResult(
            public_id=saved.public_id,
            title=saved.title,
            status=TicketStatus(saved.status),
            answer=saved.answer,
        )

    def find_unblocked_ready_tickets(self: TicketService, session: Session) -> ReadyTicketsResult:
        """Return all unblocked `open` tickets ordered strictly by workflow type priority (never deferred)."""
        rows = ticket_repository.find_open_unblocked_tickets(session)
        sorted_rows = sorted(
            rows,
            key=lambda row: (TICKET_TYPE_PRIORITY[TicketType(row.ticket_type)], int(row.id or 0)),
        )
        return ReadyTicketsResult(tickets=[self._to_stub(row) for row in sorted_rows])

    def search_tickets(
        self: TicketService,
        session: Session,
        *,
        query: str,
        limit: int = 5,
        include_history: bool = False,
    ) -> list[RankedSearchHit]:
        """Search tickets via exact ID boost + `tickets_fts` BM25 with live authority hydration."""
        matches = ticket_repository.search_tickets(
            session,
            raw_query=query,
            limit=limit,
            include_history=include_history,
        )
        return [
            RankedSearchHit(
                hit=SearchHit(
                    entity_kind=SearchEntityKind.TICKET,
                    id=row.public_id,
                    kind=SearchResultKind.TICKET,
                    status=row.status,
                    until_target=row.until_target,
                    heading=f"{row.ticket_type}/{row.status}",
                    gist=row.title,
                    section_id=None,
                    token_est=max(1, (len(row.title) + len(row.question) + len(row.answer)) // 4),
                ),
                rank=rank,
            )
            for row, rank in matches
        ]

    def fold_closed(self: TicketService, session: Session, *, phase: str) -> int:
        """Fold closed tickets not yet folded into `phase` (called when the phase changes)."""
        return ticket_repository.fold_closed(session, phase=phase)

    def count_closed_by_fold(self: TicketService, session: Session) -> dict[str | None, int]:
        """Closed ticket counts per folded phase; key None = closed in the current phase."""
        return ticket_repository.count_closed_by_fold(session)

    def count_folded_matches(self: TicketService, session: Session, *, query: str) -> dict[str, int]:
        """Folded closed tickets matching `query`, counted per phase."""
        return ticket_repository.count_folded_matches(session, raw_query=query)

    def get_ticket_by_public_id(self: TicketService, session: Session, public_id: str) -> Ticket | None:
        """Return a ticket domain model by `public_id`, or None when absent."""
        row = ticket_repository.get_by_public_id(session, public_id.strip())
        return self._to_model(row) if row is not None else None

    def get_ticket_read_result(
        self: TicketService,
        session: Session,
        public_id: str,
        *,
        include_history: bool = False,
    ) -> TicketReadResult | None:
        """Return a `TicketReadResult` with auto-injected scoped rules for `ticket.ticket_type`."""
        ticket = self.get_ticket_by_public_id(session, public_id)
        if ticket is None:
            return None
        scoped_rules = rule_service.list_active_rules_for_ticket_type(session, ticket.ticket_type)
        return TicketReadResult(ticket=ticket, rules=scoped_rules, include_history=include_history)

    def require_ticket_by_public_id(self: TicketService, session: Session, public_id: str) -> Ticket:
        """Return a ticket domain model by `public_id` or raise `NotFoundError`."""
        return self._to_model(self._require_ticket_row(session, public_id))

    def count_open_tickets(self: TicketService, session: Session) -> int:
        """Count tickets currently in the `open` state."""
        return ticket_repository.count_tickets_by_status(session, TicketStatus.OPEN)

    def list_deferred_tickets(self: TicketService, session: Session) -> list[TicketStub]:
        """Return compact stubs for all `deferred` tickets."""
        rows = ticket_repository.list_tickets_by_statuses(session, [TicketStatus.DEFERRED])
        return [self._to_stub(row) for row in rows]

    def list_active_ticket_stubs(self: TicketService, session: Session) -> list[TicketStub]:
        """Return compact stubs for all `open` and `in_progress` tickets."""
        rows = ticket_repository.list_tickets_by_statuses(session, [TicketStatus.OPEN, TicketStatus.IN_PROGRESS])
        return [self._to_stub(row) for row in rows]

    def list_open_grilling_stubs(self: TicketService, session: Session) -> list[TicketStub]:
        """Return compact stubs for all open/in_progress `grilling` tickets (never deferred)."""
        rows = ticket_repository.list_tickets_by_statuses(session, [TicketStatus.OPEN, TicketStatus.IN_PROGRESS])
        return [self._to_stub(row) for row in rows if row.ticket_type == TicketType.GRILLING.value]

    def list_all_tickets(self: TicketService, session: Session) -> list[Ticket]:
        """Return every ticket in the war room as domain models."""
        return [self._to_model(row) for row in ticket_repository.list_all_tickets(session)]

    def list_all_ticket_public_ids(self: TicketService, session: Session) -> set[str]:
        """Return the set of all ticket `public_id` values in the war room."""
        return ticket_repository.list_all_public_ids(session)

    def list_all_ticket_edges(self: TicketService, session: Session) -> list[TicketEdge]:
        """Return every `ticket_edges` relationship mapped to ticket `public_id` values."""
        all_rows = ticket_repository.list_all_tickets(session)
        id_to_public = {int(row.id): row.public_id for row in all_rows if row.id is not None}
        edges: list[TicketEdge] = []
        for edge in ticket_repository.list_all_edges(session):
            src = id_to_public.get(edge.from_ticket_id)
            dst = id_to_public.get(edge.to_ticket_id)
            if src and dst:
                edges.append(
                    TicketEdge(
                        from_public_id=src,
                        to_public_id=dst,
                        edge_type=TicketEdgeType(edge.edge_type),
                    )
                )
        return edges

    def mark_ticket_archived(self: TicketService, session: Session, public_id: str) -> Ticket:
        """Transition a closed unprotected ticket to `archived` during cleanse archival."""
        row = self._require_ticket_row(session, public_id)
        row.status = TicketStatus.ARCHIVED.value
        saved = ticket_repository.save_row(session, row)
        return self._to_model(saved)

    def _allocate_public_id(
        self: TicketService,
        session: Session,
        title: str,
        *,
        explicit_id: str | None,
    ) -> str:
        """Validate an explicit `public_id` or generate a unique readable slug from `title`."""
        if explicit_id is not None:
            candidate = explicit_id.strip()
            if not candidate:
                raise ValidationError("Ticket ID cannot be blank.", hint="Pass a readable ID like `impl-01`.")
            if ticket_repository.get_by_public_id(session, candidate) is not None:
                raise ConflictError(
                    f"Ticket ID '{candidate}' already exists.",
                    hint="Choose a unique ticket ID.",
                )
            return candidate

        return allocate_unique_slug(
            title,
            is_taken=lambda candidate: ticket_repository.get_by_public_id(session, candidate) is not None,
            max_length=40,
            fallback="ticket",
        )

    def _require_ticket_row(self: TicketService, session: Session, public_id: str) -> TicketRow:
        """Fetch a `TicketRow` by `public_id` or raise `NotFoundError`."""
        clean_id = public_id.strip()
        row = ticket_repository.get_by_public_id(session, clean_id)
        if row is None:
            raise NotFoundError(
                f"Ticket '{clean_id}' not found.",
                hint="Run `wr ready` or `wr resume` to inspect existing tickets.",
            )
        return row

    def _blocker_public_ids_by_ticket_id(self: TicketService, session: Session) -> dict[int, list[str]]:
        """Map each ticket id to the ordered public_ids of tickets that block it."""
        rows = ticket_repository.list_all_tickets(session)
        id_to_public = {int(row.id): row.public_id for row in rows if row.id is not None}
        blockers: dict[int, list[str]] = {}
        for edge in ticket_repository.list_all_edges(session):
            if edge.edge_type != TicketEdgeType.BLOCKS.value:
                continue
            blocked_id = edge.to_ticket_id
            blocker_public = id_to_public.get(edge.from_ticket_id)
            if blocker_public is None:
                continue
            blockers.setdefault(blocked_id, []).append(blocker_public)
        return blockers

    @staticmethod
    def _append_ticket_lifecycle_note(answer: str, *, label: str, reason: str) -> str:
        """Append a dated lifecycle note (`Reopened` / `Unclaimed`) to an existing answer string."""
        today = utc_now_iso()[:10]
        line = f"{label} {today}: {reason}"
        if answer.strip():
            return f"{answer.rstrip()}\n{line}"
        return line

    @staticmethod
    def _to_model(row: TicketRow) -> Ticket:
        """Convert a `TicketRow` persistence record into a Pydantic `Ticket` model."""
        return Ticket(
            id=int(row.id or 0),
            public_id=row.public_id,
            title=row.title,
            ticket_type=TicketType(row.ticket_type),
            status=TicketStatus(row.status),
            question=row.question,
            answer=row.answer,
            assignee=row.assignee,
            claimed_at=row.claimed_at,
            created_at=row.created_at,
            closed_at=row.closed_at,
            token_budget_hint=row.token_budget_hint,
            execution_mode=execution_mode_for_type(TicketType(row.ticket_type), row.execution_mode),
            source_fog_id=row.source_fog_id,
            until_kind=UntilKind(row.until_kind) if row.until_kind else None,
            until_target=row.until_target,
            deferred_at=row.deferred_at,
        )

    @staticmethod
    def _to_stub(row: TicketRow) -> TicketStub:
        """Convert a `TicketRow` persistence record into a compact `TicketStub`."""
        return TicketStub(
            public_id=row.public_id,
            title=row.title,
            ticket_type=TicketType(row.ticket_type),
            status=TicketStatus(row.status),
            assignee=row.assignee,
            execution_mode=execution_mode_for_type(TicketType(row.ticket_type), row.execution_mode),
            until_kind=UntilKind(row.until_kind) if row.until_kind else None,
            until_target=row.until_target,
        )


ticket_service = TicketService()
