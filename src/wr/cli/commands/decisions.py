"""Thin CLI handlers for decisions and grilling: `decision add|list|topics|supersede`, `grill`."""

from __future__ import annotations

import argparse
import shlex
from typing import TypeVar

from wr.cli.context import (
    ActionableArgumentParser,
    build_shared_flags_parser,
    emit_command_output,
    run_with_room_session,
)
from wr.commons.formatting import more_footer
from wr.commons.types import DecisionStatus
from wr.modules.decisions.public import (
    Decision,
    DecisionCreateInput,
    DecisionListResult,
    DecisionSupersedeResult,
    DecisionTopicAddResult,
    DecisionTopicListResult,
    DecisionTopicMergeResult,
    GrillPack,
    decision_service,
)

_MAX_DECISION_LIST_TEXT = 25
_MAX_GRILL_TEXT_CHARS = 2000
T = TypeVar("T")


def register_decision_commands(
    subparsers: argparse._SubParsersAction[ActionableArgumentParser],
) -> None:
    """Register `decision` (add, list, topics, supersede) and `grill` subparsers."""
    shared = build_shared_flags_parser(suppress_defaults=True)

    p_decision = subparsers.add_parser(
        "decision",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Manage decisions and strict canonical topics.",
    )
    dec_sub = p_decision.add_subparsers(dest="decision_cmd", metavar="<action>", required=True)

    p_add = dec_sub.add_parser("add", help="Record a new active decision (D#)", parents=[shared])
    p_add.add_argument("summary", help="Concise one-line decision statement.")
    p_add.add_argument("--detail", default="", help="Optional supporting rationale.")
    p_add.add_argument("--topic", default="", help="Registered canonical topic slug.")
    p_add.add_argument("--new-topic", action="store_true", help="Register unknown topic slug atomically.")
    p_add.add_argument("--ticket", dest="ticket_id", default=None, help="Originating ticket ID.")
    p_add.add_argument(
        "--contradicts",
        action="append",
        default=[],
        help="Decision ID(s) contradicted by this decision (repeatable or CSV).",
    )
    p_add.set_defaults(handler=handle_decision_add)

    p_list = dec_sub.add_parser(
        "list", help="List decisions with optional topic/query/history filters", parents=[shared]
    )
    p_list.add_argument("--topic", default=None, help="Filter by topic slug.")
    p_list.add_argument("--recent", type=int, default=None, help="Show only the N most recent decisions.")
    p_list.add_argument("--q", dest="query", default=None, help="Filter by keyword query.")
    p_list.add_argument("--history", action="store_true", help="Include superseded and archived decisions.")
    p_list.set_defaults(handler=handle_decision_list)

    p_topics = dec_sub.add_parser(
        "topics",
        help="List, add, or merge canonical decision topics",
        parents=[shared],
    )
    p_topics.set_defaults(handler=handle_decision_topics_list)
    topics_sub = p_topics.add_subparsers(dest="topics_cmd", metavar="<action>", required=False)

    p_topics_add = topics_sub.add_parser("add", help="Register a canonical topic", parents=[shared])
    p_topics_add.add_argument("slug", help="Topic slug to register.")
    p_topics_add.add_argument("--desc", default="", help="Optional topic description.")
    p_topics_add.set_defaults(handler=handle_decision_topics_add)

    p_topics_merge = topics_sub.add_parser("merge", help="Merge an old topic into a canonical topic", parents=[shared])
    p_topics_merge.add_argument("old_slug", help="Topic slug to merge and remove.")
    p_topics_merge.add_argument("new_slug", help="Destination canonical topic slug.")
    p_topics_merge.set_defaults(handler=handle_decision_topics_merge)

    p_supersede = dec_sub.add_parser(
        "supersede", help="Supersede an old decision with D# or inline --summary", parents=[shared]
    )
    p_supersede.add_argument("old_id", help="Decision ID to mark superseded (e.g. D1).")
    p_supersede.add_argument("new_id", nargs="?", default=None, help="Existing replacement decision ID (e.g. D4).")
    p_supersede.add_argument("--summary", default=None, help="Create a new active replacement inline.")
    p_supersede.add_argument("--detail", default="", help="Optional rationale for inline replacement.")
    p_supersede.add_argument("--topic", default=None, help="Optional topic slug for inline replacement.")
    p_supersede.add_argument(
        "--new-topic", action="store_true", help="Register unknown topic slug for inline replacement."
    )
    p_supersede.set_defaults(handler=handle_decision_supersede)

    p_grill = subparsers.add_parser(
        "grill",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Build a compact HITL grilling context pack (with grilling rules & conflict/supersession info).",
    )
    p_grill.add_argument("ticket_id", nargs="?", default=None, help="Optional target ticket ID to grill on.")
    p_grill.set_defaults(handler=handle_grill)


def handle_decision_add(args: argparse.Namespace) -> int:
    """Handle `wr decision add`."""
    contradicts: list[str] = []
    for raw in args.contradicts:
        for item in raw.split(","):
            cleaned = item.strip()
            if cleaned and cleaned not in contradicts:
                contradicts.append(cleaned)

    payload = DecisionCreateInput(
        summary=args.summary,
        detail=args.detail,
        topic=args.topic,
        new_topic=bool(args.new_topic),
        ticket_public_id=args.ticket_id,
        contradicts=contradicts,
    )
    decision = run_with_room_session(args, lambda session, _t, _s: decision_service.record_decision(session, payload))
    return emit_command_output(
        args,
        decision,
        human_text=_format_decision_human(decision),
        command_key="default",
        next_cmd=f"wr read {decision.id}",
    )


def handle_decision_list(args: argparse.Namespace) -> int:
    """Handle `wr decision list`."""
    include_full = bool(getattr(args, "full", False))
    result = run_with_room_session(
        args,
        lambda session, _t, _s: decision_service.list_decisions(
            session,
            topic=args.topic,
            recent=args.recent,
            query=args.query,
            include_history=bool(args.history),
        ),
    )
    filters = [
        f"--topic {args.topic}" if args.topic else "",
        f"--recent {args.recent}" if args.recent is not None else "",
        f"--q {shlex.quote(args.query)}" if args.query else "",
        "--history" if args.history else "",
    ]
    full_cmd = " ".join(["wr decision list -r", args.room, *[flag for flag in filters if flag], "--full"])
    return emit_command_output(
        args,
        result,
        human_text=_format_decision_list_human(result, full=include_full, full_cmd=full_cmd),
        command_key="default",
        next_cmd=full_cmd,
    )


def handle_decision_topics_list(args: argparse.Namespace) -> int:
    """Handle `wr decision topics`."""
    result = run_with_room_session(args, lambda session, _t, _s: decision_service.list_topics(session))
    return emit_command_output(
        args,
        result,
        human_text=_format_topics_list_human(result),
        command_key="default",
        next_cmd=f"wr decision topics -r {args.room} --json",
    )


def handle_decision_topics_add(args: argparse.Namespace) -> int:
    """Handle `wr decision topics add <slug>`."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: decision_service.add_topic(session, slug=args.slug, description=args.desc),
    )
    return emit_command_output(
        args,
        result,
        human_text=_format_topic_add_human(result),
        command_key="default",
        next_cmd=f"wr decision topics -r {args.room}",
    )


def handle_decision_topics_merge(args: argparse.Namespace) -> int:
    """Handle `wr decision topics merge <old> <new>`."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: decision_service.merge_topics(
            session,
            old_slug=args.old_slug,
            new_slug=args.new_slug,
        ),
    )
    return emit_command_output(
        args,
        result,
        human_text=_format_topic_merge_human(result),
        command_key="default",
        next_cmd=f"wr decision topics -r {args.room}",
    )


def handle_decision_supersede(args: argparse.Namespace) -> int:
    """Handle `wr decision supersede <old_id> [<new_id> | --summary ...]`."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: decision_service.mark_decision_superseded(
            session,
            old_decision_id=args.old_id,
            by_decision_id=args.new_id,
            replacement_summary=args.summary,
            replacement_detail=args.detail,
            replacement_topic=args.topic,
            new_topic=bool(args.new_topic),
        ),
    )
    return emit_command_output(
        args,
        result,
        human_text=_format_supersede_human(result),
        command_key="default",
        next_cmd=f"wr read {result.replaced_by_id} --links",
    )


def handle_grill(args: argparse.Namespace) -> int:
    """Handle `wr grill [ticket_id]`."""
    include_full = bool(getattr(args, "full", False))
    pack = run_with_room_session(
        args,
        lambda session, _t, _s: decision_service.build_grill_pack(
            session,
            ticket_public_id=args.ticket_id,
            full=include_full,
        ),
    )
    room_flag = f" -r {args.room}" if getattr(args, "room", None) else ""
    ticket_arg = f" {args.ticket_id}" if args.ticket_id else ""
    full_cmd = f"wr grill{ticket_arg}{room_flag} --full"
    return emit_command_output(
        args,
        pack,
        human_text=_format_grill_human(pack, full=include_full, full_cmd=full_cmd),
        command_key="grill",
        next_cmd=full_cmd,
    )


def _format_decision_human(decision: Decision) -> str:
    """Format `wr decision add` output concisely."""
    topic_part = f" [{decision.topic}]" if decision.topic else ""
    return f"Recorded {decision.id}{topic_part}: {decision.summary}"


def _format_decision_list_human(result: DecisionListResult, *, full: bool, full_cmd: str) -> str:
    """Format `wr decision list` compactly (`D# [topic]: summary`)."""
    if not result.decisions:
        return "No matching decisions."
    shown = result.decisions if full else result.decisions[:_MAX_DECISION_LIST_TEXT]
    lines: list[str] = []
    for dec in shown:
        topic_part = f" [{dec.topic}]" if dec.topic else ""
        status_tag = ""
        if dec.status == DecisionStatus.SUPERSEDED:
            status_tag = f" [SUPERSEDED -> {dec.superseded_by}]" if dec.superseded_by else " [SUPERSEDED]"
        elif dec.status == DecisionStatus.ARCHIVED:
            status_tag = " [ARCHIVED]"
        lines.append(f"{dec.id}{topic_part}{status_tag}: {dec.summary}")
    if not full and len(result.decisions) > len(shown):
        remaining = len(result.decisions) - len(shown)
        lines.append(more_footer(remaining, full_cmd))
    return "\n".join(lines)


def _format_topics_list_human(result: DecisionTopicListResult) -> str:
    """Format `wr decision topics` with active counts."""
    if not result.topics:
        return "No decision topics registered. Use `wr decision topics add <slug>` or `--new-topic`."
    lines: list[str] = []
    for topic in result.topics:
        desc = f" — {topic.description}" if topic.description else ""
        lines.append(f"{topic.slug} ({topic.active_count} active){desc}")
    return "\n".join(lines)


def _format_topic_add_human(result: DecisionTopicAddResult) -> str:
    """Format `wr decision topics add` confirmation."""
    verb = "Updated" if result.already_existed else "Registered"
    desc = f" — {result.topic.description}" if result.topic.description else ""
    return f"{verb} topic '{result.topic.slug}'{desc}"


def _format_topic_merge_human(result: DecisionTopicMergeResult) -> str:
    """Format `wr decision topics merge` confirmation."""
    return f"Merged topic '{result.old_slug}' -> '{result.new_slug}' ({result.decisions_moved} decision(s) updated)"


def _format_supersede_human(result: DecisionSupersedeResult) -> str:
    """Format `wr decision supersede` output concisely."""
    return f"Superseded {result.superseded_id} -> {result.replaced_by_id}: {result.replacement_summary}"


def _format_grill_human(pack: GrillPack, *, full: bool = False, full_cmd: str = "wr grill --full") -> str:
    """Format `wr grill` with grilling rules and conflicts; cuts whole lines to ~2,000 chars and says so."""
    lines: list[str] = []
    hidden = 0

    def take(items: list[T], limit: int) -> list[T]:
        nonlocal hidden
        if full or len(items) <= limit:
            return items
        hidden += len(items) - limit
        return items[:limit]

    if pack.target_ticket:
        lines.append(f"Target ticket: {pack.target_ticket.public_id} — {pack.target_ticket.title}")
        if pack.target_ticket.question:
            lines.append(f"Question: {pack.target_ticket.question}")
    else:
        lines.append("Target ticket: none")
    lines.append(f"Open grilling tickets: {len(pack.open_grilling_tickets)}")
    lines.append(f"Active decisions: {len(pack.active_decisions)}")

    if pack.rules:
        lines.append("Rules (grilling):")
        for rule in pack.rules:
            lines.append(f"  - {rule.id}: {rule.text}")

    if pack.linked_decisions:
        lines.append(f"Linked decisions ({len(pack.linked_decisions)}):")
        for dec in take(pack.linked_decisions, 6):
            topic_part = f" [{dec.topic}]" if dec.topic else ""
            sup_part = f" [SUPERSEDED by {dec.superseded_by}]" if dec.superseded_by else ""
            detail_clean = " ".join(dec.detail.split())
            detail_part = f" — {detail_clean}" if detail_clean else ""
            lines.append(f"  {dec.id}{topic_part}{sup_part}: {dec.summary}{detail_part}")
            for conflict in dec.conflicts:
                lines.append(f"    [CONFLICTS with {conflict.id}]: {conflict.summary}")
    elif pack.active_decisions:
        lines.append("Relevant decisions:")
        for stub in take(pack.active_decisions, 3):
            topic_part = f" [{stub.topic}]" if stub.topic else ""
            lines.append(f"  {stub.id}{topic_part}: {stub.summary}")

    if pack.linked_sections:
        lines.append(f"Linked sections ({len(pack.linked_sections)}):")
        for sec in take(pack.linked_sections, 6):
            lines.append(f"  {sec.doc_id} #{sec.ord} (~{sec.token_est} tok) | {sec.heading} — {sec.gist}")

    for hit in take(pack.search_hits, 5):
        lines.append(f"  hit: {hit.id} | {hit.heading} (~{hit.token_est} tok) — {hit.gist}")

    if not full:
        while len(lines) > 1 and len("\n".join(lines)) > _MAX_GRILL_TEXT_CHARS:
            lines.pop()
            hidden += 1
    if hidden:
        lines.append(more_footer(hidden, full_cmd))
    return "\n".join(lines)
