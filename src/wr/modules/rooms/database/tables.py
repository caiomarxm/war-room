"""SQLModel persistence tables for rooms and phase history."""

from __future__ import annotations

from sqlalchemy import text
from sqlmodel import Field, SQLModel


class RoomRow(SQLModel, table=True):
    """SQLModel persistence row for war-room metadata (`room`)."""

    __tablename__ = "room"

    slug: str = Field(primary_key=True)
    destination: str = Field(default="", nullable=False)
    frontier: str = Field(default="", nullable=False)
    phase: str = Field(default="explore", nullable=False)
    goal: str = Field(default="", nullable=False)
    notes: str = Field(default="", nullable=False)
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


class PhaseHistoryRow(SQLModel, table=True):
    """SQLModel persistence row for chronological phase transitions (`phase_history`)."""

    __tablename__ = "phase_history"

    id: int | None = Field(default=None, primary_key=True)
    phase: str = Field(nullable=False)
    goal: str = Field(default="", nullable=False)
    note: str = Field(default="", nullable=False)
    set_at: str = Field(
        default="",
        nullable=False,
        sa_column_kwargs={"server_default": text("(datetime('now'))")},
    )


class DestinationHistoryRow(SQLModel, table=True):
    """Chronological destination changes for a war room (`destination_history`)."""

    __tablename__ = "destination_history"

    id: int | None = Field(default=None, primary_key=True)
    destination: str = Field(nullable=False)
    set_at: str = Field(
        default="",
        nullable=False,
        sa_column_kwargs={"server_default": text("(datetime('now'))")},
    )


class RoomPhaseRow(SQLModel, table=True):
    """Registered phase registry for a war room (`room_phases`)."""

    __tablename__ = "room_phases"

    slug: str = Field(primary_key=True)
    ord: int = Field(default=0, nullable=False)
    description: str = Field(default="", nullable=False)
    created_at: str = Field(
        default="",
        nullable=False,
        sa_column_kwargs={"server_default": text("(datetime('now'))")},
    )
