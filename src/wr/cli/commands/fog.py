"""Thin CLI handlers for fog add, list, show, and resolve."""

from __future__ import annotations

import argparse

from wr.cli.context import (
    ActionableArgumentParser,
    build_shared_flags_parser,
    emit_command_output,
    run_with_room_session,
)
from wr.modules.fog.public import fog_service


def register_fog_commands(
    subparsers: argparse._SubParsersAction[ActionableArgumentParser],
) -> None:
    """Register `fog` subcommands."""
    shared = build_shared_flags_parser(suppress_defaults=True)
    p_fog = subparsers.add_parser(
        "fog",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Track in-scope questions not yet sharp enough to ticket.",
        epilog=(
            "Examples:\n"
            '  wr fog add -r alpha "Which tokenizer?"\n'
            "  wr fog list -r alpha\n"
            "  wr fog show F1 -r alpha\n"
            "  wr fog resolve F1 -r alpha --decision D2"
        ),
    )
    fog_sub = p_fog.add_subparsers(dest="fog_cmd", metavar="<action>", required=True)

    p_add = fog_sub.add_parser(
        "add",
        help="Add an open fog item",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=('Examples:\n  wr fog add -r alpha "Which hook should fire first?"'),
    )
    p_add.add_argument("text", help="Fog question text.")
    p_add.set_defaults(handler=handle_fog_add)

    p_list = fog_sub.add_parser(
        "list",
        help="List open fog items",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n  wr fog list -r alpha\n  wr fog list -r alpha --json",
    )
    p_list.set_defaults(handler=handle_fog_list)

    p_show = fog_sub.add_parser(
        "show",
        help="Show fog item and resolution trail",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n  wr fog show F1 -r alpha\n  wr fog show F1 -r alpha --json",
    )
    p_show.add_argument("fog_id", help="Fog id (e.g. F1).")
    p_show.set_defaults(handler=handle_fog_show)

    p_resolve = fog_sub.add_parser(
        "resolve",
        help="Resolve with exactly one outcome",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  wr fog resolve F1 -r alpha --ticket impl-01\n"
            '  wr fog resolve F2 -r alpha --drop "Not actionable"'
        ),
    )
    p_resolve.add_argument("fog_id", help="Fog id to resolve.")
    p_resolve.add_argument("--ticket", action="append", default=[], help="Ticket public_id (repeatable).")
    p_resolve.add_argument("--decision", default=None, help="Link resolution to decision D#.")
    p_resolve.add_argument("--out", default=None, help="Mark out of scope with reason.")
    p_resolve.add_argument("--drop", default=None, help="Drop with reason.")
    p_resolve.set_defaults(handler=handle_fog_resolve)


def handle_fog_add(args: argparse.Namespace) -> int:
    """Handle `wr fog add`."""
    result = run_with_room_session(args, lambda session, _t, _s: fog_service.add_fog(session, text=args.text))
    return emit_command_output(
        args,
        result,
        human_text=f"Added fog {result.id}: {result.text}",
        command_key="default",
        next_cmd=f"wr fog list -r {args.room}",
    )


def handle_fog_list(args: argparse.Namespace) -> int:
    """Handle `wr fog list`."""
    result = run_with_room_session(args, lambda session, _t, _s: fog_service.list_open_fog(session))
    lines = [f"{item.id}: {item.text}" for item in result.items]
    human = "\n".join(lines) if lines else "No open fog items."
    return emit_command_output(
        args,
        result,
        human_text=human,
        command_key="default",
        next_cmd=f"wr fog list -r {args.room} --json --full",
    )


def handle_fog_show(args: argparse.Namespace) -> int:
    """Handle `wr fog show`."""
    result = run_with_room_session(args, lambda session, _t, _s: fog_service.get_fog(session, args.fog_id))
    trail = result.resolution_kind.value if result.resolution_kind else "open"
    human = f"{result.id} [{result.status.value}] {result.text}\nBecame: {trail} {result.resolution_detail}"
    if result.ticket_public_ids:
        human += f"\nTickets: {', '.join(result.ticket_public_ids)}"
    return emit_command_output(args, result, human_text=human, command_key="default")


def handle_fog_resolve(args: argparse.Namespace) -> int:
    """Handle `wr fog resolve`."""
    tickets = [item.strip() for item in args.ticket if item.strip()] or None
    result = run_with_room_session(
        args,
        lambda session, _t, _s: fog_service.resolve_fog(
            session,
            fog_id=args.fog_id,
            ticket_public_ids=tickets,
            decision_id=args.decision,
            out_why=args.out,
            drop_why=args.drop,
        ),
    )
    return emit_command_output(
        args,
        result,
        human_text=f"Resolved {result.id} -> {result.resolution_kind.value}: {result.resolution_detail}",
        command_key="default",
        next_cmd=f"wr fog show {result.id} -r {args.room}",
    )
