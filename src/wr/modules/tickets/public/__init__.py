"""Public cross-module boundary for the tickets module."""

from wr.modules.tickets.core.models import (
    ReadyTicketsResult,
    Ticket,
    TicketClaimResult,
    TicketCloseDecisionResult,
    TicketCloseResult,
    TicketCreateInput,
    TicketCreateResult,
    TicketEdge,
    TicketReadResult,
    TicketStub,
)
from wr.modules.tickets.core.ticket_service import TicketService, ticket_service

__all__ = [
    "ReadyTicketsResult",
    "Ticket",
    "TicketClaimResult",
    "TicketCloseDecisionResult",
    "TicketCloseResult",
    "TicketCreateInput",
    "TicketCreateResult",
    "TicketEdge",
    "TicketReadResult",
    "TicketService",
    "TicketStub",
    "ticket_service",
]
