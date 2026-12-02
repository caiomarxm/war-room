"""Repository for fog items, deferral queries, ticket links, and FTS5 search."""

from __future__ import annotations

import re

from sqlalchemy import Integer, cast, func, text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from wr.commons.markdown import build_fts_match_expression
from wr.commons.types import FogStatus, UntilKind
from wr.database.repository import BaseRepository
from wr.modules.fog.database.tables import FogItemRow, FogTicketLinkRow

_FOG_TOKEN_RE = re.compile(r"\bF\d+\b", flags=re.IGNORECASE)


class FogRepository(BaseRepository[FogItemRow]):
    """Stateless repository for fog item CRUD, deferral/wake queries, and FTS5 search."""

    model_class = FogItemRow

    def list_by_status(self: FogRepository, session: Session, status: FogStatus) -> list[FogItemRow]:
        """Return fog items in `status` ordered by F# numeric suffix."""
        numeric_id = cast(func.substr(FogItemRow.id, 2), Integer)
        statement = select(FogItemRow).where(FogItemRow.status == status.value).order_by(numeric_id, FogItemRow.id)
        return list(session.exec(statement).all())

    def list_open(self: FogRepository, session: Session) -> list[FogItemRow]:
        """Return open fog items ordered by F# numeric suffix."""
        return self.list_by_status(session, FogStatus.OPEN)

    def list_deferred(self: FogRepository, session: Session) -> list[FogItemRow]:
        """Return deferred fog items ordered by F# numeric suffix."""
        return self.list_by_status(session, FogStatus.DEFERRED)

    def list_deferred_by_target(
        self: FogRepository,
        session: Session,
        *,
        until_kind: UntilKind,
        until_target: str,
    ) -> list[FogItemRow]:
        """Return deferred fog items gated on `(until_kind, until_target)`."""
        numeric_id = cast(func.substr(FogItemRow.id, 2), Integer)
        statement = (
            select(FogItemRow)
            .where(
                FogItemRow.status == FogStatus.DEFERRED.value,
                FogItemRow.until_kind == until_kind.value,
                FogItemRow.until_target == until_target,
            )
            .order_by(numeric_id, FogItemRow.id)
        )
        return list(session.exec(statement).all())

    def list_all(self: FogRepository, session: Session) -> list[FogItemRow]:
        """Return every fog item ordered by id."""
        numeric_id = cast(func.substr(FogItemRow.id, 2), Integer)
        statement = select(FogItemRow).order_by(numeric_id, FogItemRow.id)
        return list(session.exec(statement).all())

    def add_ticket_link(
        self: FogRepository,
        session: Session,
        *,
        fog_id: str,
        ticket_public_id: str,
    ) -> FogTicketLinkRow:
        """Insert a fog→ticket resolution link row."""
        row = FogTicketLinkRow(fog_id=fog_id, ticket_public_id=ticket_public_id)
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

    def list_ticket_links(self: FogRepository, session: Session, fog_id: str) -> list[FogTicketLinkRow]:
        """Return ticket links recorded for a fog item."""
        statement = select(FogTicketLinkRow).where(FogTicketLinkRow.fog_id == fog_id)
        return list(session.exec(statement).all())

    def search_fog(
        self: FogRepository,
        session: Session,
        *,
        raw_query: str,
        limit: int = 5,
        include_history: bool = False,
    ) -> list[tuple[FogItemRow, float]]:
        """Nominate fog IDs via exact F# boost + `fog_fts` BM25 and hydrate live rows."""
        cleaned = raw_query.strip()
        if not cleaned:
            return []

        ranks: dict[str, float] = {}
        for token in _FOG_TOKEN_RE.findall(cleaned):
            ranks[token.upper()] = -5000.0

        match_expr = build_fts_match_expression(cleaned)
        if match_expr:
            try:
                rows = (
                    session.execute(
                        text("""
                        SELECT id, bm25(fog_fts) AS rank
                        FROM fog_fts
                        WHERE fog_fts MATCH :match_expr
                        ORDER BY rank
                        LIMIT :limit
                        """),
                        {"match_expr": match_expr, "limit": limit * 5},
                    )
                    .mappings()
                    .all()
                )
                for row in rows:
                    fog_id = str(row["id"])
                    rank = float(row["rank"])
                    if fog_id not in ranks or rank < ranks[fog_id]:
                        ranks[fog_id] = rank
            except OperationalError:
                pass

        if not ranks:
            return []

        live_rows = list(session.exec(select(FogItemRow).where(FogItemRow.id.in_(list(ranks.keys())))).all())
        allowed_live = {FogStatus.OPEN.value, FogStatus.DEFERRED.value}
        hydrated: list[tuple[FogItemRow, float]] = []
        for row in live_rows:
            if not include_history and row.status not in allowed_live:
                continue
            hydrated.append((row, ranks[row.id]))

        hydrated.sort(key=lambda item: (item[1], item[0].id))
        return hydrated[:limit]


fog_repository = FogRepository()
