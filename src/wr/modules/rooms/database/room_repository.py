"""Repository encapsulating SQLModel queries for rooms, phase registry, and history."""

from __future__ import annotations

from sqlalchemy import func, text
from sqlmodel import Session, asc, desc, select

from wr.database.repository import BaseRepository
from wr.modules.rooms.database.tables import DestinationHistoryRow, PhaseHistoryRow, RoomPhaseRow, RoomRow


class RoomRepository(BaseRepository[RoomRow]):
    """Stateless repository for reading and updating room metadata, phases, and transitions."""

    model_class = RoomRow

    def get_primary_room(self: RoomRepository, session: Session) -> RoomRow | None:
        """Return the single `room` row stored in this war-room database, or None."""
        statement = select(RoomRow).limit(1)
        return session.exec(statement).first()

    def get_by_slug(self: RoomRepository, session: Session, slug: str) -> RoomRow | None:
        """Fetch a `room` row by its slug primary key."""
        return self.get_by_pk(session, slug)

    def rename_room_slug(
        self: RoomRepository, session: Session, *, old_slug: str, new_slug: str, updated_at: str
    ) -> None:
        """Update `room.slug` primary key cleanly after moving the directory on disk."""
        session.execute(
            text("UPDATE room SET slug = :new_slug, updated_at = :updated_at WHERE slug = :old_slug"),
            {"new_slug": new_slug, "updated_at": updated_at, "old_slug": old_slug},
        )
        session.flush()
        session.expire_all()

    def get_phase(self: RoomRepository, session: Session, slug: str) -> RoomPhaseRow | None:
        """Fetch a registered phase row by normalized slug."""
        return session.get(RoomPhaseRow, slug)

    def list_phases(self: RoomRepository, session: Session) -> list[RoomPhaseRow]:
        """Return all registered phases ordered by `(ord, slug)`."""
        statement = select(RoomPhaseRow).order_by(asc(RoomPhaseRow.ord), asc(RoomPhaseRow.slug))
        return list(session.exec(statement).all())

    def next_phase_ord(self: RoomRepository, session: Session) -> int:
        """Return the next sequential order index for a newly registered phase."""
        max_ord = session.exec(select(func.max(RoomPhaseRow.ord))).one()
        if max_ord is None:
            return 0
        return int(max_ord) + 1

    def save_phase(self: RoomRepository, session: Session, row: RoomPhaseRow) -> RoomPhaseRow:
        """Insert or update a `room_phases` registry row."""
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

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
