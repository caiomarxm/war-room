"""Repository for out-of-scope entries."""

from __future__ import annotations

from sqlalchemy import Integer, cast, func
from sqlmodel import Session, select

from wr.database.repository import BaseRepository
from wr.modules.out.database.tables import OutOfScopeRow


class OutRepository(BaseRepository[OutOfScopeRow]):
    """Stateless repository for out-of-scope CRUD."""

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


out_repository = OutRepository()
