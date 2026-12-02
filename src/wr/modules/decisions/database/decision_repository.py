"""Repository encapsulating SQLModel and FTS5 queries for decisions and decision topics."""

from __future__ import annotations

import re

from sqlalchemy import Integer, cast, func, text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, asc, select

from wr.commons.markdown import build_fts_match_expression
from wr.commons.types import DecisionStatus
from wr.database.repository import BaseRepository
from wr.modules.decisions.database.tables import DecisionRow, DecisionTopicRow

_DECISION_TOKEN_RE = re.compile(r"\bD\d+\b", flags=re.IGNORECASE)


class DecisionRepository(BaseRepository[DecisionRow]):
    """Stateless repository for creating, updating, querying, and searching decisions and topics."""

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

    def get_topic(self: DecisionRepository, session: Session, slug: str) -> DecisionTopicRow | None:
        """Fetch a registered decision topic by normalized slug."""
        return session.get(DecisionTopicRow, slug)

    def list_topics(self: DecisionRepository, session: Session) -> list[DecisionTopicRow]:
        """Return all registered decision topics ordered alphabetically by slug."""
        statement = select(DecisionTopicRow).order_by(asc(DecisionTopicRow.slug))
        return list(session.exec(statement).all())

    def save_topic(self: DecisionRepository, session: Session, row: DecisionTopicRow) -> DecisionTopicRow:
        """Insert or update a `decision_topics` row."""
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

    def delete_topic(self: DecisionRepository, session: Session, slug: str) -> None:
        """Remove a topic from `decision_topics`."""
        row = session.get(DecisionTopicRow, slug)
        if row is not None:
            session.delete(row)
            session.flush()

    def count_active_by_topic(self: DecisionRepository, session: Session) -> dict[str, int]:
        """Return active decision counts grouped by topic slug."""
        rows = session.exec(
            select(DecisionRow.topic, func.count())
            .where(DecisionRow.status == DecisionStatus.ACTIVE.value)
            .group_by(DecisionRow.topic)
        ).all()
        return {str(topic): int(count) for topic, count in rows if topic}

    def rewrite_topic(self: DecisionRepository, session: Session, *, old_slug: str, new_slug: str) -> int:
        """Rewrite `decisions.topic` from `old_slug` to `new_slug` across all decision rows."""
        result = session.execute(
            text("UPDATE decisions SET topic = :new_slug WHERE topic = :old_slug"),
            {"new_slug": new_slug, "old_slug": old_slug},
        )
        session.flush()
        session.expire_all()
        return int(result.rowcount or 0)

    def search_decisions(
        self: DecisionRepository,
        session: Session,
        *,
        raw_query: str,
        limit: int = 5,
        include_history: bool = False,
    ) -> list[tuple[DecisionRow, float]]:
        """Nominate decision IDs via `D#` boost + `decisions_fts` BM25 and hydrate live authority rows."""
        cleaned = raw_query.strip()
        if not cleaned:
            return []

        ranks: dict[str, float] = {}
        for token in _DECISION_TOKEN_RE.findall(cleaned):
            ranks[token.upper()] = -5000.0

        match_expr = build_fts_match_expression(cleaned)
        if match_expr:
            try:
                rows = (
                    session.execute(
                        text("""
                        SELECT id, bm25(decisions_fts) AS rank
                        FROM decisions_fts
                        WHERE decisions_fts MATCH :match_expr
                        ORDER BY rank
                        LIMIT :limit
                        """),
                        {"match_expr": match_expr, "limit": limit * 5},
                    )
                    .mappings()
                    .all()
                )
                for row in rows:
                    dec_id = str(row["id"])
                    rank = float(row["rank"])
                    if dec_id not in ranks or rank < ranks[dec_id]:
                        ranks[dec_id] = rank
            except OperationalError:
                pass

        if not ranks:
            return []

        live_rows = list(session.exec(select(DecisionRow).where(DecisionRow.id.in_(list(ranks.keys())))).all())
        hydrated: list[tuple[DecisionRow, float]] = []
        for row in live_rows:
            if not include_history and row.status != DecisionStatus.ACTIVE.value:
                continue
            hydrated.append((row, ranks[row.id]))

        hydrated.sort(key=lambda item: (item[1], item[0].id))
        return hydrated[:limit]


decision_repository = DecisionRepository()
