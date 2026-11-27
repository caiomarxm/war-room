"""Thin CLI handlers for decisions and grilling: `decide`, `supersede`, `grill`."""

from __future__ import annotations

import argparse

from wr.cli.context import (
    ActionableArgumentParser,
    build_shared_flags_parser,
    emit_command_output,
    run_with_room_session,
)
from wr.modules.decisions.public import (
    Decision,
    DecisionCreateInput,
    DecisionSupersedeResult,
    GrillPack,
    decision_service,
)


def register_decision_commands(
    subparsers: argparse._SubParsersAction[ActionableArgumentParser],
) -> None:
    """Register `decide`, `supersede`, and `grill` subparsers."""
    shared = build_shared_flags_parser(suppress_defaults=True)

    p_decide = subparsers.add_parser(
        "decide",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Record a new active decision with monotonic ID (D1, D2, ...).",
        epilog=(
            "Examples:\n"
            '  wr decide -r alpha --summary "Use SQLite WAL + FTS5" --topic storage\n'
            '  wr decide -r alpha --summary "Keep runtime minimal" --detail "sqlmodel+pydantic" --ticket impl-01'
        ),
    )
    p_decide.add_argument("--summary", required=True, help="Concise one-line decision statement.")
    p_decide.add_argument("--detail", default="", help="Optional supporting rationale.")
    p_decide.add_argument("--topic", default="", help="Optional topic label (e.g. search, storage).")
    p_decide.add_argument("--ticket", dest="ticket_id", default=None, help="Optional originating ticket public_id.")
    p_decide.set_defaults(handler=handle_decide)

    p_supersede = subparsers.add_parser(
        "supersede",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Mark an existing decision as superseded by another D# or a new inline replacement.",
        epilog=(
            "Examples:\n"
            '  wr supersede D1 -r alpha --replacement-summary "Use Porter tokenizer"\n'
            "  wr supersede D2 -r alpha --by D4"
        ),
    )
    p_supersede.add_argument("decision_id", help="Decision ID to mark superseded (e.g. D1).")
    p_supersede.add_argument("--by", dest="by_id", default=None, help="Existing replacement decision ID (e.g. D4).")
    p_supersede.add_argument(
        "--replacement-summary",
        default=None,
        help="Create a new active decision inline to replace the old one.",
    )
    p_supersede.set_defaults(handler=handle_supersede)

    p_grill = subparsers.add_parser(
        "grill",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Build a compact HITL grilling context pack (capped at 600 tokens unless --full).",
        epilog=("Examples:\n" "  wr grill -r alpha --ticket q1-tokenizer\n" "  wr grill -r alpha --json"),
    )
    p_grill.add_argument("--ticket", dest="ticket_id", default=None, help="Target ticket public_id to grill on.")
    p_grill.set_defaults(handler=handle_grill)


def handle_decide(args: argparse.Namespace) -> int:
    """Handle `wr decide` by calling `decision_service.record_decision`."""
    payload = DecisionCreateInput(
        summary=args.summary,
        detail=args.detail,
        topic=args.topic,
        ticket_public_id=args.ticket_id,
    )
    decision = run_with_room_session(args, lambda session, _t, _s: decision_service.record_decision(session, payload))
    return emit_command_output(
        args,
        decision,
        human_text=_format_decision_human(decision),
        command_key="default",
        next_cmd=f"wr read {decision.id}",
    )


def handle_supersede(args: argparse.Namespace) -> int:
    """Handle `wr supersede <D#>` by calling `decision_service.mark_decision_superseded`."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: decision_service.mark_decision_superseded(
            session,
            old_decision_id=args.decision_id,
            by_decision_id=args.by_id,
            replacement_summary=args.replacement_summary,
        ),
    )
    return emit_command_output(
        args,
        result,
        human_text=_format_supersede_human(result),
        command_key="default",
        next_cmd=f"wr links {result.replaced_by_id}",
    )


def handle_grill(args: argparse.Namespace) -> int:
    """Handle `wr grill` by assembling the HITL grilling pack."""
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
    ticket_flag = f" --ticket {args.ticket_id}" if args.ticket_id else ""
    return emit_command_output(
        args,
        pack,
        human_text=_format_grill_human(pack, full=include_full),
        command_key="grill",
        next_cmd=f"wr grill{room_flag}{ticket_flag} --json --full",
    )


def _format_decision_human(decision: Decision) -> str:
    """Format `wr decide` output concisely."""
    topic_part = f" [{decision.topic}]" if decision.topic else ""
    return f"Recorded {decision.id}{topic_part}: {decision.summary}"


def _format_supersede_human(result: DecisionSupersedeResult) -> str:
    """Format `wr supersede` output concisely."""
    return f"Superseded {result.superseded_id} -> {result.replaced_by_id}: {result.replacement_summary}"


def _format_grill_human(pack: GrillPack, *, full: bool = False) -> str:
    """Format `wr grill` context pack with linked decisions, linked sections, and search hits."""
    lines: list[str] = []
    if pack.target_ticket:
        lines.append(f"Target ticket: {pack.target_ticket.public_id} — {pack.target_ticket.title}")
        if pack.target_ticket.question:
            lines.append(f"Question: {pack.target_ticket.question}")
    else:
        lines.append("Target ticket: none")
    lines.append(f"Open grilling tickets: {len(pack.open_grilling_tickets)}")
    lines.append(f"Active decisions: {len(pack.active_decisions)}")

    if pack.linked_decisions:
        shown_decs = pack.linked_decisions if full else pack.linked_decisions[:6]
        lines.append(f"Linked decisions ({len(pack.linked_decisions)}):")
        for dec in shown_decs:
            topic_part = f" ({dec.topic})" if dec.topic else ""
            detail_clean = " ".join(dec.detail.split())
            if detail_clean:
                detail_text = detail_clean if full or len(detail_clean) <= 200 else f"{detail_clean[:200]}..."
                lines.append(f"  {dec.id}{topic_part}: {dec.summary} — {detail_text}")
            else:
                lines.append(f"  {dec.id}{topic_part}: {dec.summary}")
    elif pack.active_decisions:
        top_decs = pack.active_decisions if full else pack.active_decisions[:3]
        lines.append("Relevant decisions:")
        for stub in top_decs:
            topic_part = f" ({stub.topic})" if stub.topic else ""
            lines.append(f"  {stub.id}{topic_part}: {stub.summary}")

    if pack.linked_sections:
        shown_secs = pack.linked_sections if full else pack.linked_sections[:6]
        lines.append(f"Linked sections ({len(pack.linked_sections)}):")
        for sec in shown_secs:
            lines.append(f"  {sec.doc_id} #{sec.ord} (~{sec.token_est} tok) | {sec.heading} — {sec.gist}")

    shown_hits = pack.search_hits if full else pack.search_hits[:5]
    for hit in shown_hits:
        lines.append(f"  hit: {hit.id} | {hit.heading} (~{hit.token_est} tok) — {hit.gist}")
    return "\n".join(lines)
