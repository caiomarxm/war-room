"""Stateless domain service for tickets, dependency edges, ready queue, and atomic claiming."""

from __future__ import annotations

from sqlmodel import Session

from wr.commons.errors import ConflictError, NotFoundError, ValidationError
from wr.commons.markdown import allocate_unique_slug, compute_text_hash
from wr.commons.ticket_modes import execution_mode_for_type, resolve_execution_mode
from wr.commons.types import (
    TICKET_TYPE_PRIORITY,
    EntityKind,
    TicketEdgeType,
    TicketStatus,
    TicketType,
    utc_now_iso,
)
from wr.modules.docs.public import doc_service
from wr.modules.tickets.core.models import (
    ReadyTicketsResult,
    Ticket,
    TicketClaimResult,
    TicketCloseDecisionResult,
    TicketCloseResult,
    TicketCreateInput,
    TicketCreateResult,
    TicketEdge,
    TicketListItem,
    TicketListResult,
    TicketReopenResult,
    TicketStub,
    TicketUnclaimResult,
)
from wr.modules.tickets.database.tables import TicketRow
from wr.modules.tickets.database.ticket_repository import ticket_repository


class TicketService:
    """Stateless service orchestrating ticket lifecycle, edges, and priority scheduling."""

    def add_ticket(
        self: TicketService,
        session: Session,
        payload: TicketCreateInput,
    ) -> TicketCreateResult:
        """Create an `open` ticket, attach requested dependency edges, and index text citations."""
        clean_title = payload.title.strip()
        if not clean_title:
            raise ValidationError("Ticket title cannot be empty.", hint='Pass `--title "Short task title"`.')

        public_id = self._allocate_public_id(session, clean_title, explicit_id=payload.public_id)
        mode = resolve_execution_mode(payload.ticket_type, payload.execution_mode)

        source_fog_id = (payload.source_fog_id or "").strip() or None
        if source_fog_id:
            from wr.modules.fog.public import fog_service

            fog_service.get_fog(session, source_fog_id)

        # Validate target tickets up front so we fail cleanly before writing partial state.
        blocks_targets = [self._require_ticket_row(session, target_id) for target_id in payload.blocks]
        blocked_by_targets = [self._require_ticket_row(session, target_id) for target_id in payload.blocked_by]
        discovered_target = (
            self._require_ticket_row(session, payload.discovered_from) if payload.discovered_from else None
        )

        now = utc_now_iso()
        row = TicketRow(
            public_id=public_id,
            title=clean_title,
            ticket_type=payload.ticket_type.value,
            status=TicketStatus.OPEN.value,
            question=payload.question.strip(),
            answer="",
            created_at=now,
            token_budget_hint=payload.token_budget_hint,
            execution_mode=mode.value,
            source_fog_id=source_fog_id,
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

        return TicketCreateResult(
            public_id=created.public_id,
            title=created.title,
            ticket_type=TicketType(created.ticket_type),
            status=TicketStatus(created.status),
            edges_added=edges_added,
        )

    def claim_ticket(
        self: TicketService,
        session: Session,
        *,
        public_id: str,
        assignee: str,
    ) -> TicketClaimResult:
        """Atomically claim an `open`, unclaimed ticket; fail closed if already claimed or closed."""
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
            return TicketClaimResult(
                public_id=claimed_row.public_id,
                title=claimed_row.title,
                ticket_type=TicketType(claimed_row.ticket_type),
                status=TicketStatus(claimed_row.status),
                assignee=claimed_row.assignee or clean_assignee,
                claimed_at=claimed_row.claimed_at or claimed_at,
                question=claimed_row.question,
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
        out_why: str | None = None,
    ) -> TicketCloseResult:
        """Close a ticket; optionally create a linked D# (`--decide`) or out entry (`--out`) atomically."""
        if decide_summary and out_why:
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
        if decide_summary and decide_summary.strip():
            from wr.modules.decisions.public import DecisionCreateInput, decision_service

            created = decision_service.record_decision(
                session,
                DecisionCreateInput(
                    summary=decide_summary.strip(),
                    detail=cleaned_answer,
                    topic="",
                    ticket_public_id=saved.public_id,
                ),
            )
            decision_result = TicketCloseDecisionResult(decision_id=created.id, summary=created.summary)
        elif out_why and out_why.strip():
            from wr.modules.out.public import out_service

            out_created = out_service.add_from_ticket_close(
                session,
                what=saved.title,
                why=out_why.strip(),
                ticket_public_id=saved.public_id,
            )
            out_entry_id = out_created.id

        return TicketCloseResult(
            public_id=saved.public_id,
            title=saved.title,
            status=TicketStatus.CLOSED,
            closed_at=saved.closed_at or now,
            answer=saved.answer,
            idempotent=False,
            decision=decision_result,
            out_entry_id=out_entry_id,
        )

    def list_tickets(
        self: TicketService,
        session: Session,
        *,
        include_all_statuses: bool = False,
        status_filters: list[TicketStatus] | None = None,
        type_filters: list[TicketType] | None = None,
    ) -> TicketListResult:
        """Return tickets filtered by status and type for `wr ticket list`."""
        if status_filters:
            statuses = status_filters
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
            )
            for row in rows
        ]
        return TicketListResult(tickets=items)

    def reopen_ticket(
        self: TicketService,
        session: Session,
        *,
        public_id: str,
        reason: str,
    ) -> TicketReopenResult:
        """Reopen a `closed` ticket, clearing assignee metadata and appending a reopen note."""
        clean_reason = reason.strip()
        if not clean_reason:
            raise ValidationError(
                "Reopen reason cannot be empty.",
                hint='Pass `--reason "Why this ticket is open again"` with `wr ticket reopen`.',
            )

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
        """Return all unblocked `open` tickets ordered strictly by workflow type priority."""
        rows = ticket_repository.find_open_unblocked_tickets(session)
        sorted_rows = sorted(
            rows,
            key=lambda row: (TICKET_TYPE_PRIORITY[TicketType(row.ticket_type)], int(row.id or 0)),
        )
        return ReadyTicketsResult(tickets=[self._to_stub(row) for row in sorted_rows])

    def get_ticket_by_public_id(self: TicketService, session: Session, public_id: str) -> Ticket | None:
        """Return a ticket domain model by `public_id`, or None when absent."""
        row = ticket_repository.get_by_public_id(session, public_id.strip())
        return self._to_model(row) if row is not None else None

    def require_ticket_by_public_id(self: TicketService, session: Session, public_id: str) -> Ticket:
        """Return a ticket domain model by `public_id` or raise `NotFoundError`."""
        return self._to_model(self._require_ticket_row(session, public_id))

    def count_open_tickets(self: TicketService, session: Session) -> int:
        """Count tickets currently in the `open` state."""
        return ticket_repository.count_tickets_by_status(session, TicketStatus.OPEN)

    def list_active_ticket_stubs(self: TicketService, session: Session) -> list[TicketStub]:
        """Return compact stubs for all `open` and `in_progress` tickets."""
        rows = ticket_repository.list_tickets_by_statuses(session, [TicketStatus.OPEN, TicketStatus.IN_PROGRESS])
        return [self._to_stub(row) for row in rows]

    def list_open_grilling_stubs(self: TicketService, session: Session) -> list[TicketStub]:
        """Return compact stubs for all open `grilling` tickets."""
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
                raise ValidationError("Explicit `--id` cannot be blank.", hint="Pass `--id impl-01` or omit `--id`.")
            if ticket_repository.get_by_public_id(session, candidate) is not None:
                raise ConflictError(
                    f"Ticket ID '{candidate}' already exists.",
                    hint="Choose a unique `--id` or omit it to auto-generate one.",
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
        )


ticket_service = TicketService()
