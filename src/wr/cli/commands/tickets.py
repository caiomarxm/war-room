"""Thin CLI handlers for tickets and ready queue: `ticket add|claim|close|list|reopen|unclaim`, `ready`."""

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
    TicketListItem,
    TicketListResult,
    TicketReopenResult,
    TicketUnclaimResult,
    ticket_service,
)


def register_ticket_commands(
    subparsers: argparse._SubParsersAction[ActionableArgumentParser],
) -> None:
    """Register `ticket` (add, claim, close, list, reopen, unclaim) and `ready` subparsers."""
    shared = build_shared_flags_parser(suppress_defaults=True)

    p_ticket = subparsers.add_parser(
        "ticket",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Create, claim, list, reopen, unclaim, or close war-room work tickets.",
        epilog=(
            "Examples:\n"
            '  wr ticket add -r alpha --title "Probe FTS5" --type research --question "Is Porter fast?"\n'
            "  wr ticket list -r alpha --status closed --all\n"
            '  wr ticket reopen probe-fts5 -r alpha --reason "Need another pass"'
        ),
    )
    ticket_sub = p_ticket.add_subparsers(dest="ticket_cmd", metavar="<action>", required=True)

    p_add = ticket_sub.add_parser(
        "add",
        help="Create a new open ticket with optional edges",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Add a new open ticket with optional blocking and discovery edges.",
        epilog=(
            "Examples:\n"
            '  wr ticket add -r alpha --title "Lock schema" --type grilling --question "WAL or rollback?"\n'
            '  wr ticket add -r alpha --id impl-01 --title "Build CLI" --type impl --blocked-by lock-schema'
        ),
    )
    p_add.add_argument("--title", required=True, help="Short action-oriented ticket title.")
    p_add.add_argument(
        "--type",
        dest="ticket_type",
        required=True,
        choices=[item.value for item in TicketType],
        help="Work category (controls ready queue priority).",
    )
    p_add.add_argument("--id", dest="public_id", default=None, help="Optional explicit public_id (e.g. impl-01).")
    p_add.add_argument("--question", default="", help="Core question or objective for the ticket.")
    p_add.add_argument(
        "--blocks",
        action="append",
        default=[],
        help="Ticket public_id(s) blocked by this ticket (comma-separated or repeated).",
    )
    p_add.add_argument(
        "--blocked-by",
        action="append",
        default=[],
        help="Ticket public_id(s) that block this ticket (comma-separated or repeated).",
    )
    p_add.add_argument("--discovered-from", default=None, help="Parent ticket public_id that spawned this ticket.")
    p_add.add_argument(
        "--mode",
        choices=[item.value for item in ExecutionMode],
        default=None,
        help="AFK/HITL (required when --type task).",
    )
    p_add.add_argument("--from-fog", dest="from_fog", default=None, help="Link new ticket to fog id F#.")
    p_add.set_defaults(handler=handle_ticket_add)

    p_claim = ticket_sub.add_parser(
        "claim",
        help="Atomically claim an open, unclaimed ticket",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Atomically claim an open, unclaimed ticket (fails closed on race).",
        epilog=(
            "Examples:\n"
            "  wr ticket claim impl-01 -r alpha --assignee agent-1\n"
            "  wr ticket claim probe -r alpha --json"
        ),
    )
    p_claim.add_argument("public_id", help="Ticket public_id to claim.")
    p_claim.add_argument("--assignee", default=None, help="Assignee name (defaults to $USER or 'agent').")
    p_claim.set_defaults(handler=handle_ticket_claim)

    p_close = ticket_sub.add_parser(
        "close",
        help="Close a ticket with an optional answer (idempotent)",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Close a ticket and record its answer (idempotent for identical answer).",
        epilog=(
            "Examples:\n"
            '  wr ticket close probe -r alpha --answer "Verified WAL + FTS5"\n'
            '  wr ticket close impl-01 -r alpha --answer "Shipped" --json'
        ),
    )
    p_close.add_argument("public_id", help="Ticket public_id to close.")
    p_close.add_argument("--answer", default="", help="Concise recorded conclusion or answer.")
    p_close.add_argument("--decide", default=None, help="Close and create linked decision D# with this summary.")
    p_close.add_argument("--out", default=None, help="Close and create linked out-of-scope entry with this why.")
    p_close.set_defaults(handler=handle_ticket_close)

    p_list = ticket_sub.add_parser(
        "list",
        help="List tickets by status (open + in_progress by default)",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="List tickets still in play (open and in_progress by default); use --all for closed/archived.",
        epilog=("Examples:\n" "  wr ticket list -r alpha\n" "  wr ticket list -r alpha --all --type impl --json"),
    )
    p_list.add_argument(
        "--all",
        dest="include_all",
        action="store_true",
        help="Include closed and archived tickets (still respects explicit --status filters).",
    )
    p_list.add_argument(
        "--status",
        action="append",
        default=[],
        help="Filter by status (comma-separated or repeated).",
    )
    p_list.add_argument(
        "--type",
        dest="ticket_types",
        action="append",
        default=[],
        help="Filter by ticket type (comma-separated or repeated).",
    )
    p_list.set_defaults(handler=handle_ticket_list)

    p_reopen = ticket_sub.add_parser(
        "reopen",
        help="Reopen a closed ticket back to open",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Reopen a closed ticket, clearing assignee metadata and appending a reopen note.",
        epilog=(
            "Examples:\n"
            '  wr ticket reopen probe -r alpha --reason "Follow-up work needed"\n'
            "  wr ticket reopen probe -r alpha --reason Retry --json"
        ),
    )
    p_reopen.add_argument("public_id", help="Closed ticket public_id to reopen.")
    p_reopen.add_argument("--reason", required=True, help="Why the ticket is open again (appended to the answer).")
    p_reopen.set_defaults(handler=handle_ticket_reopen)

    p_unclaim = ticket_sub.add_parser(
        "unclaim",
        help="Release an in_progress ticket back to open",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Unclaim an in_progress ticket (no ownership check) and optionally append a reason note.",
        epilog=(
            "Examples:\n"
            "  wr ticket unclaim impl-01 -r alpha\n"
            '  wr ticket unclaim impl-01 -r alpha --reason "Stalled subagent"'
        ),
    )
    p_unclaim.add_argument("public_id", help="In-progress ticket public_id to unclaim.")
    p_unclaim.add_argument("--reason", default=None, help="Optional note appended to the ticket answer.")
    p_unclaim.set_defaults(handler=handle_ticket_unclaim)

    p_ready = subparsers.add_parser(
        "ready",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="List unblocked open tickets ordered by priority (grilling > impl > prototype > research > task).",
        epilog="Examples:\n  wr ready -r alpha\n  wr ready -r alpha --json",
    )
    p_ready.set_defaults(handler=handle_ready)


def handle_ticket_add(args: argparse.Namespace) -> int:
    """Handle `wr ticket add` by building `TicketCreateInput` and calling `ticket_service.add_ticket`."""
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
    """Handle `wr ticket claim <public_id>` via atomic compare-and-set."""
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
        next_cmd=f"wr read {result.public_id} --json --full",
    )


def handle_ticket_close(args: argparse.Namespace) -> int:
    """Handle `wr ticket close <public_id>` with answer-hash idempotency."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: ticket_service.close_ticket(
            session,
            public_id=args.public_id,
            answer=args.answer,
            decide_summary=args.decide,
            out_why=args.out,
        ),
    )
    return emit_command_output(
        args,
        result,
        human_text=_format_ticket_close_human(result),
        command_key="default",
        next_cmd="wr ready --json",
    )


def handle_ticket_list(args: argparse.Namespace) -> int:
    """Handle `wr ticket list` with status and type filters."""
    status_filters = _parse_ticket_status_filters(args.status)
    type_filters = _parse_ticket_type_filters(args.ticket_types)
    result = run_with_room_session(
        args,
        lambda session, _t, _s: ticket_service.list_tickets(
            session,
            include_all_statuses=bool(args.include_all),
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
    """Handle `wr ticket reopen <public_id>` for closed tickets only."""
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
    """Handle `wr ticket unclaim <public_id>` for in_progress tickets."""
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
    """Handle `wr ready` by listing unblocked open tickets in priority order."""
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
                hint=f"Valid options: {valid}. Run `wr ticket list --help`.",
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
                hint=f"Valid options: {valid}. Run `wr ticket list --help`.",
            ) from None
        if ticket_type not in parsed:
            parsed.append(ticket_type)
    return parsed


def _format_ticket_create_human(result: TicketCreateResult) -> str:
    """Format `wr ticket add` output concisely."""
    return f"Added ticket {result.public_id} [{result.ticket_type.value}] ({result.status.value}): {result.title}"


def _format_ticket_claim_human(result: TicketClaimResult) -> str:
    """Format `wr ticket claim` output concisely."""
    return f"Claimed {result.public_id} -> assignee={result.assignee} ({result.status.value})"


def _format_ticket_close_human(result: TicketCloseResult) -> str:
    """Format `wr ticket close` output concisely."""
    suffix = " (already closed, idempotent)" if result.idempotent else ""
    return f"Closed {result.public_id}{suffix}: {result.title}"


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
    return (
        f"{item.public_id} | {item.ticket_type.value} | {mode} | {item.status.value} | "
        f"{assignee} | {blocked_by} | {item.title}"
    )


def _format_ticket_reopen_human(result: TicketReopenResult) -> str:
    """Format `wr ticket reopen` confirmation."""
    return f"Reopened {result.public_id} ({result.status.value}): {result.title}"


def _format_ticket_unclaim_human(result: TicketUnclaimResult) -> str:
    """Format `wr ticket unclaim` confirmation."""
    return f"Unclaimed {result.public_id} ({result.status.value}): {result.title}"
