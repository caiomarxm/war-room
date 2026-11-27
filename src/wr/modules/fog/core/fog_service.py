"""Stateless domain service for fog items and resolution flows."""

from __future__ import annotations

from sqlmodel import Session

from wr.commons.errors import ConflictError, NotFoundError, ValidationError
from wr.commons.types import FogResolutionKind, FogStatus, utc_now_iso
from wr.database.meta_repository import meta_repository
from wr.modules.fog.core.models import FogCreateResult, FogItem, FogListResult, FogResolveResult, FogStub
from wr.modules.fog.database.fog_repository import fog_repository
from wr.modules.fog.database.tables import FogItemRow

_FOG_COUNTER_KEY = "last_fog_id"


class FogService:
    """Manage fog add/list/show/resolve with monotonic F# identifiers."""

    def add_fog(self: FogService, session: Session, *, text: str) -> FogCreateResult:
        """Add an open fog item with the next F# id."""
        clean_text = text.strip()
        if not clean_text:
            raise ValidationError(
                "Fog text cannot be empty.",
                hint='Example: `wr fog add -r alpha "Which hook fires first?"`.',
            )

        next_number = meta_repository.allocate_next_counter(session, _FOG_COUNTER_KEY)
        fog_id = f"F{next_number}"
        now = utc_now_iso()
        row = FogItemRow(id=fog_id, text=clean_text, status=FogStatus.OPEN.value, created_at=now)
        saved = fog_repository.save_row(session, row)
        return FogCreateResult(id=saved.id, text=saved.text, status=FogStatus.OPEN)

    def list_open_fog(self: FogService, session: Session) -> FogListResult:
        """Return open fog stubs for list and resume."""
        rows = fog_repository.list_open(session)
        return FogListResult(items=[FogStub(id=row.id, text=row.text) for row in rows])

    def count_open_fog(self: FogService, session: Session) -> int:
        """Count open fog items."""
        return len(fog_repository.list_open(session))

    def get_fog(self: FogService, session: Session, fog_id: str) -> FogItem:
        """Load a fog item including resolution trail."""
        row = self._require_row(session, fog_id)
        links = fog_repository.list_ticket_links(session, row.id)
        ticket_ids = [link.ticket_public_id for link in links]
        kind = FogResolutionKind(row.resolution_kind) if row.resolution_kind else None
        return FogItem(
            id=row.id,
            text=row.text,
            status=FogStatus(row.status),
            resolution_kind=kind,
            resolution_detail=row.resolution_detail,
            resolved_at=row.resolved_at,
            created_at=row.created_at,
            ticket_public_ids=ticket_ids,
        )

    def resolve_fog(
        self: FogService,
        session: Session,
        *,
        fog_id: str,
        ticket_public_ids: list[str] | None = None,
        decision_id: str | None = None,
        out_why: str | None = None,
        drop_why: str | None = None,
        out_service: object | None = None,
    ) -> FogResolveResult:
        """Resolve a fog item with exactly one outcome (ticket, decision, out, or drop)."""
        from wr.modules.out.public import out_service as default_out_service

        outcomes = [
            bool(ticket_public_ids),
            bool(decision_id and decision_id.strip()),
            bool(out_why and out_why.strip()),
            bool(drop_why and drop_why.strip()),
        ]
        if sum(outcomes) != 1:
            raise ValidationError(
                "Provide exactly one of `--ticket`, `--decision`, `--out`, or `--drop`.",
                hint="Example: `wr fog resolve F1 -r alpha --decision D2`.",
            )

        row = self._require_row(session, fog_id)
        if row.status != FogStatus.OPEN.value:
            raise ConflictError(
                f"Fog item '{row.id}' is already resolved.",
                hint=f"Run `wr fog show {row.id} -r <slug>` to see what it became.",
            )

        now = utc_now_iso()
        row.status = FogStatus.RESOLVED.value
        row.resolved_at = now
        linked_tickets: list[str] = []

        if ticket_public_ids:
            from wr.modules.tickets.public import ticket_service

            row.resolution_kind = FogResolutionKind.TICKET.value
            for public_id in ticket_public_ids:
                ticket_service.require_ticket_by_public_id(session, public_id.strip())
                fog_repository.add_ticket_link(session, fog_id=row.id, ticket_public_id=public_id.strip())
                linked_tickets.append(public_id.strip())
            row.resolution_detail = ", ".join(linked_tickets)
        elif decision_id:
            from wr.modules.decisions.public import decision_service

            normalized = decision_id.strip().upper()
            if decision_service.get_decision_by_id(session, normalized) is None:
                raise NotFoundError(
                    f"Decision '{normalized}' not found.",
                    hint="Run `wr resume` to list active decision ids.",
                )
            row.resolution_kind = FogResolutionKind.DECISION.value
            row.resolution_detail = normalized
        elif out_why:
            svc = out_service or default_out_service
            row.resolution_kind = FogResolutionKind.OUT.value
            row.resolution_detail = out_why.strip()
            svc.add_from_fog(session, what=row.text, why=out_why.strip(), fog_id=row.id)
        else:
            row.resolution_kind = FogResolutionKind.DROP.value
            row.resolution_detail = (drop_why or "").strip()

        saved = fog_repository.save_row(session, row)
        return FogResolveResult(
            id=saved.id,
            resolution_kind=FogResolutionKind(saved.resolution_kind or ""),
            resolution_detail=saved.resolution_detail,
            ticket_public_ids=linked_tickets,
        )

    def _require_row(self: FogService, session: Session, fog_id: str) -> FogItemRow:
        """Fetch fog row or raise NotFoundError."""
        clean = fog_id.strip().upper()
        if not clean.startswith("F"):
            clean = f"F{clean.lstrip('F')}"
        row = fog_repository.get_by_pk(session, clean)
        if row is None:
            row = fog_repository.get_by_pk(session, fog_id.strip())
        if row is None:
            raise NotFoundError(
                f"Fog item '{fog_id}' not found.",
                hint="Run `wr fog list -r <slug>` to see open items.",
            )
        return row


fog_service = FogService()
