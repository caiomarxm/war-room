"""Pydantic domain models for fog items, deferrals, and command responses."""

from __future__ import annotations

from pydantic import BaseModel, Field

from wr.commons.types import FogResolutionKind, FogStatus, UntilKind


class FogItem(BaseModel):
    """Full fog item domain model."""

    id: str = Field(description="Monotonic fog identifier (F1, F2, ...).")
    text: str = Field(description="Unresolved question or ambiguity.")
    status: FogStatus = Field(description="open, deferred, or resolved.")
    resolution_kind: FogResolutionKind | None = Field(default=None, description="How the item was resolved.")
    resolution_detail: str = Field(default="", description="Decision id, drop/out reason, or linked ticket ids.")
    resolved_at: str | None = Field(default=None, description="UTC resolution timestamp.")
    created_at: str = Field(description="UTC creation timestamp.")
    until_kind: UntilKind | None = Field(default=None, description="Deferral gate kind ('phase' or 'ticket').")
    until_target: str | None = Field(default=None, description="Phase slug or ticket public_id gate target.")
    deferred_at: str | None = Field(default=None, description="UTC timestamp when deferred.")
    ticket_public_ids: list[str] = Field(default_factory=list, description="Tickets linked when resolved as ticket.")


class FogStub(BaseModel):
    """Compact fog line for list and resume output."""

    id: str = Field(description="Fog identifier.")
    text: str = Field(description="Fog question text.")
    status: FogStatus = Field(default=FogStatus.OPEN, description="Current fog status.")
    until_kind: UntilKind | None = Field(default=None, description="Deferral gate kind when deferred.")
    until_target: str | None = Field(default=None, description="Deferral gate target when deferred.")


class FogCreateResult(BaseModel):
    """Confirmation returned after adding a fog item."""

    id: str = Field(description="Allocated fog id.")
    text: str = Field(description="Fog text.")
    status: FogStatus = Field(default=FogStatus.OPEN, description="open or deferred.")
    until_kind: UntilKind | None = Field(default=None, description="Deferral gate kind when deferred.")
    until_target: str | None = Field(default=None, description="Deferral gate target when deferred.")


class FogDeferResult(BaseModel):
    """Confirmation returned after deferring an existing fog item."""

    id: str = Field(description="Deferred fog id.")
    text: str = Field(description="Fog text.")
    status: FogStatus = Field(default=FogStatus.DEFERRED, description="Updated status ('deferred').")
    until_kind: UntilKind = Field(description="Gate kind ('phase' or 'ticket').")
    until_target: str = Field(description="Gate target.")
    deferred_at: str = Field(description="UTC deferral timestamp.")


class FogListResult(BaseModel):
    """Fog items returned by `wr fog list`."""

    items: list[FogStub] = Field(default_factory=list, description="Matching fog items.")


class FogResolveResult(BaseModel):
    """Confirmation after resolving a fog item with exactly one outcome."""

    id: str = Field(description="Resolved fog id.")
    resolution_kind: FogResolutionKind = Field(description="Outcome kind.")
    resolution_detail: str = Field(default="", description="Linked ids or reason text.")
    ticket_public_ids: list[str] = Field(default_factory=list, description="Ticket ids when kind is ticket.")
