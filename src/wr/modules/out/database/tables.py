"""SQLModel persistence table for out-of-scope entries."""

from __future__ import annotations

from sqlalchemy import CheckConstraint, Index, text
from sqlmodel import Field, SQLModel


class OutOfScopeRow(SQLModel, table=True):
    """Persistence row for work ruled past the destination (`out_of_scope`)."""

    __tablename__ = "out_of_scope"
    __table_args__ = (
        CheckConstraint(
            "source_kind IN ('manual','fog','ticket')",
            name="ck_out_source_kind",
        ),
        Index("out_of_scope_source", "source_kind", "source_id"),
    )

    id: str = Field(primary_key=True)
    what: str = Field(nullable=False)
    why: str = Field(nullable=False)
    source_kind: str = Field(default="manual", nullable=False)
    source_id: str = Field(default="", nullable=False)
    created_at: str = Field(
        default="",
        nullable=False,
        sa_column_kwargs={"server_default": text("(datetime('now'))")},
    )
