"""Pydantic domain models for fog items and command responses."""

from __future__ import annotations

from pydantic import BaseModel, Field

from wr.commons.types import FogResolutionKind, FogStatus


class FogItem(BaseModel):
    """Full fog item domain model."""

    id: str = Field(description="Monotonic fog identifier (F1, F2, ...).")
    text: str = Field(description="Unresolved question or ambiguity.")
    status: FogStatus = Field(description="open or resolved.")
    resolution_kind: FogResolutionKind | None = Field(default=None, description="How the item was resolved.")
    resolution_detail: str = Field(default="", description="Decision id, drop/out reason, or linked ticket ids.")
    resolved_at: str | None = Field(default=None, description="UTC resolution timestamp.")
    created_at: str = Field(description="UTC creation timestamp.")
    ticket_public_ids: list[str] = Field(default_factory=list, description="Tickets linked when resolved as ticket.")


class FogStub(BaseModel):
    """Compact fog line for list and resume output."""

    id: str = Field(description="Fog identifier.")
    text: str = Field(description="Fog question text.")


class FogCreateResult(BaseModel):
    """Confirmation returned after adding a fog item."""

    id: str = Field(description="Allocated fog id.")
    text: str = Field(description="Fog text.")
    status: FogStatus = Field(default=FogStatus.OPEN, description="Always open on create.")


class FogListResult(BaseModel):
    """Open fog items for `wr fog list`."""

    items: list[FogStub] = Field(default_factory=list, description="Open fog items, one per line in human mode.")


class FogResolveResult(BaseModel):
    """Confirmation after resolving a fog item with exactly one outcome."""

    id: str = Field(description="Resolved fog id.")
    resolution_kind: FogResolutionKind = Field(description="Outcome kind.")
    resolution_detail: str = Field(default="", description="Linked ids or reason text.")
    ticket_public_ids: list[str] = Field(default_factory=list, description="Ticket ids when kind is ticket.")
