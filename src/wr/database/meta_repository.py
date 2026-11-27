"""Persistence table and repository for room-scoped key/value metadata counters."""

from __future__ import annotations

from sqlalchemy import text
from sqlmodel import Field, Session, SQLModel

from wr.database.repository import BaseRepository


class MetaRow(SQLModel, table=True):
    """SQLModel persistence table for room metadata counters (`meta`)."""

    __tablename__ = "meta"

    key: str = Field(primary_key=True)
    value: str = Field(nullable=False)


class MetaRepository(BaseRepository[MetaRow]):
    """Repository managing key/value metadata entries and atomic monotonic counters."""

    model_class = MetaRow

    def get_value(self: MetaRepository, session: Session, key: str) -> str | None:
        """Return the stored string value for `key`, or None if unset."""
        row = self.get_by_pk(session, key)
        return row.value if row is not None else None

    def allocate_next_counter(self: MetaRepository, session: Session, key: str) -> int:
        """Atomically increment and return an integer counter stored under `key`."""
        result = session.execute(
            text("""
                INSERT INTO meta (key, value)
                VALUES (:key, '1')
                ON CONFLICT(key) DO UPDATE
                SET value = CAST(CAST(meta.value AS INTEGER) + 1 AS TEXT)
                RETURNING CAST(value AS INTEGER)
                """),
            {"key": key},
        )
        next_val = result.scalar_one()
        return int(next_val)


meta_repository = MetaRepository()
