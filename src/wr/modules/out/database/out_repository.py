"""Repository for out-of-scope entries and FTS5 search nomination + live hydration."""

from __future__ import annotations

import re

from sqlalchemy import Integer, cast, func, text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from wr.commons.markdown import build_fts_match_expression
from wr.database.repository import BaseRepository
from wr.modules.out.database.tables import OutOfScopeRow

_OUT_TOKEN_RE = re.compile(r"\bO\d+\b", flags=re.IGNORECASE)


class OutRepository(BaseRepository[OutOfScopeRow]):
    """Stateless repository for out-of-scope CRUD and FTS5 search."""

    model_class = OutOfScopeRow

    def list_all(self: OutRepository, session: Session) -> list[OutOfScopeRow]:
        """Return all out-of-scope rows ordered by O# suffix."""
        numeric_id = cast(func.substr(OutOfScopeRow.id, 2), Integer)
        statement = select(OutOfScopeRow).order_by(numeric_id, OutOfScopeRow.id)
        return list(session.exec(statement).all())

    def count_all(self: OutRepository, session: Session) -> int:
        """Count out-of-scope entries."""
        statement = select(OutOfScopeRow)
        return len(list(session.exec(statement).all()))

    def search_entries(
        self: OutRepository,
        session: Session,
        *,
        raw_query: str,
        limit: int = 5,
    ) -> list[tuple[OutOfScopeRow, float]]:
        """Nominate out-of-scope IDs via exact O# boost + `out_fts` BM25 and hydrate live rows."""
        cleaned = raw_query.strip()
        if not cleaned:
            return []

        ranks: dict[str, float] = {}
        for token in _OUT_TOKEN_RE.findall(cleaned):
            ranks[token.upper()] = -5000.0

        match_expr = build_fts_match_expression(cleaned)
        if match_expr:
            try:
                rows = (
                    session.execute(
                        text("""
                        SELECT id, bm25(out_fts) AS rank
                        FROM out_fts
                        WHERE out_fts MATCH :match_expr
                        ORDER BY rank
                        LIMIT :limit
                        """),
                        {"match_expr": match_expr, "limit": limit * 5},
                    )
                    .mappings()
                    .all()
                )
                for row in rows:
                    out_id = str(row["id"])
                    rank = float(row["rank"])
                    if out_id not in ranks or rank < ranks[out_id]:
                        ranks[out_id] = rank
            except OperationalError:
                pass

        if not ranks:
            return []

        live_rows = list(session.exec(select(OutOfScopeRow).where(OutOfScopeRow.id.in_(list(ranks.keys())))).all())
        hydrated = [(row, ranks[row.id]) for row in live_rows]
        hydrated.sort(key=lambda item: (item[1], item[0].id))
        return hydrated[:limit]


out_repository = OutRepository()
