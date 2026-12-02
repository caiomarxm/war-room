"""Stateless domain service for scoped room rules (`wr rule`)."""

from __future__ import annotations

from sqlmodel import Session

from wr.commons.errors import NotFoundError, ValidationError
from wr.commons.types import RuleScope, RuleStatus, TicketType, utc_now_iso
from wr.database.meta_repository import meta_repository
from wr.modules.rules.core.models import Rule, RuleDropResult, RuleListResult
from wr.modules.rules.database.rule_repository import rule_repository
from wr.modules.rules.database.tables import RuleRow

_RULE_COUNTER_KEY = "last_rule_id"
_TICKET_TYPE_TO_SCOPE: dict[TicketType, RuleScope] = {
    TicketType.IMPL: RuleScope.IMPL,
    TicketType.RESEARCH: RuleScope.RESEARCH,
    TicketType.GRILLING: RuleScope.GRILLING,
}


class RuleService:
    """Manage scoped room rules (`R1`, `R2`, ...) with automatic workflow injection."""

    def add_rule(
        self: RuleService,
        session: Session,
        *,
        text: str,
        scope: RuleScope = RuleScope.ALL,
    ) -> Rule:
        """Add an active rule with the next monotonic `R#` identifier."""
        clean_text = text.strip()
        if not clean_text:
            raise ValidationError(
                "Rule text cannot be empty.",
                hint='Example: `wr rule add -r alpha "Run ruff before finishing" --for impl`.',
            )
        next_number = meta_repository.allocate_next_counter(session, _RULE_COUNTER_KEY)
        rule_id = f"R{next_number}"
        row = RuleRow(
            id=rule_id,
            text=clean_text,
            scope=scope.value,
            status=RuleStatus.ACTIVE.value,
            created_at=utc_now_iso(),
        )
        saved = rule_repository.save_row(session, row)
        return self._to_model(saved)

    def list_rules(
        self: RuleService,
        session: Session,
        *,
        scope: RuleScope | None = None,
        include_dropped: bool = False,
    ) -> RuleListResult:
        """List active rules (or all rules when `include_dropped=True`), optionally filtered by scope."""
        status_filter = None if include_dropped else RuleStatus.ACTIVE
        rows = rule_repository.list_rules(session, scope=scope, status=status_filter)
        return RuleListResult(scope_filter=scope, rules=[self._to_model(row) for row in rows])

    def list_active_rules_for_scope(self: RuleService, session: Session, scope: RuleScope) -> list[Rule]:
        """Return active rules matching the exact requested scope."""
        rows = rule_repository.list_rules(session, scope=scope, status=RuleStatus.ACTIVE)
        return [self._to_model(row) for row in rows]

    def list_active_rules_for_ticket_type(self: RuleService, session: Session, ticket_type: TicketType) -> list[Rule]:
        """Return active rules matching a ticket type (`impl`, `research`, or `grilling`)."""
        scope = _TICKET_TYPE_TO_SCOPE.get(ticket_type)
        if scope is None:
            return []
        return self.list_active_rules_for_scope(session, scope)

    def drop_rule(self: RuleService, session: Session, rule_id: str) -> RuleDropResult:
        """Mark a rule as `dropped` (idempotent if already dropped)."""
        row = self._require_row(session, rule_id)
        if row.status == RuleStatus.DROPPED.value:
            return RuleDropResult(
                id=row.id,
                text=row.text,
                scope=RuleScope(row.scope),
                status=RuleStatus.DROPPED,
                idempotent=True,
            )
        row.status = RuleStatus.DROPPED.value
        saved = rule_repository.save_row(session, row)
        return RuleDropResult(
            id=saved.id,
            text=saved.text,
            scope=RuleScope(saved.scope),
            status=RuleStatus.DROPPED,
            idempotent=False,
        )

    def _require_row(self: RuleService, session: Session, rule_id: str) -> RuleRow:
        """Fetch rule by `R#` (or bare number) or raise `NotFoundError`."""
        clean = rule_id.strip().upper()
        if clean.isdigit():
            clean = f"R{clean}"
        row = rule_repository.get_by_pk(session, clean)
        if row is None:
            row = rule_repository.get_by_pk(session, rule_id.strip())
        if row is None:
            raise NotFoundError(
                f"Rule '{rule_id}' not found.",
                hint="Run `wr rule list -r <slug>` to see active rules.",
            )
        return row

    @staticmethod
    def _to_model(row: RuleRow) -> Rule:
        """Convert persistence row to domain model."""
        return Rule(
            id=row.id,
            text=row.text,
            scope=RuleScope(row.scope),
            status=RuleStatus(row.status),
            created_at=row.created_at,
        )


rule_service = RuleService()
