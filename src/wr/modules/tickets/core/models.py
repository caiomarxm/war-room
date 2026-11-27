"""Pydantic domain models for tickets, ticket stubs, edges, and command responses."""

from __future__ import annotations

from pydantic import BaseModel, Field

from wr.commons.types import EntityKind, ExecutionMode, TicketEdgeType, TicketStatus, TicketType


class Ticket(BaseModel):
    """Full ticket domain model representing a unit of war-room work."""

    id: int = Field(description="Internal integer primary key.")
    public_id: str = Field(description="Stable human-friendly identifier (e.g. 'probe', 'impl-01').")
    title: str = Field(description="Short action-oriented ticket title.")
    ticket_type: TicketType = Field(description="Work category determining ready priority.")
    status: TicketStatus = Field(description="Lifecycle state ('open', 'in_progress', 'closed', 'archived').")
    question: str = Field(default="", description="Core question or objective to answer.")
    answer: str = Field(default="", description="Recorded conclusion when closed.")
    assignee: str | None = Field(default=None, description="Agent or operator who claimed this ticket.")
    claimed_at: str | None = Field(default=None, description="UTC timestamp when the ticket was claimed.")
    created_at: str = Field(description="UTC creation timestamp.")
    closed_at: str | None = Field(default=None, description="UTC timestamp when the ticket was closed.")
    token_budget_hint: int | None = Field(default=None, description="Optional orchestrator token hint.")
    execution_mode: ExecutionMode | None = Field(default=None, description="AFK/HITL execution mode.")
    source_fog_id: str | None = Field(default=None, description="Originating fog id when set.")


class TicketStub(BaseModel):
    """Compact ticket summary used inside `wr resume`, `wr ready`, and `wr grill`."""

    public_id: str = Field(description="Human-friendly ticket identifier.")
    title: str = Field(description="Ticket title.")
    ticket_type: TicketType = Field(description="Ticket category.")
    status: TicketStatus = Field(description="Current ticket status.")
    assignee: str | None = Field(default=None, description="Current assignee if claimed.")
    execution_mode: ExecutionMode | None = Field(default=None, description="AFK/HITL execution mode.")


class TicketEdge(BaseModel):
    """Directed relationship between two tickets using their `public_id` values."""

    from_public_id: str = Field(description="Source ticket public_id.")
    to_public_id: str = Field(description="Destination ticket public_id.")
    edge_type: TicketEdgeType = Field(description="Edge type ('blocks' or 'discovered_from').")


class TicketCreateInput(BaseModel):
    """Validated input model for creating a new ticket."""

    title: str = Field(description="Short title describing the ticket.")
    ticket_type: TicketType = Field(description="Ticket category.")
    public_id: str | None = Field(default=None, description="Optional explicit public_id override.")
    question: str = Field(default="", description="Optional question or scope statement.")
    blocks: list[str] = Field(default_factory=list, description="Public IDs of tickets blocked by this ticket.")
    blocked_by: list[str] = Field(default_factory=list, description="Public IDs of tickets blocking this ticket.")
    discovered_from: str | None = Field(default=None, description="Optional parent ticket public_id.")
    token_budget_hint: int | None = Field(default=None, description="Optional orchestrator token hint.")
    execution_mode: ExecutionMode | None = Field(default=None, description="Required for task tickets.")
    source_fog_id: str | None = Field(default=None, description="Optional fog id (`--from-fog`).")


class TicketCreateResult(BaseModel):
    """Compact confirmation returned after adding a ticket."""

    public_id: str = Field(description="Assigned human-friendly ticket identifier.")
    title: str = Field(description="Ticket title.")
    ticket_type: TicketType = Field(description="Ticket category.")
    status: TicketStatus = Field(description="Initial ticket status ('open').")
    edges_added: int = Field(default=0, description="Number of dependency edges created.")


class TicketClaimResult(BaseModel):
    """Confirmation returned after atomically claiming an open ticket."""

    public_id: str = Field(description="Claimed ticket public_id.")
    title: str = Field(description="Ticket title.")
    ticket_type: TicketType = Field(description="Ticket category.")
    status: TicketStatus = Field(description="New status ('in_progress').")
    assignee: str = Field(description="Assignee recorded on the ticket.")
    claimed_at: str = Field(description="UTC claim timestamp.")
    question: str = Field(default="", description="Ticket question to guide execution.")


class TicketCloseDecisionResult(BaseModel):
    """Optional decision created during ticket close."""

    decision_id: str = Field(description="New D# id.")
    summary: str = Field(description="Decision summary.")


class TicketCloseResult(BaseModel):
    """Confirmation returned after closing a ticket."""

    public_id: str = Field(description="Closed ticket public_id.")
    title: str = Field(description="Ticket title.")
    status: TicketStatus = Field(description="Closed status ('closed').")
    closed_at: str = Field(description="UTC closure timestamp.")
    answer: str = Field(default="", description="Recorded answer text.")
    idempotent: bool = Field(default=False, description="True if already closed with identical answer.")
    decision: TicketCloseDecisionResult | None = Field(default=None, description="Decision created via --decide.")
    out_entry_id: str | None = Field(default=None, description="Out-of-scope entry id when closed with --out.")


class TicketReadResult(BaseModel):
    """Payload returned when reading a single ticket via `wr read <public_id>`."""

    entity_kind: EntityKind = Field(default=EntityKind.TICKET, description="Entity kind ('ticket').")
    ticket: Ticket = Field(description="Full ticket details.")


class ReadyTicketsResult(BaseModel):
    """Priority-ordered list of unblocked open tickets returned by `wr ready`."""

    tickets: list[TicketStub] = Field(default_factory=list, description="Unblocked open tickets in priority order.")


class TicketListItem(BaseModel):
    """One row in `wr ticket list` output."""

    public_id: str = Field(description="Human-friendly ticket identifier.")
    ticket_type: TicketType = Field(description="Ticket category.")
    execution_mode: ExecutionMode | None = Field(default=None, description="AFK/HITL execution mode.")
    status: TicketStatus = Field(description="Current ticket status.")
    assignee: str | None = Field(default=None, description="Current assignee if claimed.")
    blocked_by: list[str] = Field(default_factory=list, description="Public IDs of tickets blocking this ticket.")
    title: str = Field(description="Ticket title.")


class TicketListResult(BaseModel):
    """Filtered ticket listing returned by `wr ticket list`."""

    tickets: list[TicketListItem] = Field(default_factory=list, description="Tickets matching list filters.")


class TicketReopenResult(BaseModel):
    """Confirmation returned after reopening a closed ticket."""

    public_id: str = Field(description="Reopened ticket public_id.")
    title: str = Field(description="Ticket title.")
    status: TicketStatus = Field(description="New status ('open').")
    answer: str = Field(default="", description="Answer text including the reopen note.")


class TicketUnclaimResult(BaseModel):
    """Confirmation returned after unclaiming an in-progress ticket."""

    public_id: str = Field(description="Unclaimed ticket public_id.")
    title: str = Field(description="Ticket title.")
    status: TicketStatus = Field(description="New status ('open').")
    answer: str = Field(default="", description="Answer text, optionally including an unclaim note.")
