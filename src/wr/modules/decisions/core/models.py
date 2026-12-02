"""Pydantic domain models for decisions, topics, superseding chains, conflicts, and grilling packs."""

from __future__ import annotations

from pydantic import BaseModel, Field

from wr.commons.types import DecisionStatus, EntityKind
from wr.modules.docs.public import LinkedSectionGist, LinksResult, SearchHit
from wr.modules.rules.public import Rule
from wr.modules.tickets.public import Ticket, TicketStub


class Decision(BaseModel):
    """A recorded architectural or workflow decision (`D#`)."""

    id: str = Field(description="Monotonic room-scoped decision ID (e.g. 'D1').")
    summary: str = Field(description="Concise one-line statement of the decision.")
    detail: str = Field(default="", description="Optional supporting rationale or constraints.")
    status: DecisionStatus = Field(description="Lifecycle state ('active', 'superseded', or 'archived').")
    superseded_by: str | None = Field(default=None, description="Replacement decision ID if superseded.")
    topic: str = Field(default="", description="Canonical registered topic slug.")
    source_ticket_id: int | None = Field(default=None, description="Optional originating ticket internal ID.")
    created_at: str = Field(description="UTC creation timestamp.")
    updated_at: str = Field(description="UTC last update timestamp.")
    valid_until: str | None = Field(default=None, description="UTC timestamp when validity ended.")
    invalidated_at: str | None = Field(default=None, description="UTC timestamp when superseded/invalidated.")


class DecisionStub(BaseModel):
    """Compact active decision summary used in `wr resume` and `wr grill`."""

    id: str = Field(description="Decision identifier (`D#`).")
    summary: str = Field(description="One-line decision summary.")
    topic: str = Field(default="", description="Optional topic tag.")


class DecisionCreateInput(BaseModel):
    """Validated input payload for creating a new decision."""

    summary: str = Field(description="One-line statement of the decision.")
    detail: str = Field(default="", description="Optional supporting rationale.")
    topic: str = Field(default="", description="Optional registered topic slug.")
    new_topic: bool = Field(default=False, description="When True, auto-register unknown topic slug.")
    ticket_public_id: str | None = Field(default=None, description="Optional source ticket public_id.")
    contradicts: list[str] = Field(default_factory=list, description="Optional conflicting decision IDs (D#).")


class DecisionTopic(BaseModel):
    """Registered decision topic with active decision count."""

    slug: str = Field(description="Canonical topic slug.")
    description: str = Field(default="", description="Optional topic description.")
    active_count: int = Field(default=0, description="Number of active decisions tagged with this topic.")
    created_at: str = Field(description="UTC registration timestamp.")


class DecisionTopicListResult(BaseModel):
    """Result returned by `wr decision topics`."""

    topics: list[DecisionTopic] = Field(default_factory=list, description="Registered topics ordered by slug.")


class DecisionTopicAddResult(BaseModel):
    """Confirmation returned by `wr decision topics add`."""

    topic: DecisionTopic = Field(description="Registered topic.")
    already_existed: bool = Field(default=False, description="True if topic already existed.")


class DecisionTopicMergeResult(BaseModel):
    """Confirmation returned by `wr decision topics merge`."""

    old_slug: str = Field(description="Removed source topic slug.")
    new_slug: str = Field(description="Canonical destination topic slug.")
    decisions_moved: int = Field(default=0, description="Count of decisions updated to `new_slug`.")


class DecisionListResult(BaseModel):
    """Filtered decision listing returned by `wr decision list`."""

    decisions: list[Decision] = Field(default_factory=list, description="Matching decisions.")
    include_history: bool = Field(default=False, description="True if superseded/archived decisions were included.")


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
    current_truth: Decision | None = Field(
        default=None,
        description="Live active replacement followed through `superseded_by` when this decision is superseded.",
    )
    supersession_chain: list[Decision] = Field(
        default_factory=list,
        description="Ordered lineage from this decision through its replacements.",
    )
    conflicts: list[Decision] = Field(
        default_factory=list,
        description="Conflicting decisions linked via `contradicts` (outbound or inbound).",
    )
    links: LinksResult | None = Field(default=None, description="Optional graph links when `--links` is requested.")
    include_history: bool = Field(default=False, description="True when `--history` timestamps/lineage requested.")


class LinkedDecision(BaseModel):
    """Decision linked to a grilling ticket, with supersession and conflict metadata."""

    id: str = Field(description="Decision identifier (`D#`).")
    summary: str = Field(description="One-line decision summary.")
    detail: str = Field(default="", description="Supporting rationale or constraints.")
    topic: str = Field(default="", description="Optional topic tag.")
    superseded_by: str | None = Field(
        default=None, description="Replacement ID if this linked decision was superseded."
    )
    conflicts: list[DecisionStub] = Field(default_factory=list, description="Conflicting decisions linked to this D#.")


class GrillPack(BaseModel):
    """Compact human-in-the-loop grilling context pack returned by `wr grill`."""

    target_ticket: Ticket | None = Field(default=None, description="Focused grilling ticket, if available.")
    open_grilling_tickets: list[TicketStub] = Field(
        default_factory=list,
        description="All currently open grilling tickets.",
    )
    rules: list[Rule] = Field(
        default_factory=list,
        description="Active `grilling` rules auto-injected for HITL sessions.",
    )
    linked_decisions: list[LinkedDecision] = Field(
        default_factory=list,
        description="Decisions linked to the target ticket (with supersession/conflict awareness).",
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
