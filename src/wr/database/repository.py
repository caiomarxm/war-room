"""Stateless base repository shared by all vertical module repositories."""

from __future__ import annotations

from typing import Generic, TypeVar

from sqlmodel import Session, SQLModel

TTable = TypeVar("TTable", bound=SQLModel)


class BaseRepository(Generic[TTable]):
    """Stateless repository base class that receives a `Session` on every call."""

    model_class: type[TTable]

    def get_by_pk(self: BaseRepository[TTable], session: Session, pk: object) -> TTable | None:
        """Fetch a single table row by primary key, returning None when absent."""
        return session.get(self.model_class, pk)

    def save_row(self: BaseRepository[TTable], session: Session, row: TTable) -> TTable:
        """Insert or update a row in the current session, flush it, and refresh its fields."""
        session.add(row)
        session.flush()
        session.refresh(row)
        return row
