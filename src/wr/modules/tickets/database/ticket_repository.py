"""Repository encapsulating SQLModel queries, atomic claims, deferral wake, and FTS5 search for tickets."""

from __future__ import annotations

from sqlalchemy import func, text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, asc, select

from wr.commons.markdown import build_fts_match_expression
from wr.commons.types import TicketEdgeType, TicketStatus, UntilKind
from wr.database.repository import BaseRepository
from wr.modules.tickets.database.tables import TicketEdgeRow, TicketRow


class TicketRepository(BaseRepository[TicketRow]):
    """Stateless repository handling ticket CRUD, edges, ready queries, deferral wake, and FTS5 search."""

    model_class = TicketRow

    def get_by_public_id(self: TicketRepository, session: Session, public_id: str) -> TicketRow | None:
        """Find a ticket row by its unique human-facing `public_id`."""
        statement = select(TicketRow).where(TicketRow.public_id == public_id)
        return session.exec(statement).first()

    def count_tickets_by_status(self: TicketRepository, session: Session, status: TicketStatus) -> int:
        """Return the number of tickets currently in `status`."""
        statement = select(func.count()).select_from(TicketRow).where(TicketRow.status == status.value)
        count = session.exec(statement).one()
        return int(count)

    def list_tickets_by_statuses(
        self: TicketRepository,
        session: Session,
        statuses: list[TicketStatus],
    ) -> list[TicketRow]:
        """Return all tickets matching any of `statuses`, ordered by creation ID."""
        status_values = [status.value for status in statuses]
        statement = select(TicketRow).where(TicketRow.status.in_(status_values)).order_by(asc(TicketRow.id))
        return list(session.exec(statement).all())

    def list_all_tickets(self: TicketRepository, session: Session) -> list[TicketRow]:
        """Return every ticket row in the war room ordered by integer ID."""
        statement = select(TicketRow).order_by(asc(TicketRow.id))
        return list(session.exec(statement).all())

    def list_all_public_ids(self: TicketRepository, session: Session) -> set[str]:
        """Return the set of all ticket `public_id` values currently stored in the room."""
        statement = select(TicketRow.public_id)
        return set(session.exec(statement).all())

    def list_deferred_by_target(
        self: TicketRepository,
        session: Session,
        *,
        until_kind: UntilKind,
        until_target: str,
    ) -> list[TicketRow]:
        """Return deferred tickets gated on `(until_kind, until_target)`."""
        statement = (
            select(TicketRow)
            .where(
                TicketRow.status == TicketStatus.DEFERRED.value,
                TicketRow.until_kind == until_kind.value,
                TicketRow.until_target == until_target,
            )
            .order_by(asc(TicketRow.id))
        )
        return list(session.exec(statement).all())

    def add_edge(
        self: TicketRepository,
        session: Session,
        *,
        from_ticket_id: int,
        to_ticket_id: int,
        edge_type: TicketEdgeType,
    ) -> TicketEdgeRow:
        """Insert a directed edge between two tickets if it does not already exist."""
        existing = session.exec(
            select(TicketEdgeRow).where(
                TicketEdgeRow.from_ticket_id == from_ticket_id,
                TicketEdgeRow.to_ticket_id == to_ticket_id,
                TicketEdgeRow.edge_type == edge_type.value,
            )
        ).first()
        if existing is not None:
            return existing
        edge = TicketEdgeRow(
            from_ticket_id=from_ticket_id,
            to_ticket_id=to_ticket_id,
            edge_type=edge_type.value,
        )
        session.add(edge)
        session.flush()
        session.refresh(edge)
        return edge

    def list_all_edges(self: TicketRepository, session: Session) -> list[TicketEdgeRow]:
        """Return every edge row stored in `ticket_edges`."""
        statement = select(TicketEdgeRow).order_by(asc(TicketEdgeRow.id))
        return list(session.exec(statement).all())

    def find_open_unblocked_tickets(self: TicketRepository, session: Session) -> list[TicketRow]:
        """Return all `open` tickets that have no `open`, `in_progress`, or `deferred` blocker."""
        blocked_subquery = (
            select(TicketEdgeRow.to_ticket_id)
            .join(TicketRow, TicketRow.id == TicketEdgeRow.from_ticket_id)
            .where(
                TicketEdgeRow.edge_type == TicketEdgeType.BLOCKS.value,
                TicketRow.status.in_(
                    [TicketStatus.OPEN.value, TicketStatus.IN_PROGRESS.value, TicketStatus.DEFERRED.value]
                ),
            )
        )
        statement = (
            select(TicketRow)
            .where(
                TicketRow.status == TicketStatus.OPEN.value,
                TicketRow.id.not_in(blocked_subquery),
            )
            .order_by(asc(TicketRow.id))
        )
        return list(session.exec(statement).all())

    def claim_open_ticket_atomically(
        self: TicketRepository,
        session: Session,
        *,
        public_id: str,
        assignee: str,
        claimed_at: str,
    ) -> TicketRow | None:
        """Atomically claim an open, unclaimed ticket using a single conditional SQL UPDATE."""
        result = session.execute(
            text("""
                UPDATE tickets
                SET status = :in_progress,
                    assignee = :assignee,
                    claimed_at = :claimed_at
                WHERE public_id = :public_id
                  AND status = :open_status
                  AND assignee IS NULL
                """),
            {
                "in_progress": TicketStatus.IN_PROGRESS.value,
                "assignee": assignee,
                "claimed_at": claimed_at,
                "public_id": public_id,
                "open_status": TicketStatus.OPEN.value,
            },
        )
        if result.rowcount != 1:
            return None
        session.flush()
        session.expire_all()
        return self.get_by_public_id(session, public_id)

    def fold_closed(self: TicketRepository, session: Session, *, phase: str) -> int:
        """Fold every closed, unfolded ticket into `phase`; return how many were folded."""
        result = session.execute(
            text("UPDATE tickets SET folded_phase = :phase WHERE status = :closed AND folded_phase IS NULL"),
            {"phase": phase, "closed": TicketStatus.CLOSED.value},
        )
        session.flush()
        session.expire_all()
        return int(result.rowcount or 0)

    def count_closed_by_fold(self: TicketRepository, session: Session) -> dict[str | None, int]:
        """Count closed tickets per `folded_phase` (None = closed in the current phase)."""
        statement = (
            select(TicketRow.folded_phase, func.count())
            .where(TicketRow.status == TicketStatus.CLOSED.value)
            .group_by(TicketRow.folded_phase)
        )
        return {phase: int(count) for phase, count in session.exec(statement).all()}

    def search_tickets(
        self: TicketRepository,
        session: Session,
        *,
        raw_query: str,
        limit: int = 5,
        include_history: bool = False,
    ) -> list[tuple[TicketRow, float]]:
        """Return ranked live tickets plus unfolded closed ones (every ticket with `include_history`)."""
        ranks = self._match_ranks(session, raw_query, nominee_limit=limit * 5)
        if not ranks:
            return []

        live_rows = list(session.exec(select(TicketRow).where(TicketRow.public_id.in_(list(ranks.keys())))).all())
        hydrated = [(row, ranks[row.public_id]) for row in live_rows if include_history or _visible_by_default(row)]
        hydrated.sort(key=lambda item: (item[1], item[0].public_id))
        return hydrated[:limit]

    def count_folded_matches(self: TicketRepository, session: Session, *, raw_query: str) -> dict[str, int]:
        """Count folded closed tickets matching `raw_query`, per folded phase."""
        ranks = self._match_ranks(session, raw_query, nominee_limit=_FOLDED_NOMINEE_LIMIT)
        if not ranks:
            return {}
        statement = select(TicketRow).where(
            TicketRow.public_id.in_(list(ranks.keys())),
            TicketRow.status == TicketStatus.CLOSED.value,
            TicketRow.folded_phase.is_not(None),
        )
        counts: dict[str, int] = {}
        for row in session.exec(statement).all():
            counts[row.folded_phase or ""] = counts.get(row.folded_phase or "", 0) + 1
        return counts

    def _match_ranks(
        self: TicketRepository, session: Session, raw_query: str, *, nominee_limit: int
    ) -> dict[str, float]:
        """Nominate ticket IDs via exact `public_id` boost + `tickets_fts` BM25."""
        cleaned = raw_query.strip()
        if not cleaned:
            return {}

        ranks: dict[str, float] = {}
        for token in cleaned.split():
            exact = self.get_by_public_id(session, token.strip())
            if exact is not None:
                ranks[exact.public_id] = -5000.0

        match_expr = build_fts_match_expression(cleaned)
        if match_expr:
            try:
                rows = (
                    session.execute(
                        text("""
                        SELECT public_id, bm25(tickets_fts) AS rank
                        FROM tickets_fts
                        WHERE tickets_fts MATCH :match_expr
                        ORDER BY rank
                        LIMIT :limit
                        """),
                        {"match_expr": match_expr, "limit": nominee_limit},
                    )
                    .mappings()
                    .all()
                )
                for row in rows:
                    pub = str(row["public_id"])
                    rank = float(row["rank"])
                    if pub not in ranks or rank < ranks[pub]:
                        ranks[pub] = rank
            except OperationalError:
                pass
        return ranks


_FOLDED_NOMINEE_LIMIT = 1000
_LIVE_STATUSES = frozenset({TicketStatus.OPEN.value, TicketStatus.IN_PROGRESS.value, TicketStatus.DEFERRED.value})


def _visible_by_default(row: TicketRow) -> bool:
    """Live tickets and tickets closed in the current phase show in default search."""
    if row.status in _LIVE_STATUSES:
        return True
    return row.status == TicketStatus.CLOSED.value and row.folded_phase is None


ticket_repository = TicketRepository()
