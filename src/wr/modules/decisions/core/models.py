"""Pydantic domain models for decisions, supersede outcomes, and HITL grilling packs."""

from __future__ import annotations

from pydantic import BaseModel, Field

from wr.commons.types import DecisionStatus, EntityKind
from wr.modules.docs.public import LinkedSectionGist, SearchHit
from wr.modules.tickets.public import Ticket, TicketStub


class Decision(BaseModel):
    """A recorded architectural or workflow decision (`D#`)."""

    id: str = Field(description="Monotonic room-scoped decision ID (e.g. 'D1').")
    summary: str = Field(description="Concise one-line statement of the decision.")
    detail: str = Field(default="", description="Optional supporting rationale or constraints.")
    status: DecisionStatus = Field(description="Lifecycle state ('active', 'superseded', or 'archived').")
    superseded_by: str | None = Field(default=None, description="Replacement decision ID if superseded.")
    topic: str = Field(default="", description="Short grouping topic (e.g. 'search', 'packaging').")
    source_ticket_id: int | None = Field(default=None, description="Optional originating ticket internal ID.")
    created_at: str = Field(description="UTC creation timestamp.")
    updated_at: str = Field(description="UTC last update timestamp.")


class DecisionStub(BaseModel):
    """Compact active decision summary used in `wr resume` and `wr grill`."""

    id: str = Field(description="Decision identifier (`D#`).")
    summary: str = Field(description="One-line decision summary.")
    topic: str = Field(default="", description="Optional topic tag.")


class DecisionCreateInput(BaseModel):
    """Validated input payload for creating a new decision."""

    summary: str = Field(description="One-line statement of the decision.")
    detail: str = Field(default="", description="Optional supporting rationale.")
    topic: str = Field(default="", description="Optional grouping topic.")
    ticket_public_id: str | None = Field(default=None, description="Optional source ticket public_id.")


class DecisionSupersedeResult(BaseModel):
    """Result returned after marking an existing decision as superseded."""

    superseded_id: str = Field(description="Original decision ID marked as superseded.")
    replaced_by_id: str = Field(description="Newer active decision ID replacing it.")
    replacement_summary: str = Field(description="Summary of the replacement decision.")
    created_new_decision: bool = Field(description="True when a new decision was created inline.")


class DecisionReadResult(BaseModel):
    """Payload returned when reading a single decision via `wr read D#`."""

    entity_kind: EntityKind = Field(default=EntityKind.DECISION, description="Entity kind ('decision').")
    decision: Decision = Field(description="Full decision details.")


class LinkedDecision(BaseModel):
    """Active decision directly linked to a grilling ticket, including concise rationale."""

    id: str = Field(description="Decision identifier (`D#`).")
    summary: str = Field(description="One-line decision summary.")
    detail: str = Field(default="", description="Supporting rationale or constraints.")
    topic: str = Field(default="", description="Optional topic tag.")


class GrillPack(BaseModel):
    """Compact human-in-the-loop grilling context pack returned by `wr grill`."""

    target_ticket: Ticket | None = Field(default=None, description="Focused grilling ticket, if available.")
    open_grilling_tickets: list[TicketStub] = Field(
        default_factory=list,
        description="All currently open grilling tickets.",
    )
    linked_decisions: list[LinkedDecision] = Field(
        default_factory=list,
        description="Active decisions directly linked to the target ticket (with detail).",
    )
    active_decisions: list[DecisionStub] = Field(
        default_factory=list,
        description="Active decisions relevant to the grilling topic.",
    )
    search_hits: list[SearchHit] = Field(
        default_factory=list,
        description="Top FTS5 hits matching keywords from the target ticket question.",
    )
    linked_sections: list[LinkedSectionGist] = Field(
        default_factory=list,
        description="Section gists from documents linked to the target ticket.",
    )
