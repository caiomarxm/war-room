"""Repository encapsulating all SQLModel queries for rooms and phase history."""

from __future__ import annotations

from sqlmodel import Session, desc, select

from wr.database.repository import BaseRepository
from wr.modules.rooms.database.tables import DestinationHistoryRow, PhaseHistoryRow, RoomRow


class RoomRepository(BaseRepository[RoomRow]):
    """Stateless repository for reading and updating room metadata and phase transitions."""

    model_class = RoomRow

    def get_primary_room(self: RoomRepository, session: Session) -> RoomRow | None:
        """Return the single `room` row stored in this war-room database, or None."""
        statement = select(RoomRow).limit(1)
        return session.exec(statement).first()

    def get_by_slug(self: RoomRepository, session: Session, slug: str) -> RoomRow | None:
        """Fetch a `room` row by its slug primary key."""
        return self.get_by_pk(session, slug)

    def append_phase_transition(
        self: RoomRepository,
        session: Session,
        transition: PhaseHistoryRow,
    ) -> PhaseHistoryRow:
        """Insert a new phase transition row into `phase_history`."""
        session.add(transition)
        session.flush()
        session.refresh(transition)
        return transition

    def list_recent_phase_history(
        self: RoomRepository,
        session: Session,
        *,
        limit: int | None = 10,
    ) -> list[PhaseHistoryRow]:
        """Return up to `limit` most recent phase transitions ordered newest-first."""
        statement = select(PhaseHistoryRow).order_by(desc(PhaseHistoryRow.id))
        if limit is not None:
            statement = statement.limit(limit)
        return list(session.exec(statement).all())

    def append_destination(
        self: RoomRepository,
        session: Session,
        *,
        destination: str,
        set_at: str,
    ) -> DestinationHistoryRow:
        """Append a destination change row to `destination_history`."""
        row = DestinationHistoryRow(destination=destination, set_at=set_at)
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

    def list_destination_history(self: RoomRepository, session: Session) -> list[DestinationHistoryRow]:
        """Return destination history ordered oldest-first."""
        statement = select(DestinationHistoryRow).order_by(DestinationHistoryRow.id)
        return list(session.exec(statement).all())


room_repository = RoomRepository()
