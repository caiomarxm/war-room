"""SQLModel persistence tables for fog items and ticket link rows."""

from __future__ import annotations

from sqlalchemy import CheckConstraint, Column, ForeignKey, Index
from sqlalchemy import text as sql_text
from sqlmodel import Field, SQLModel


class FogItemRow(SQLModel, table=True):
    """Persistence row for an in-scope question not yet sharp enough to ticket (`fog_items`)."""

    __tablename__ = "fog_items"
    __table_args__ = (
        CheckConstraint(
            "status IN ('open','deferred','resolved')",
            name="ck_fog_items_status",
        ),
        Index("fog_items_status", "status"),
    )

    id: str = Field(primary_key=True)
    text: str = Field(nullable=False)
    status: str = Field(default="open", nullable=False)
    resolution_kind: str | None = Field(default=None, nullable=True)
    resolution_detail: str = Field(default="", nullable=False)
    resolved_at: str | None = Field(default=None, nullable=True)
    created_at: str = Field(
        default="",
        nullable=False,
        sa_column_kwargs={"server_default": sql_text("(datetime('now'))")},
    )
    until_kind: str | None = Field(default=None, nullable=True)
    until_target: str | None = Field(default=None, nullable=True)
    deferred_at: str | None = Field(default=None, nullable=True)
    folded_phase: str | None = Field(default=None, nullable=True)


class FogTicketLinkRow(SQLModel, table=True):
    """Links a resolved fog item to one or more tickets it became (`fog_ticket_links`)."""

    __tablename__ = "fog_ticket_links"
    __table_args__ = (Index("fog_ticket_links_fog", "fog_id"),)

    id: int | None = Field(default=None, primary_key=True)
    fog_id: str = Field(
        sa_column=Column(ForeignKey("fog_items.id", ondelete="CASCADE"), nullable=False),
    )
    ticket_public_id: str = Field(nullable=False)
