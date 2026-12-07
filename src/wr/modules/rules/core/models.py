"""Pydantic domain models for scoped room rules."""

from __future__ import annotations

from pydantic import BaseModel, Field

from wr.commons.types import RuleScope, RuleStatus


class Rule(BaseModel):
    """A standing scoped rule auto-injected into matching workflows."""

    id: str = Field(description="Monotonic rule identifier (R1, R2, ...).")
    text: str = Field(description="Rule statement.")
    scope: RuleScope = Field(default=RuleScope.ALL, description="Injection scope (all|impl|research|grilling).")
    status: RuleStatus = Field(default=RuleStatus.ACTIVE, description="Lifecycle state (active|dropped).")
    created_at: str = Field(description="UTC creation timestamp.")


class RuleListResult(BaseModel):
    """Collection of rules returned by `wr rule list`."""

    scope_filter: RuleScope | None = Field(default=None, description="Optional scope filter applied.")
    rules: list[Rule] = Field(default_factory=list, description="Matching rules ordered by R#.")


class RuleDropResult(BaseModel):
    """Confirmation returned after dropping a rule."""

    id: str = Field(description="Dropped rule ID.")
    text: str = Field(description="Rule statement.")
    scope: RuleScope = Field(description="Rule scope.")
    status: RuleStatus = Field(default=RuleStatus.DROPPED, description="Updated status ('dropped').")
    idempotent: bool = Field(default=False, description="True if already dropped.")


class DefaultRule(BaseModel):
    """One rule parsed from the default rules file (`- <scope>: <text>`)."""

    scope: RuleScope = Field(description="Injection scope for the seeded rule.")
    text: str = Field(description="Rule statement.")


class RuleSeedResult(BaseModel):
    """Outcome of seeding a room from the default rules file."""

    source: str = Field(description="Path of the default rules file that was read.")
    added: list[Rule] = Field(default_factory=list, description="Rules added because the room lacked them.")
    present_count: int = Field(default=0, description="Default rules the room already had (active or dropped).")
