"""Thin CLI handlers for tickets and ready queue: `ticket add|claim|close|defer|list|reopen|unclaim`, `ready`."""

from __future__ import annotations

import argparse

from wr.cli.context import (
    ActionableArgumentParser,
    build_shared_flags_parser,
    emit_command_output,
    run_with_room_session,
)
from wr.commons.errors import ValidationError
from wr.commons.types import ExecutionMode, TicketStatus, TicketType
from wr.modules.tickets.public import (
    ReadyTicketsResult,
    TicketClaimResult,
    TicketCloseResult,
    TicketCreateInput,
    TicketCreateResult,
    TicketDeferResult,
    TicketListItem,
    TicketListResult,
    TicketReopenResult,
    TicketUnclaimResult,
    ticket_service,
)


def register_ticket_commands(
    subparsers: argparse._SubParsersAction[ActionableArgumentParser],
) -> None:
    """Register `ticket` (add, claim, close, defer, list, reopen, unclaim) and `ready` subparsers."""
    shared = build_shared_flags_parser(suppress_defaults=True)

    p_ticket = subparsers.add_parser(
        "ticket",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Manage work tickets: add, claim, close, defer, list, reopen, unclaim.",
    )
    ticket_sub = p_ticket.add_subparsers(dest="ticket_cmd", metavar="<action>", required=True)

    p_add = ticket_sub.add_parser(
        "add",
        help="Create a ticket in a phase (or deferred with --until)",
        parents=[shared],
        description="Create a ticket. Needs --phase or --until. Search for overlap first; wire --blocked-by now.",
    )
    p_add.add_argument("public_id", help="Readable unique ticket ID (e.g. impl-01, probe).")
    p_add.add_argument(
        "--type",
        dest="ticket_type",
        required=True,
        choices=[item.value for item in TicketType],
        help="Work category (controls ready queue priority).",
    )
    p_add.add_argument("--title", required=True, help="Short action-oriented ticket title.")
    p_add.add_argument("--question", default="", help="Core question or objective.")
    p_add.add_argument(
        "--mode",
        choices=[item.value for item in ExecutionMode],
        default=None,
        help="AFK/HITL (required when --type task).",
    )
    p_add.add_argument("--blocks", action="append", default=[], help="Ticket IDs blocked by this ticket.")
    p_add.add_argument("--blocked-by", action="append", default=[], help="Ticket IDs blocking this ticket.")
    p_add.add_argument("--discovered-from", default=None, help="Parent ticket ID that spawned this ticket.")
    p_add.add_argument("--from-fog", dest="from_fog", default=None, help="Originating fog ID (F#).")
    p_add.add_argument("--phase", default=None, help="Phase it belongs to: current = open now, later = deferred.")
    p_add.add_argument("--until", default=None, help="Defer until an open ticket ID or registered phase slug.")
    p_add.add_argument("--new-phase", action="store_true", help="Register an unknown phase slug.")
    p_add.add_argument("--force", action="store_true", help="Create even if a close match exists.")
    p_add.set_defaults(handler=handle_ticket_add)

    p_claim = ticket_sub.add_parser(
        "claim", help="Atomically claim an open ticket (injects scoped rules)", parents=[shared]
    )
    p_claim.add_argument("public_id", help="Ticket ID to claim.")
    p_claim.add_argument("--assignee", default=None, help="Assignee name (defaults to $USER or 'agent').")
    p_claim.set_defaults(handler=handle_ticket_claim)

    p_close = ticket_sub.add_parser(
        "close", help="Close a ticket (and auto-wake dependent deferred items)", parents=[shared]
    )
    p_close.add_argument("public_id", help="Ticket ID to close.")
    p_close.add_argument(
        "--answer",
        "--note",
        "--reason",
        dest="answer",
        default="",
        help="Recorded conclusion, note, or reason.",
    )
    p_close.add_argument("--decide", default=None, help="Close and create linked decision D# with this summary.")
    p_close.add_argument("--detail", default=None, help="Optional rationale for --decide (defaults to --answer).")
    p_close.add_argument("--topic", default="", help="Canonical topic slug for --decide.")
    p_close.add_argument("--new-topic", action="store_true", help="Register unknown topic slug for --decide.")
    p_close.add_argument(
        "--out", default=None, help="Close and log out-of-scope entry (`what`, or `why` if --why omitted)."
    )
    p_close.add_argument("--why", default=None, help="Reason for --out.")
    p_close.set_defaults(handler=handle_ticket_close)

    p_defer = ticket_sub.add_parser("defer", help="Defer a ticket until a phase or another ticket", parents=[shared])
    p_defer.add_argument("public_id", help="Ticket ID to defer.")
    p_defer.add_argument("--until", required=True, help="Open ticket ID or registered phase slug.")
    p_defer.add_argument("--new-phase", action="store_true", help="Register unknown phase slug on the fly.")
    p_defer.set_defaults(handler=handle_ticket_defer)

    p_list = ticket_sub.add_parser("list", help="List tickets (open + in_progress by default)", parents=[shared])
    p_list.add_argument(
        "--all", dest="include_all", action="store_true", help="Include deferred, closed, and archived."
    )
    p_list.add_argument("--deferred", action="store_true", help="List deferred tickets only.")
    p_list.add_argument("--status", action="append", default=[], help="Filter by status (CSV or repeated).")
    p_list.add_argument("--type", dest="ticket_types", action="append", default=[], help="Filter by ticket type.")
    p_list.set_defaults(handler=handle_ticket_list)

    p_reopen = ticket_sub.add_parser("reopen", help="Reopen a closed ticket back to open", parents=[shared])
    p_reopen.add_argument("public_id", help="Closed ticket ID to reopen.")
    p_reopen.add_argument("--reason", "--note", dest="reason", default="", help="Optional reopen note.")
    p_reopen.set_defaults(handler=handle_ticket_reopen)

    p_unclaim = ticket_sub.add_parser("unclaim", help="Release an in_progress ticket back to open", parents=[shared])
    p_unclaim.add_argument("public_id", help="In-progress ticket ID to unclaim.")
    p_unclaim.add_argument("--reason", "--note", dest="reason", default=None, help="Optional unclaim note.")
    p_unclaim.set_defaults(handler=handle_ticket_unclaim)

    p_ready = subparsers.add_parser(
        "ready",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="List unblocked open tickets for the current wave (never deferred).",
    )
    p_ready.set_defaults(handler=handle_ready)


def handle_ticket_add(args: argparse.Namespace) -> int:
    """Handle `wr ticket add`."""
    payload = TicketCreateInput(
        title=args.title,
        ticket_type=TicketType(args.ticket_type),
        public_id=args.public_id,
        question=args.question,
        blocks=_split_csv_flags(args.blocks),
        blocked_by=_split_csv_flags(args.blocked_by),
        discovered_from=args.discovered_from,
        execution_mode=ExecutionMode(args.mode) if args.mode else None,
        source_fog_id=args.from_fog,
        until=args.until,
        phase=args.phase,
        new_phase=bool(args.new_phase),
        force=bool(args.force),
    )
    result = run_with_room_session(args, lambda session, _t, _s: ticket_service.add_ticket(session, payload))
    return emit_command_output(
        args,
        result,
        human_text=_format_ticket_create_human(result),
        command_key="default",
        next_cmd=f"wr ticket claim {result.public_id}",
    )


def handle_ticket_claim(args: argparse.Namespace) -> int:
    """Handle `wr ticket claim <id>`."""
    result = run_with_room_session(
        args,
        lambda session, _t, settings: ticket_service.claim_ticket(
            session,
            public_id=args.public_id,
            assignee=args.assignee or settings.default_assignee,
        ),
    )
    return emit_command_output(
        args,
        result,
        human_text=_format_ticket_claim_human(result),
        command_key="claim",
        next_cmd=f"wr read {result.public_id}",
    )


def handle_ticket_close(args: argparse.Namespace) -> int:
    """Handle `wr ticket close <id>`."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: ticket_service.close_ticket(
            session,
            public_id=args.public_id,
            answer=args.answer,
            decide_summary=args.decide,
            decide_detail=args.detail,
            decide_topic=args.topic,
            decide_new_topic=bool(args.new_topic),
            out_what=args.out,
            out_why=args.why,
        ),
    )
    return emit_command_output(
        args,
        result,
        human_text=_format_ticket_close_human(result),
        command_key="default",
        next_cmd="wr ready",
    )


def handle_ticket_defer(args: argparse.Namespace) -> int:
    """Handle `wr ticket defer <id> --until <target>`."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: ticket_service.defer_ticket(
            session,
            public_id=args.public_id,
            until=args.until,
            new_phase=bool(args.new_phase),
        ),
    )
    return emit_command_output(
        args,
        result,
        human_text=_format_ticket_defer_human(result),
        command_key="default",
        next_cmd=f"wr ticket list -r {args.room} --deferred",
    )


def handle_ticket_list(args: argparse.Namespace) -> int:
    """Handle `wr ticket list`."""
    status_filters = _parse_ticket_status_filters(args.status)
    type_filters = _parse_ticket_type_filters(args.ticket_types)
    result = run_with_room_session(
        args,
        lambda session, _t, _s: ticket_service.list_tickets(
            session,
            include_all_statuses=bool(args.include_all),
            deferred_only=bool(args.deferred),
            status_filters=status_filters or None,
            type_filters=type_filters or None,
        ),
    )
    room_flag = f" -r {args.room}" if getattr(args, "room", None) else ""
    return emit_command_output(
        args,
        result,
        human_text=_format_ticket_list_human(result),
        command_key="ready",
        next_cmd=f"wr ticket list{room_flag} --json --full",
    )


def handle_ticket_reopen(args: argparse.Namespace) -> int:
    """Handle `wr ticket reopen <id>`."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: ticket_service.reopen_ticket(
            session,
            public_id=args.public_id,
            reason=args.reason,
        ),
    )
    return emit_command_output(
        args,
        result,
        human_text=_format_ticket_reopen_human(result),
        command_key="default",
        next_cmd=f"wr ticket claim {result.public_id}",
    )


def handle_ticket_unclaim(args: argparse.Namespace) -> int:
    """Handle `wr ticket unclaim <id>`."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: ticket_service.unclaim_ticket(
            session,
            public_id=args.public_id,
            reason=args.reason,
        ),
    )
    return emit_command_output(
        args,
        result,
        human_text=_format_ticket_unclaim_human(result),
        command_key="default",
        next_cmd=f"wr ticket claim {result.public_id}",
    )


def handle_ready(args: argparse.Namespace) -> int:
    """Handle `wr ready`."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: ticket_service.find_unblocked_ready_tickets(session),
    )
    room_flag = f" -r {args.room}" if getattr(args, "room", None) else ""
    return emit_command_output(
        args,
        result,
        human_text=_format_ready_human(result),
        command_key="ready",
        next_cmd=f"wr ready{room_flag} --json --full",
    )


def _split_csv_flags(values: list[str]) -> list[str]:
    """Flatten comma-separated and repeated CLI flag values into a clean ID list."""
    parsed: list[str] = []
    for raw in values:
        for item in raw.split(","):
            cleaned = item.strip()
            if cleaned and cleaned not in parsed:
                parsed.append(cleaned)
    return parsed


def _parse_ticket_status_filters(values: list[str]) -> list[TicketStatus]:
    """Parse `--status` flag values into `TicketStatus` enums."""
    valid = ", ".join(item.value for item in TicketStatus)
    parsed: list[TicketStatus] = []
    for raw in _split_csv_flags(values):
        try:
            status = TicketStatus(raw)
        except ValueError:
            raise ValidationError(
                f"Invalid ticket status '{raw}'.",
                hint=f"Valid options: {valid}.",
            ) from None
        if status not in parsed:
            parsed.append(status)
    return parsed


def _parse_ticket_type_filters(values: list[str]) -> list[TicketType]:
    """Parse `--type` flag values into `TicketType` enums."""
    valid = ", ".join(item.value for item in TicketType)
    parsed: list[TicketType] = []
    for raw in _split_csv_flags(values):
        try:
            ticket_type = TicketType(raw)
        except ValueError:
            raise ValidationError(
                f"Invalid ticket type '{raw}'.",
                hint=f"Valid options: {valid}.",
            ) from None
        if ticket_type not in parsed:
            parsed.append(ticket_type)
    return parsed


def _format_ticket_create_human(result: TicketCreateResult) -> str:
    """Format `wr ticket add` output concisely."""
    gate = (
        f" until {result.until_kind.value}:{result.until_target}" if result.until_kind and result.until_target else ""
    )
    line = f"Added ticket {result.public_id} [{result.ticket_type.value}] ({result.status.value}{gate}): {result.title}"
    return f"{line}\n{result.hint}" if result.hint else line


def _format_ticket_defer_human(result: TicketDeferResult) -> str:
    """Format `wr ticket defer` confirmation."""
    return f"Deferred {result.public_id} until {result.until_kind.value}:{result.until_target}: {result.title}"


def _format_ticket_claim_human(result: TicketClaimResult) -> str:
    """Format `wr ticket claim` output, including auto-injected scoped rules if present."""
    lines = [f"Claimed {result.public_id} -> assignee={result.assignee} ({result.status.value})"]
    if result.rules:
        lines.append(f"Rules ({result.ticket_type.value}):")
        for rule in result.rules:
            lines.append(f"  - {rule.id}: {rule.text}")
    return "\n".join(lines)


def _format_ticket_close_human(result: TicketCloseResult) -> str:
    """Format `wr ticket close` output including decision/out and woken deferred IDs."""
    suffix = " (already closed, idempotent)" if result.idempotent else ""
    lines = [f"Closed {result.public_id}{suffix}: {result.title}"]
    if result.decision:
        lines.append(f"Decision {result.decision.decision_id}: {result.decision.summary}")
    if result.out_entry_id:
        lines.append(f"Out of scope: {result.out_entry_id}")
    woken = [*result.woken_tickets, *result.woken_fog]
    if woken:
        lines.append(f"Woken: {', '.join(woken)}")
    return "\n".join(lines)


def _format_ready_human(result: ReadyTicketsResult) -> str:
    """Format `wr ready` tickets one per line in priority order."""
    if not result.tickets:
        return "No unblocked open tickets ready."
    return "\n".join(
        f"{t.public_id} | {t.ticket_type.value} | {t.execution_mode.value if t.execution_mode else '-'} | {t.title}"
        for t in result.tickets
    )


def _format_ticket_list_human(result: TicketListResult) -> str:
    """Format `wr ticket list` rows one per line."""
    if not result.tickets:
        return "No tickets match the current filters."
    return "\n".join(_format_ticket_list_line(item) for item in result.tickets)


def _format_ticket_list_line(item: TicketListItem) -> str:
    """Format one `wr ticket list` row."""
    mode = item.execution_mode.value if item.execution_mode else "-"
    assignee = item.assignee or "-"
    blocked_by = ",".join(item.blocked_by) if item.blocked_by else "-"
    status_str = (
        f"deferred:{item.until_target}"
        if item.status == TicketStatus.DEFERRED and item.until_target
        else item.status.value
    )
    return (
        f"{item.public_id} | {item.ticket_type.value} | {mode} | "
        f"{status_str} | {assignee} | {blocked_by} | {item.title}"
    )


def _format_ticket_reopen_human(result: TicketReopenResult) -> str:
    """Format `wr ticket reopen` confirmation."""
    return f"Reopened {result.public_id} ({result.status.value}): {result.title}"


def _format_ticket_unclaim_human(result: TicketUnclaimResult) -> str:
    """Format `wr ticket unclaim` confirmation."""
    return f"Unclaimed {result.public_id} ({result.status.value}): {result.title}"
