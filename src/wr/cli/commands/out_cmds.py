"""Thin CLI handlers for out-of-scope add and list."""

from __future__ import annotations

import argparse

from wr.cli.context import (
    ActionableArgumentParser,
    build_shared_flags_parser,
    emit_command_output,
    run_with_room_session,
)
from wr.modules.out.public import out_service


def register_out_commands(
    subparsers: argparse._SubParsersAction[ActionableArgumentParser],
) -> None:
    """Register `out` subcommands."""
    shared = build_shared_flags_parser(suppress_defaults=True)
    p_out = subparsers.add_parser(
        "out",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Record work ruled past the room destination.",
        epilog=(
            "Examples:\n"
            '  wr out add -r alpha "Company memory platform" --why "Local workflow only"\n'
            "  wr out list -r alpha"
        ),
    )
    out_sub = p_out.add_subparsers(dest="out_cmd", metavar="<action>", required=True)

    p_add = out_sub.add_parser(
        "add",
        help="Add an out-of-scope entry",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=('Examples:\n  wr out add -r alpha "Company wiki" --why "Local workflow only"'),
    )
    p_add.add_argument("what", help="What is out of scope.")
    p_add.add_argument("--why", required=True, help="Why it is out of scope.")
    p_add.set_defaults(handler=handle_out_add)

    p_list = out_sub.add_parser(
        "list",
        help="List out-of-scope entries",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n  wr out list -r alpha\n  wr out list -r alpha --json --full",
    )
    p_list.set_defaults(handler=handle_out_list)


def handle_out_add(args: argparse.Namespace) -> int:
    """Handle `wr out add`."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: out_service.add_out(session, what=args.what, why=args.why),
    )
    return emit_command_output(
        args,
        result,
        human_text=f"Added {result.id}: {result.what} — {result.why} (from {result.source_kind.value})",
        command_key="default",
        next_cmd=f"wr out list -r {args.room}",
    )


def handle_out_list(args: argparse.Namespace) -> int:
    """Handle `wr out list`."""
    result = run_with_room_session(args, lambda session, _t, _s: out_service.list_out(session))
    lines = [
        f"{entry.id}: {entry.what} | why={entry.why} | from {entry.source_kind.value}"
        + (f" {entry.source_id}" if entry.source_id else "")
        for entry in result.entries
    ]
    human = "\n".join(lines) if lines else "No out-of-scope entries."
    return emit_command_output(
        args,
        result,
        human_text=human,
        command_key="default",
        next_cmd=f"wr out list -r {args.room} --json --full",
    )
