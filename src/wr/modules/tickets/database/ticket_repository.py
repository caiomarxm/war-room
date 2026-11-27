"""Repository encapsulating all SQLModel queries and atomic updates for tickets."""

from __future__ import annotations

from sqlalchemy import func, text
from sqlmodel import Session, asc, select

from wr.commons.types import TicketEdgeType, TicketStatus
from wr.database.repository import BaseRepository
from wr.modules.tickets.database.tables import TicketEdgeRow, TicketRow


class TicketRepository(BaseRepository[TicketRow]):
    """Stateless repository handling ticket CRUD, edges, ready queries, and atomic claims."""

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
        """Return all `open` tickets that have no `open` or `in_progress` blocker ticket."""
        blocked_subquery = (
            select(TicketEdgeRow.to_ticket_id)
            .join(TicketRow, TicketRow.id == TicketEdgeRow.from_ticket_id)
            .where(
                TicketEdgeRow.edge_type == TicketEdgeType.BLOCKS.value,
                TicketRow.status.in_([TicketStatus.OPEN.value, TicketStatus.IN_PROGRESS.value]),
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
        """Atomically claim an open, unclaimed ticket using a single conditional SQL UPDATE.

        Returns the updated `TicketRow` if the compare-and-set succeeded, or None if another
        caller already claimed or closed the ticket (or if the ticket does not exist).
        """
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


ticket_repository = TicketRepository()
