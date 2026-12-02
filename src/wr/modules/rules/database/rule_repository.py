"""Repository encapsulating SQLModel queries for scoped room rules."""

from __future__ import annotations

from sqlalchemy import Integer, cast, func
from sqlmodel import Session, select

from wr.commons.types import RuleScope, RuleStatus
from wr.database.repository import BaseRepository
from wr.modules.rules.database.tables import RuleRow


class RuleRepository(BaseRepository[RuleRow]):
    """Stateless repository for scoped room rules CRUD."""

    model_class = RuleRow

    def list_rules(
        self: RuleRepository,
        session: Session,
        *,
        scope: RuleScope | None = None,
        status: RuleStatus | None = RuleStatus.ACTIVE,
    ) -> list[RuleRow]:
        """Return rules ordered numerically by `R#`, filtered by optional scope and status."""
        numeric_id = cast(func.substr(RuleRow.id, 2), Integer)
        statement = select(RuleRow)
        if scope is not None:
            statement = statement.where(RuleRow.scope == scope.value)
        if status is not None:
            statement = statement.where(RuleRow.status == status.value)
        statement = statement.order_by(numeric_id, RuleRow.id)
        return list(session.exec(statement).all())


rule_repository = RuleRepository()
