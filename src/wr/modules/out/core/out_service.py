"""Stateless domain service for out-of-scope entries."""

from __future__ import annotations

from sqlmodel import Session

from wr.commons.errors import ValidationError
from wr.commons.types import OutOfScopeSource, utc_now_iso
from wr.database.meta_repository import meta_repository
from wr.modules.out.core.models import OutCreateResult, OutListResult, OutOfScopeEntry
from wr.modules.out.database.out_repository import out_repository
from wr.modules.out.database.tables import OutOfScopeRow

_OUT_COUNTER_KEY = "last_out_id"


class OutService:
    """Manage out-of-scope add/list and internal creation from fog or ticket close."""

    def add_out(
        self: OutService,
        session: Session,
        *,
        what: str,
        why: str,
        source_kind: OutOfScopeSource = OutOfScopeSource.MANUAL,
        source_id: str = "",
    ) -> OutCreateResult:
        """Record a new out-of-scope entry with the next O# id."""
        clean_what = what.strip()
        clean_why = why.strip()
        if not clean_what:
            raise ValidationError("Out-of-scope `what` cannot be empty.", hint='Pass `"<what>"` as the first argument.')
        if not clean_why:
            raise ValidationError(
                "Out-of-scope requires `--why`.",
                hint='Example: `wr out add -r alpha "Company memory" --why "Local workflow only"`.',
            )

        next_number = meta_repository.allocate_next_counter(session, _OUT_COUNTER_KEY)
        out_id = f"O{next_number}"
        now = utc_now_iso()
        row = OutOfScopeRow(
            id=out_id,
            what=clean_what,
            why=clean_why,
            source_kind=source_kind.value,
            source_id=source_id.strip(),
            created_at=now,
        )
        saved = out_repository.save_row(session, row)
        return OutCreateResult(
            id=saved.id,
            what=saved.what,
            why=saved.why,
            source_kind=OutOfScopeSource(saved.source_kind),
        )

    def add_from_fog(self: OutService, session: Session, *, what: str, why: str, fog_id: str) -> OutCreateResult:
        """Create an out entry linked to a fog resolution."""
        return self.add_out(session, what=what, why=why, source_kind=OutOfScopeSource.FOG, source_id=fog_id)

    def add_from_ticket_close(
        self: OutService,
        session: Session,
        *,
        what: str,
        why: str,
        ticket_public_id: str,
    ) -> OutCreateResult:
        """Create an out entry when a ticket is closed as out-of-scope."""
        return self.add_out(
            session,
            what=what,
            why=why,
            source_kind=OutOfScopeSource.TICKET,
            source_id=ticket_public_id,
        )

    def list_out(self: OutService, session: Session) -> OutListResult:
        """Return every out-of-scope entry."""
        rows = out_repository.list_all(session)
        entries = [self._to_model(row) for row in rows]
        return OutListResult(entries=entries)

    def count_out(self: OutService, session: Session) -> int:
        """Count out-of-scope entries for resume."""
        return out_repository.count_all(session)

    def search_out(
        self: OutService,
        session: Session,
        *,
        query: str,
        limit: int = 5,
    ) -> list[object]:
        """Search out-of-scope entries via FTS5 + O# boost with live hydration."""
        from wr.commons.types import SearchEntityKind, SearchResultKind
        from wr.modules.docs.public import RankedSearchHit, SearchHit

        matches = out_repository.search_entries(session, raw_query=query, limit=limit)
        return [
            RankedSearchHit(
                hit=SearchHit(
                    entity_kind=SearchEntityKind.OUT,
                    id=row.id,
                    kind=SearchResultKind.OUT,
                    status="out",
                    heading=row.what,
                    gist=row.why,
                    section_id=None,
                    token_est=max(1, (len(row.what) + len(row.why)) // 4),
                ),
                rank=rank,
            )
            for row, rank in matches
        ]

    @staticmethod
    def _to_model(row: OutOfScopeRow) -> OutOfScopeEntry:
        """Convert persistence row to domain model."""
        return OutOfScopeEntry(
            id=row.id,
            what=row.what,
            why=row.why,
            source_kind=OutOfScopeSource(row.source_kind),
            source_id=row.source_id,
            created_at=row.created_at,
        )


out_service = OutService()
