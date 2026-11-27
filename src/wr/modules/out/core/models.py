"""Pydantic domain models for out-of-scope entries."""

from __future__ import annotations

from pydantic import BaseModel, Field

from wr.commons.types import OutOfScopeSource


class OutOfScopeEntry(BaseModel):
    """Full out-of-scope domain model."""

    id: str = Field(description="Monotonic out id (O1, O2, ...).")
    what: str = Field(description="Work or idea ruled past the destination.")
    why: str = Field(description="Reason it is out of scope.")
    source_kind: OutOfScopeSource = Field(description="manual, fog, or ticket provenance.")
    source_id: str = Field(default="", description="Linked fog/ticket id when applicable.")
    created_at: str = Field(description="UTC creation timestamp.")


class OutCreateResult(BaseModel):
    """Confirmation after `wr out add`."""

    id: str = Field(description="Allocated out id.")
    what: str = Field(description="What was ruled out.")
    why: str = Field(description="Why it is out of scope.")
    source_kind: OutOfScopeSource = Field(description="Entry provenance.")


class OutListResult(BaseModel):
    """All out-of-scope entries for `wr out list`."""

    entries: list[OutOfScopeEntry] = Field(default_factory=list, description="Out items newest-first in storage order.")
