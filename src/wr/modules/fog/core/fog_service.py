"""Stateless domain service for fog items, deferrals, auto-wake, search, and resolution flows."""

from __future__ import annotations

from sqlmodel import Session

from wr.commons.errors import ConflictError, NotFoundError, ValidationError
from wr.commons.similarity import reject_near_duplicate
from wr.commons.types import (
    FogResolutionKind,
    FogStatus,
    SearchEntityKind,
    SearchResultKind,
    UntilKind,
    utc_now_iso,
)
from wr.database.meta_repository import meta_repository
from wr.modules.docs.public import RankedSearchHit, SearchHit
from wr.modules.fog.core.models import (
    FogCreateResult,
    FogDeferResult,
    FogItem,
    FogListResult,
    FogResolveResult,
    FogStub,
)
from wr.modules.fog.database.fog_repository import fog_repository
from wr.modules.fog.database.tables import FogItemRow

_FOG_COUNTER_KEY = "last_fog_id"


class FogService:
    """Manage fog add/list/show/defer/resolve/search with monotonic F# identifiers."""

    def add_fog(
        self: FogService,
        session: Session,
        *,
        text: str,
        until: str | None = None,
        new_phase: bool = False,
        force: bool = False,
    ) -> FogCreateResult:
        """Add an open (or deferred via `--until`) fog item; refuse near-duplicates unless `force`."""
        clean_text = text.strip()
        if not clean_text:
            raise ValidationError(
                "Fog text cannot be empty.",
                hint='Example: `wr fog add -r alpha "Which hook fires first?"`.',
            )
        if not force:
            unresolved = [*fog_repository.list_open(session), *fog_repository.list_deferred(session)]
            reject_near_duplicate(
                clean_text, [(row.id, row.text) for row in unresolved], noun="fog item", show_cmd="wr fog show"
            )

        until_kind: UntilKind | None = None
        until_target: str | None = None
        if until and until.strip():
            from wr.modules.rooms.public import room_service

            until_kind, until_target = room_service.resolve_until_target(session, until, new_phase=new_phase)

        next_number = meta_repository.allocate_next_counter(session, _FOG_COUNTER_KEY)
        fog_id = f"F{next_number}"
        now = utc_now_iso()
        status = FogStatus.DEFERRED if until_kind is not None else FogStatus.OPEN
        row = FogItemRow(
            id=fog_id,
            text=clean_text,
            status=status.value,
            created_at=now,
            until_kind=until_kind.value if until_kind is not None else None,
            until_target=until_target,
            deferred_at=now if until_kind is not None else None,
        )
        saved = fog_repository.save_row(session, row)
        return FogCreateResult(
            id=saved.id,
            text=saved.text,
            status=FogStatus(saved.status),
            until_kind=until_kind,
            until_target=until_target,
        )

    def defer_fog(
        self: FogService,
        session: Session,
        *,
        fog_id: str,
        until: str,
        new_phase: bool = False,
    ) -> FogDeferResult:
        """Defer an open or deferred fog item until a registered phase or active ticket."""
        from wr.modules.rooms.public import room_service

        row = self._require_row(session, fog_id)
        if row.status == FogStatus.RESOLVED.value:
            raise ConflictError(
                f"Fog item '{row.id}' is already resolved and cannot be deferred.",
                hint=f"Run `wr fog show {row.id} -r <slug>` to see what it became.",
            )

        until_kind, until_target = room_service.resolve_until_target(session, until, new_phase=new_phase)
        now = utc_now_iso()
        row.status = FogStatus.DEFERRED.value
        row.until_kind = until_kind.value
        row.until_target = until_target
        row.deferred_at = now
        saved = fog_repository.save_row(session, row)
        return FogDeferResult(
            id=saved.id,
            text=saved.text,
            status=FogStatus.DEFERRED,
            until_kind=until_kind,
            until_target=until_target,
            deferred_at=saved.deferred_at or now,
        )

    def wake_by_target(
        self: FogService,
        session: Session,
        *,
        until_kind: UntilKind,
        until_target: str,
    ) -> list[str]:
        """Wake all deferred fog items gated on `(until_kind, until_target)` back to `open`."""
        rows = fog_repository.list_deferred_by_target(session, until_kind=until_kind, until_target=until_target)
        woken: list[str] = []
        for row in rows:
            row.status = FogStatus.OPEN.value
            row.until_kind = None
            row.until_target = None
            row.deferred_at = None
            fog_repository.save_row(session, row)
            woken.append(row.id)
        return woken

    def list_fog(
        self: FogService,
        session: Session,
        *,
        include_all: bool = False,
        deferred_only: bool = False,
    ) -> FogListResult:
        """Return fog items filtered by open (default), deferred-only, or all."""
        if deferred_only:
            rows = fog_repository.list_deferred(session)
        elif include_all:
            rows = fog_repository.list_all(session)
        else:
            rows = fog_repository.list_open(session)
        return FogListResult(items=[self._to_stub(row) for row in rows])

    def list_open_fog(self: FogService, session: Session) -> FogListResult:
        """Return open fog stubs for list and resume (never deferred)."""
        return self.list_fog(session, include_all=False, deferred_only=False)

    def list_deferred_fog(self: FogService, session: Session) -> list[FogStub]:
        """Return compact stubs for all deferred fog items."""
        return [self._to_stub(row) for row in fog_repository.list_deferred(session)]

    def count_open_fog(self: FogService, session: Session) -> int:
        """Count open fog items (excludes deferred and resolved)."""
        return len(fog_repository.list_open(session))

    def get_fog(self: FogService, session: Session, fog_id: str) -> FogItem:
        """Load a fog item including resolution trail and deferral gate."""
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
            until_kind=UntilKind(row.until_kind) if row.until_kind else None,
            until_target=row.until_target,
            deferred_at=row.deferred_at,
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
        """Resolve an open or deferred fog item with exactly one outcome."""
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
        if row.status == FogStatus.RESOLVED.value:
            raise ConflictError(
                f"Fog item '{row.id}' is already resolved.",
                hint=f"Run `wr fog show {row.id} -r <slug>` to see what it became.",
            )

        now = utc_now_iso()
        row.status = FogStatus.RESOLVED.value
        row.resolved_at = now
        row.until_kind = None
        row.until_target = None
        row.deferred_at = None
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
                    hint="Run `wr decision list` to list active decision ids.",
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

    def fold_resolved(self: FogService, session: Session, *, phase: str) -> int:
        """Fold resolved fog not yet folded into `phase` (called when the phase changes)."""
        return fog_repository.fold_resolved(session, phase=phase)

    def count_resolved_by_fold(self: FogService, session: Session) -> dict[str | None, int]:
        """Resolved fog counts per folded phase; key None = resolved in the current phase."""
        return fog_repository.count_resolved_by_fold(session)

    def count_folded_matches(self: FogService, session: Session, *, query: str) -> dict[str, int]:
        """Folded resolved fog matching `query`, counted per phase."""
        return fog_repository.count_folded_matches(session, raw_query=query)

    def search_fog(
        self: FogService,
        session: Session,
        *,
        query: str,
        limit: int = 5,
        include_history: bool = False,
    ) -> list[RankedSearchHit]:
        """Search fog items via exact F# boost + `fog_fts` BM25 with live hydration."""
        matches = fog_repository.search_fog(
            session,
            raw_query=query,
            limit=limit,
            include_history=include_history,
        )
        return [
            RankedSearchHit(
                hit=SearchHit(
                    entity_kind=SearchEntityKind.FOG,
                    id=row.id,
                    kind=SearchResultKind.FOG,
                    status=row.status,
                    until_target=row.until_target,
                    heading=row.status,
                    gist=row.text,
                    section_id=None,
                    token_est=max(1, len(row.text) // 4),
                ),
                rank=rank,
            )
            for row, rank in matches
        ]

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

    @staticmethod
    def _to_stub(row: FogItemRow) -> FogStub:
        """Convert persistence row to compact `FogStub`."""
        return FogStub(
            id=row.id,
            text=row.text,
            status=FogStatus(row.status),
            until_kind=UntilKind(row.until_kind) if row.until_kind else None,
            until_target=row.until_target,
        )


fog_service = FogService()
