"""AFK/HITL execution mode rules derived from ticket type and optional task overrides."""

from __future__ import annotations

from wr.commons.errors import ValidationError
from wr.commons.types import ExecutionMode, TicketType


def resolve_execution_mode(ticket_type: TicketType, explicit_mode: ExecutionMode | None) -> ExecutionMode:
    """Return the effective execution mode, validating `--mode` usage for each ticket type."""
    if ticket_type == TicketType.TASK:
        if explicit_mode is None:
            raise ValidationError(
                "Ticket type `task` requires `--mode afk` or `--mode hitl`.",
                hint='Example: `wr ticket add -r alpha --title "Hook" --type task --mode afk`.',
            )
        return explicit_mode

    if explicit_mode is not None:
        raise ValidationError(
            f"`--mode` is only valid for type `task` (got `{ticket_type.value}`).",
            hint="Omit `--mode` — research/impl are AFK; prototype/grilling are HITL.",
        )

    if ticket_type in {TicketType.RESEARCH, TicketType.IMPL}:
        return ExecutionMode.AFK
    return ExecutionMode.HITL


def execution_mode_for_type(ticket_type: TicketType, stored_mode: str | None) -> ExecutionMode:
    """Resolve display mode from persisted task override or type defaults."""
    if stored_mode:
        return ExecutionMode(stored_mode)
    if ticket_type in {TicketType.RESEARCH, TicketType.IMPL}:
        return ExecutionMode.AFK
    return ExecutionMode.HITL
