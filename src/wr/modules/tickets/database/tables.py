"""SQLModel persistence tables for tickets and ticket dependency edges."""

from __future__ import annotations

from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, Integer, UniqueConstraint, text
from sqlmodel import Field, SQLModel


class TicketRow(SQLModel, table=True):
    """SQLModel persistence row for war-room tickets (`tickets`)."""

    __tablename__ = "tickets"
    __table_args__ = (
        CheckConstraint(
            "ticket_type IN ('research','grilling','prototype','impl','task')",
            name="ck_tickets_type",
        ),
        CheckConstraint(
            "status IN ('open','in_progress','deferred','closed','archived')",
            name="ck_tickets_status",
        ),
        Index("tickets_status", "status"),
        Index("tickets_type", "ticket_type"),
    )

    id: int | None = Field(default=None, primary_key=True)
    public_id: str = Field(nullable=False, unique=True)
    title: str = Field(nullable=False)
    ticket_type: str = Field(nullable=False)
    status: str = Field(default="open", nullable=False)
    question: str = Field(default="", nullable=False)
    answer: str = Field(default="", nullable=False)
    assignee: str | None = Field(default=None, nullable=True)
    claimed_at: str | None = Field(default=None, nullable=True)
    created_at: str = Field(
        default="",
        nullable=False,
        sa_column_kwargs={"server_default": text("(datetime('now'))")},
    )
    closed_at: str | None = Field(default=None, nullable=True)
    token_budget_hint: int | None = Field(default=None, nullable=True)
    execution_mode: str | None = Field(default=None, nullable=True)
    source_fog_id: str | None = Field(default=None, nullable=True)
    until_kind: str | None = Field(default=None, nullable=True)
    until_target: str | None = Field(default=None, nullable=True)
    deferred_at: str | None = Field(default=None, nullable=True)
    folded_phase: str | None = Field(default=None, nullable=True)


class TicketEdgeRow(SQLModel, table=True):
    """SQLModel persistence row for directed edges between tickets (`ticket_edges`)."""

    __tablename__ = "ticket_edges"
    __table_args__ = (
        CheckConstraint(
            "edge_type IN ('blocks','discovered_from')",
            name="ck_ticket_edges_type",
        ),
        UniqueConstraint("from_ticket_id", "to_ticket_id", "edge_type", name="uq_ticket_edge"),
        Index("ticket_edges_from", "from_ticket_id"),
        Index("ticket_edges_to", "to_ticket_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    from_ticket_id: int = Field(
        sa_column=Column(Integer, ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False),
    )
    to_ticket_id: int = Field(
        sa_column=Column(Integer, ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False),
    )
    edge_type: str = Field(nullable=False)
