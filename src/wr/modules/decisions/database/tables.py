"""SQLModel persistence table for recorded architectural and workflow decisions."""

from __future__ import annotations

from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, Integer, String, text
from sqlmodel import Field, SQLModel


class DecisionRow(SQLModel, table=True):
    """SQLModel persistence row for war-room decisions (`decisions`)."""

    __tablename__ = "decisions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active','superseded','archived')",
            name="ck_decisions_status",
        ),
        Index("decisions_status", "status"),
    )

    id: str = Field(primary_key=True)
    summary: str = Field(nullable=False)
    detail: str = Field(default="", nullable=False)
    status: str = Field(default="active", nullable=False)
    superseded_by: str | None = Field(
        default=None,
        sa_column=Column(String, ForeignKey("decisions.id"), nullable=True),
    )
    topic: str = Field(default="", nullable=False)
    source_ticket_id: int | None = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("tickets.id"), nullable=True),
    )
    created_at: str = Field(
        default="",
        nullable=False,
        sa_column_kwargs={"server_default": text("(datetime('now'))")},
    )
    updated_at: str = Field(
        default="",
        nullable=False,
        sa_column_kwargs={"server_default": text("(datetime('now'))")},
    )
    valid_until: str | None = Field(default=None, nullable=True)
    invalidated_at: str | None = Field(default=None, nullable=True)


class DecisionTopicRow(SQLModel, table=True):
    """Registered canonical decision topics (`decision_topics`)."""

    __tablename__ = "decision_topics"

    slug: str = Field(primary_key=True)
    description: str = Field(default="", nullable=False)
    created_at: str = Field(
        default="",
        nullable=False,
        sa_column_kwargs={"server_default": text("(datetime('now'))")},
    )
