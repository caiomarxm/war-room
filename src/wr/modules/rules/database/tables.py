"""SQLModel persistence table for scoped room rules (`rules`)."""

from __future__ import annotations

from sqlalchemy import CheckConstraint, Index
from sqlalchemy import text as sql_text
from sqlmodel import Field, SQLModel


class RuleRow(SQLModel, table=True):
    """Persistence row for a standing scoped room rule (`rules`)."""

    __tablename__ = "rules"
    __table_args__ = (
        CheckConstraint(
            "scope IN ('all','impl','research','grilling')",
            name="ck_rules_scope",
        ),
        CheckConstraint(
            "status IN ('active','dropped')",
            name="ck_rules_status",
        ),
        Index("rules_scope_status", "scope", "status"),
    )

    id: str = Field(primary_key=True)
    text: str = Field(nullable=False)
    scope: str = Field(default="all", nullable=False)
    status: str = Field(default="active", nullable=False)
    created_at: str = Field(
        default="",
        nullable=False,
        sa_column_kwargs={"server_default": sql_text("(datetime('now'))")},
    )
