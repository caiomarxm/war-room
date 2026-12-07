"""Thin CLI handlers for fog: `fog add|list|show|defer|resolve`."""

from __future__ import annotations

import argparse

from wr.cli.context import (
    ActionableArgumentParser,
    build_shared_flags_parser,
    emit_command_output,
    run_with_room_session,
)
from wr.commons.types import FogStatus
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
    )
    fog_sub = p_fog.add_subparsers(dest="fog_cmd", metavar="<action>", required=True)

    p_add = fog_sub.add_parser("add", help="Add an open or deferred fog item", parents=[shared])
    p_add.add_argument("text", help="Fog question text.")
    p_add.add_argument("--until", default=None, help="Defer until an open ticket ID or registered phase slug.")
    p_add.add_argument("--new-phase", action="store_true", help="Register unknown phase slug for --until.")
    p_add.add_argument("--force", action="store_true", help="Create even if a close match exists.")
    p_add.set_defaults(handler=handle_fog_add)

    p_list = fog_sub.add_parser("list", help="List fog items (open by default)", parents=[shared])
    p_list.add_argument("--all", dest="include_all", action="store_true", help="Include deferred and resolved items.")
    p_list.add_argument("--deferred", action="store_true", help="List deferred fog items only.")
    p_list.set_defaults(handler=handle_fog_list)

    p_show = fog_sub.add_parser("show", help="Show fog item details, gate, and resolution trail", parents=[shared])
    p_show.add_argument("fog_id", help="Fog id (e.g. F1).")
    p_show.set_defaults(handler=handle_fog_show)

    p_defer = fog_sub.add_parser("defer", help="Defer a fog item until a phase or ticket", parents=[shared])
    p_defer.add_argument("fog_id", help="Fog id to defer (e.g. F1).")
    p_defer.add_argument("--until", required=True, help="Open ticket ID or registered phase slug.")
    p_defer.add_argument("--new-phase", action="store_true", help="Register unknown phase slug on the fly.")
    p_defer.set_defaults(handler=handle_fog_defer)

    p_resolve = fog_sub.add_parser("resolve", help="Resolve with exactly one outcome", parents=[shared])
    p_resolve.add_argument("fog_id", help="Fog id to resolve.")
    p_resolve.add_argument("--ticket", action="append", default=[], help="Ticket public_id (repeatable).")
    p_resolve.add_argument("--decision", default=None, help="Link resolution to decision D#.")
    p_resolve.add_argument("--out", default=None, help="Mark out of scope with reason.")
    p_resolve.add_argument("--drop", default=None, help="Drop with reason.")
    p_resolve.set_defaults(handler=handle_fog_resolve)


def handle_fog_add(args: argparse.Namespace) -> int:
    """Handle `wr fog add`."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: fog_service.add_fog(
            session,
            text=args.text,
            until=args.until,
            new_phase=bool(args.new_phase),
            force=bool(args.force),
        ),
    )
    gate = f" [deferred: {result.until_target}]" if result.status == FogStatus.DEFERRED and result.until_target else ""
    return emit_command_output(
        args,
        result,
        human_text=f"Added fog {result.id}{gate}: {result.text}",
        command_key="default",
        next_cmd=f"wr fog list -r {args.room}",
    )


def handle_fog_list(args: argparse.Namespace) -> int:
    """Handle `wr fog list`."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: fog_service.list_fog(
            session,
            include_all=bool(args.include_all),
            deferred_only=bool(args.deferred),
        ),
    )
    lines: list[str] = []
    for item in result.items:
        if item.status == FogStatus.DEFERRED and item.until_target:
            lines.append(f"{item.id} [deferred: {item.until_target}]: {item.text}")
        elif item.status == FogStatus.RESOLVED:
            lines.append(f"{item.id} [resolved]: {item.text}")
        else:
            lines.append(f"{item.id}: {item.text}")
    human = "\n".join(lines) if lines else "No matching fog items."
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
    lines = [f"{result.id} [{result.status.value}] {result.text}"]
    if result.until_kind and result.until_target:
        lines.append(f"Deferred until: {result.until_kind.value}:{result.until_target}")
    trail = result.resolution_kind.value if result.resolution_kind else result.status.value
    detail = f" {result.resolution_detail}" if result.resolution_detail else ""
    lines.append(f"Became: {trail}{detail}")
    if result.ticket_public_ids:
        lines.append(f"Tickets: {', '.join(result.ticket_public_ids)}")
    return emit_command_output(args, result, human_text="\n".join(lines), command_key="default")


def handle_fog_defer(args: argparse.Namespace) -> int:
    """Handle `wr fog defer`."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: fog_service.defer_fog(
            session,
            fog_id=args.fog_id,
            until=args.until,
            new_phase=bool(args.new_phase),
        ),
    )
    return emit_command_output(
        args,
        result,
        human_text=f"Deferred fog {result.id} until {result.until_kind.value}:{result.until_target}: {result.text}",
        command_key="default",
        next_cmd=f"wr fog list -r {args.room} --deferred",
    )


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
