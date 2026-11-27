"""Repository encapsulating all SQLModel and FTS5 queries for recorded decisions."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field
from sqlalchemy import Integer, cast, func, text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from wr.commons.markdown import build_fts_match_expression
from wr.commons.types import DecisionStatus
from wr.database.repository import BaseRepository
from wr.modules.decisions.database.tables import DecisionRow

_DECISION_TOKEN_RE = re.compile(r"\bD\d+\b", flags=re.IGNORECASE)


class RawDecisionMatch(BaseModel):
    """Persistence-layer search hit returned by decision ID boost and `decisions_fts`."""

    decision_id: str = Field(description="Decision identifier (`D#`).")
    heading: str = Field(description="Decision topic or fallback identifier.")
    gist: str = Field(description="Concise decision summary.")
    token_est: int = Field(description="Estimated token cost of reading this decision.")
    rank: float = Field(description="Combined ID-boost or BM25 rank (lower is better).")


class DecisionRepository(BaseRepository[DecisionRow]):
    """Stateless repository for creating, updating, querying, and searching decisions."""

    model_class = DecisionRow

    def get_by_id(self: DecisionRepository, session: Session, decision_id: str) -> DecisionRow | None:
        """Fetch a decision row by its `D#` identifier."""
        return self.get_by_pk(session, decision_id)

    def list_by_status(
        self: DecisionRepository,
        session: Session,
        status: DecisionStatus,
    ) -> list[DecisionRow]:
        """Return all decisions in the given lifecycle status ordered numerically by `D#` in SQL."""
        numeric_id = cast(func.substr(DecisionRow.id, 2), Integer)
        statement = select(DecisionRow).where(DecisionRow.status == status.value).order_by(numeric_id, DecisionRow.id)
        return list(session.exec(statement).all())

    def list_all(self: DecisionRepository, session: Session) -> list[DecisionRow]:
        """Return every decision row ordered numerically by `D#` in SQL."""
        numeric_id = cast(func.substr(DecisionRow.id, 2), Integer)
        statement = select(DecisionRow).order_by(numeric_id, DecisionRow.id)
        return list(session.exec(statement).all())

    def search_active_decisions(
        self: DecisionRepository,
        session: Session,
        *,
        raw_query: str,
        limit: int = 5,
    ) -> list[RawDecisionMatch]:
        """Search active decisions using direct `D#` ID boost plus Porter `decisions_fts` BM25."""
        cleaned = raw_query.strip()
        if not cleaned:
            return []

        merged = self._find_direct_id_matches(session, cleaned)
        for match in self._find_fts_matches(session, cleaned, limit=limit):
            existing = merged.get(match.decision_id)
            if existing is None or match.rank < existing.rank:
                merged[match.decision_id] = match

        ordered = sorted(merged.values(), key=lambda item: (item.rank, item.decision_id))
        return ordered[:limit]

    def _find_direct_id_matches(
        self: DecisionRepository,
        session: Session,
        cleaned_query: str,
    ) -> dict[str, RawDecisionMatch]:
        """Boost active decisions whose `D#` ID appears explicitly in the query."""
        matches: dict[str, RawDecisionMatch] = {}
        for token in _DECISION_TOKEN_RE.findall(cleaned_query):
            decision_id = token.upper()
            row = self.get_by_id(session, decision_id)
            if row is None or row.status != DecisionStatus.ACTIVE.value:
                continue
            matches[row.id] = RawDecisionMatch(
                decision_id=row.id,
                heading=row.topic or row.id,
                gist=row.summary,
                token_est=max(1, (len(row.summary) + len(row.detail)) // 4),
                rank=-5000.0,
            )
        return matches

    def _find_fts_matches(
        self: DecisionRepository,
        session: Session,
        cleaned_query: str,
        *,
        limit: int,
    ) -> list[RawDecisionMatch]:
        """Run a Porter-stemmed BM25 query against `decisions_fts` for active decisions."""
        match_expr = build_fts_match_expression(cleaned_query)
        if not match_expr:
            return []

        try:
            rows = (
                session.execute(
                    text("""
                    SELECT d.id, d.summary, d.detail, d.topic, bm25(decisions_fts) AS rank
                    FROM decisions_fts
                    JOIN decisions d ON d.rowid = decisions_fts.rowid
                    WHERE decisions_fts MATCH :match_expr
                      AND d.status = 'active'
                    ORDER BY rank
                    LIMIT :limit
                    """),
                    {"match_expr": match_expr, "limit": limit},
                )
                .mappings()
                .all()
            )
        except OperationalError:
            return []

        return [
            RawDecisionMatch(
                decision_id=row["id"],
                heading=row["topic"] or row["id"],
                gist=row["summary"],
                token_est=max(1, (len(row["summary"]) + len(row["detail"])) // 4),
                rank=float(row["rank"]),
            )
            for row in rows
        ]


decision_repository = DecisionRepository()
