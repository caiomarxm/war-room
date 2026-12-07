"""Thin CLI handlers for documents and retrieval: `doc add|update|list|archive`, `search`, `read`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from wr.cli.context import (
    ActionableArgumentParser,
    build_shared_flags_parser,
    emit_command_output,
    run_with_room_session,
)
from wr.commons.errors import NotFoundError, ValidationError
from wr.commons.formatting import more_footer
from wr.commons.types import DecisionStatus, DocKind, SearchEntityKind
from wr.modules.decisions.public import DecisionReadResult
from wr.modules.docs.public import (
    DocArchiveResult,
    DocFullResult,
    DocListResult,
    DocOutlineResult,
    DocSectionResult,
    DocWriteResult,
    LinksResult,
    SearchHit,
    SearchResult,
    doc_service,
)
from wr.modules.rooms.public import BatchReadResult, ReadEntityResult, room_service
from wr.modules.tickets.public import TicketReadResult

_MAX_DOC_LIST_TEXT = 20


def register_doc_commands(
    subparsers: argparse._SubParsersAction[ActionableArgumentParser],
) -> None:
    """Register `doc` (add, update, list, archive), `search`, and `read` subparsers."""
    shared = build_shared_flags_parser(suppress_defaults=True)

    p_doc = subparsers.add_parser(
        "doc",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Manage sectioned Markdown documents indexed in SQLite FTS5.",
    )
    doc_sub = p_doc.add_subparsers(dest="doc_cmd", metavar="<action>", required=True)

    p_doc_add = doc_sub.add_parser("add", help="Insert a new Markdown doc into FTS5", parents=[shared])
    p_doc_add.add_argument("doc_id", help="Unique document slug (e.g. research/01-fts).")
    p_doc_add.add_argument(
        "--kind",
        required=True,
        choices=[item.value for item in DocKind],
        help="Document kind (research, note, or design).",
    )
    p_doc_add.add_argument("--title", required=True, help="Human-readable document title.")
    p_doc_add.add_argument("--stdin", action="store_true", help="Read Markdown body from stdin.")
    p_doc_add.add_argument("--file", dest="file_path", default=None, help="Read Markdown body from a local file.")
    p_doc_add.set_defaults(handler=handle_doc_add)

    p_doc_update = doc_sub.add_parser("update", help="Replace doc body/title and rebuild FTS5", parents=[shared])
    p_doc_update.add_argument("doc_id", help="Existing document slug to update.")
    p_doc_update.add_argument("--title", default=None, help="Optional replacement title.")
    p_doc_update.add_argument("--stdin", action="store_true", help="Read updated body from stdin.")
    p_doc_update.add_argument("--file", dest="file_path", default=None, help="Read updated body from a file.")
    p_doc_update.set_defaults(handler=handle_doc_update)

    p_doc_list = doc_sub.add_parser("list", help="List documents (active by default, capped at 20)", parents=[shared])
    p_doc_list.add_argument("--kind", default=None, choices=[item.value for item in DocKind], help="Kind filter.")
    p_doc_list.add_argument("--all", dest="include_archived", action="store_true", help="Include archived docs.")
    p_doc_list.set_defaults(handler=handle_doc_list)

    p_doc_archive = doc_sub.add_parser("archive", help="Mark a document archived (idempotent)", parents=[shared])
    p_doc_archive.add_argument("doc_id", help="Document slug to archive.")
    p_doc_archive.set_defaults(handler=handle_doc_archive)

    p_search = subparsers.add_parser(
        "search",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Unified live-hydrated FTS5 search across docs, decisions, tickets, fog, and out.",
    )
    p_search.add_argument("query", help="Search keywords or entity identifier.")
    p_search.add_argument(
        "--kind",
        default=None,
        choices=["doc", "decision", "fog", "ticket", "out"],
        help="Optional kind filter (doc, decision, fog, ticket, or out).",
    )
    p_search.add_argument("--history", action="store_true", help="Include archived, closed, resolved, and superseded.")
    p_search.add_argument("--limit", type=int, default=5, help="Maximum hits (default: 5).")
    p_search.set_defaults(handler=handle_search)

    p_read = subparsers.add_parser(
        "read",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Read docs, decisions (with truth & conflicts), tickets (with rules), or ranges (D10..D20).",
    )
    p_read.add_argument("targets", nargs="+", help="One or more doc IDs, ticket IDs, D# IDs, or ranges (D1..D10).")
    p_read.add_argument("--outline", action="store_true", help="Show document section headings and gists only.")
    p_read.add_argument("--section", default=None, help="Read a single section by heading or index.")
    p_read.add_argument("--links", action="store_true", help="Include outbound and inbound cross-entity links.")
    p_read.add_argument("--history", action="store_true", help="Include timestamps and full supersession lineage.")
    p_read.set_defaults(handler=handle_read)


def handle_doc_add(args: argparse.Namespace) -> int:
    """Handle `wr doc add`."""
    body = _read_markdown_source(use_stdin=bool(args.stdin), file_path=args.file_path, required=True)
    result = run_with_room_session(
        args,
        lambda session, _t, _s: room_service.add_doc(
            session,
            doc_id=args.doc_id,
            kind=DocKind(args.kind),
            title=args.title,
            body=body or "",
        ),
    )
    return emit_command_output(
        args,
        result,
        human_text=_format_doc_write_human("Added", result),
        command_key="default",
        next_cmd=f"wr read {result.doc_id} --outline",
    )


def handle_doc_archive(args: argparse.Namespace) -> int:
    """Handle `wr doc archive <doc-id>`."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: doc_service.archive_doc(session, args.doc_id),
    )
    return emit_command_output(
        args,
        result,
        human_text=_format_doc_archive_human(result),
        command_key="default",
        next_cmd=f"wr read {result.doc_id} --outline",
    )


def handle_doc_update(args: argparse.Namespace) -> int:
    """Handle `wr doc update`."""
    body = _read_markdown_source(use_stdin=bool(args.stdin), file_path=args.file_path, required=False)
    result = run_with_room_session(
        args,
        lambda session, _t, _s: room_service.update_doc(
            session,
            doc_id=args.doc_id,
            body=body,
            title=args.title,
        ),
    )
    return emit_command_output(
        args,
        result,
        human_text=_format_doc_write_human("Updated", result),
        command_key="default",
        next_cmd=f"wr read {result.doc_id} --outline",
    )


def handle_doc_list(args: argparse.Namespace) -> int:
    """Handle `wr doc list`."""
    include_full = bool(getattr(args, "full", False))
    kind = DocKind(args.kind) if args.kind else None
    result = run_with_room_session(
        args,
        lambda session, _t, _s: doc_service.list_docs(
            session,
            kind=kind,
            include_archived=bool(args.include_archived),
        ),
    )
    filters = [f"--kind {args.kind}" if args.kind else "", "--all" if args.include_archived else ""]
    full_cmd = " ".join(["wr doc list -r", args.room, *[flag for flag in filters if flag], "--full"])
    return emit_command_output(
        args,
        result,
        human_text=_format_doc_list_human(result, full=include_full, full_cmd=full_cmd),
        command_key="default",
        next_cmd=full_cmd,
    )


def handle_search(args: argparse.Namespace) -> int:
    """Handle `wr search`."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: room_service.search_knowledge(
            session,
            query=args.query,
            kind=args.kind,
            history=bool(args.history),
            limit=args.limit,
        ),
    )
    room_flag = f" -r {args.room}" if getattr(args, "room", None) else ""
    return emit_command_output(
        args,
        result,
        human_text=_format_search_human(result, room_flag=room_flag, kind=args.kind),
        command_key="search",
        next_cmd=f'wr search "{args.query}"{room_flag} --full',
    )


def handle_read(args: argparse.Namespace) -> int:
    """Handle `wr read <targets...>`."""
    include_full = bool(getattr(args, "full", False))
    result = run_with_room_session(
        args,
        lambda session, _t, _s: room_service.read_entities(
            session,
            targets=list(args.targets),
            outline=bool(args.outline),
            section=args.section,
            links=bool(args.links),
            history=bool(args.history),
            full=include_full,
        ),
    )
    room_flag = f" -r {args.room}" if getattr(args, "room", None) else ""
    targets_str = " ".join(args.targets)
    return emit_command_output(
        args,
        result,
        human_text=_format_read_result_human(result),
        command_key="read",
        next_cmd=f"wr read {targets_str}{room_flag} --full",
    )


def _read_markdown_source(*, use_stdin: bool, file_path: str | None, required: bool) -> str | None:
    """Load Markdown body text from `--stdin` or `--file`, raising a clear error on invalid usage."""
    if use_stdin and file_path:
        raise ValidationError(
            "Pass either `--stdin` or `--file`, not both.",
            hint="Use `--stdin` to pipe text or `--file <path>` to read a file.",
        )
    if use_stdin:
        return sys.stdin.read()
    if file_path:
        path = Path(file_path).expanduser().resolve()
        if not path.is_file():
            raise NotFoundError(
                f"Input file not found: {file_path}",
                hint="Check the path passed to `--file`.",
            )
        with path.open(encoding="utf-8") as handle:
            return handle.read()
    if required:
        raise ValidationError(
            "Provide document body via `--stdin` or `--file <path>`.",
            hint='Example: `printf "## Note\\nBody\\n" | wr doc add note/x --kind note --title X --stdin`.',
        )
    return None


def _format_doc_write_human(verb: str, result: DocWriteResult) -> str:
    """Format `wr doc add` / `wr doc update` confirmation line."""
    return (
        f"{verb} doc {result.doc_id} [{result.kind.value}] — "
        f"{result.section_count} section(s), {result.link_count} link(s), ~{result.token_est} tok"
    )


def _format_doc_archive_human(result: DocArchiveResult) -> str:
    """Format `wr doc archive` confirmation."""
    suffix = " (already archived, idempotent)" if result.idempotent else ""
    return f"Archived doc {result.doc_id} [{result.kind.value}]{suffix}: {result.title}"


def _format_doc_list_human(result: DocListResult, *, full: bool, full_cmd: str) -> str:
    """Format `wr doc list` capped to 20 entries by default unless `--full`."""
    if not result.docs:
        return "No matching documents."
    shown = result.docs if full else result.docs[:_MAX_DOC_LIST_TEXT]
    lines: list[str] = []
    for doc in shown:
        tag = doc.kind.value if doc.status.value == "active" else f"{doc.kind.value}/{doc.status.value}"
        lines.append(f"{doc.doc_id} [{tag}] (~{doc.token_est} tok, {doc.section_count} sec) — {doc.title}")
    if not full and len(result.docs) > len(shown):
        remaining = len(result.docs) - len(shown)
        lines.append(more_footer(remaining, full_cmd))
    return "\n".join(lines)


def _format_search_hit_human(hit: SearchHit) -> str:
    """Format a single unified `wr search` hit with typed status tags."""
    tags: list[str] = [f"[{hit.kind.value}]"]
    if hit.entity_kind == SearchEntityKind.DECISION:
        if hit.status == DecisionStatus.SUPERSEDED.value:
            tags.append(f"[superseded -> {hit.superseded_by}]" if hit.superseded_by else "[superseded]")
        elif hit.status == DecisionStatus.ARCHIVED.value:
            tags.append("[archived]")
    elif hit.entity_kind == SearchEntityKind.SECTION:
        if hit.status == "archived":
            tags.append("[archived]")
    elif hit.entity_kind in (SearchEntityKind.TICKET, SearchEntityKind.FOG):
        if hit.status == "deferred":
            tags.append(f"[deferred: {hit.until_target}]" if hit.until_target else "[deferred]")
        elif hit.status in ("closed", "archived", "resolved"):
            tags.append(f"[{hit.status}]")

    tag_str = " ".join(tags)
    if hit.entity_kind == SearchEntityKind.FOG:
        return f"{hit.id} {tag_str} — {hit.gist}"
    if hit.entity_kind == SearchEntityKind.OUT:
        return f"{hit.id} {tag_str} {hit.heading} — {hit.gist}"
    return f"{hit.id} {tag_str} | {hit.heading} (~{hit.token_est} tok) — {hit.gist}"


def _format_search_human(result: SearchResult, *, room_flag: str = "", kind: str | None = None) -> str:
    """Format `wr search` hits one per line, then one line per folded phase and a footer for hidden hits."""
    base_cmd = f'wr search "{result.query}"{room_flag}' + (f" --kind {kind}" if kind else "")
    lines = [_format_search_hit_human(hit) for hit in result.hits]
    for group in result.folded:
        counts = [f"{group.tickets} closed tickets" if group.tickets else "", f"{group.fog} fog" if group.fog else ""]
        lines.append(f"[folded] {group.phase}: {', '.join(c for c in counts if c)} (`{base_cmd} --history`)")
    hidden = result.total_hits - len(result.hits)
    if hidden > 0:
        lines.append(more_footer(hidden, f"{base_cmd} --limit {result.total_hits}"))
    return "\n".join(lines) if lines else f'No matches for "{result.query}".'


def _format_read_result_human(result: ReadEntityResult | BatchReadResult) -> str:
    """Format single or batch `wr read` output."""
    if isinstance(result, BatchReadResult):
        if not result.items:
            return f"No matching entities for: {', '.join(result.targets)}."
        return "\n---\n".join(_format_single_read_human(item) for item in result.items)
    return _format_single_read_human(result)


def _format_single_read_human(result: ReadEntityResult) -> str:
    """Format one resolved entity read result, including conflicts, current truth, rules, history, and links."""
    if isinstance(result, LinksResult):
        return _format_links_human(result)

    if isinstance(result, DocOutlineResult):
        header = f"{result.doc_id} [{result.kind.value}] — {result.title}"
        rows = [f"  h{s.level} #{s.ord} (~{s.token_est} tok) {s.heading}: {s.gist}" for s in result.sections]
        if result.auto_outlined:
            rows.append(
                f"[auto-outlined: ~{result.total_token_est} tok exceeds 400-tok default; "
                "pass --section <#> or --full to read body]"
            )
        if result.links is not None:
            rows.append(_format_links_human(result.links))
        return "\n".join([header, *rows])

    if isinstance(result, DocSectionResult):
        sec = result.section
        body = f"# {sec.heading} ({result.doc_id}, ~{sec.token_est} tok)\n\n{sec.body}"
        if result.links is not None:
            body += "\n\n" + _format_links_human(result.links)
        return body

    if isinstance(result, DocFullResult):
        body = f"# {result.title} ({result.doc_id})\n\n{result.body}"
        if result.links is not None:
            body += "\n\n" + _format_links_human(result.links)
        return body

    if isinstance(result, DecisionReadResult):
        return _format_decision_read_human(result)

    return _format_ticket_read_human(result)


def _format_decision_read_human(result: DecisionReadResult) -> str:
    """Format a decision read with inline supersession current truth, conflicts, history, and links."""
    dec = result.decision
    if dec.status == DecisionStatus.SUPERSEDED and dec.superseded_by:
        status_label = f"SUPERSEDED by {dec.superseded_by}"
    else:
        status_label = dec.status.value
    topic_label = f" [{dec.topic}]" if dec.topic else ""
    lines = [f"{dec.id} [{status_label}]{topic_label}: {dec.summary}"]
    if dec.detail:
        lines.append(dec.detail)

    if result.current_truth is not None:
        truth = result.current_truth
        detail_part = f" — {truth.detail}" if truth.detail else ""
        lines.append(f"Current truth ({truth.id}): {truth.summary}{detail_part}")

    for conflict in result.conflicts:
        lines.append(f"[CONFLICTS with {conflict.id}]: {conflict.summary}")

    if result.include_history:
        ts_parts = [f"created_at={dec.created_at}"]
        if dec.valid_until:
            ts_parts.append(f"valid_until={dec.valid_until}")
        if dec.invalidated_at:
            ts_parts.append(f"invalidated_at={dec.invalidated_at}")
        lines.append("History: " + " | ".join(ts_parts))
        if len(result.supersession_chain) > 1:
            lineage = " -> ".join(item.id for item in result.supersession_chain)
            lines.append(f"Lineage: {lineage}")

    if result.links is not None:
        lines.append(_format_links_human(result.links))

    return "\n".join(lines)


def _format_ticket_read_human(result: TicketReadResult) -> str:
    """Format a ticket read with scoped rules, deferral gate, history, and links."""
    ticket = result.ticket
    lines = [f"{ticket.public_id} [{ticket.ticket_type.value}/{ticket.status.value}] {ticket.title}"]
    if ticket.until_kind and ticket.until_target:
        lines.append(f"Deferred until: {ticket.until_kind.value}:{ticket.until_target}")
    if ticket.source_fog_id:
        lines.append(f"From fog: {ticket.source_fog_id}")
    if ticket.assignee:
        lines.append(f"Assignee: {ticket.assignee}")
    if ticket.question:
        lines.append(f"Question: {ticket.question}")
    if ticket.answer:
        lines.append(f"Answer: {ticket.answer}")
    if result.rules:
        lines.append(f"Rules ({ticket.ticket_type.value}):")
        for rule in result.rules:
            lines.append(f"  - {rule.id}: {rule.text}")
    if result.include_history:
        ts = [f"created_at={ticket.created_at}"]
        if ticket.deferred_at:
            ts.append(f"deferred_at={ticket.deferred_at}")
        if ticket.claimed_at:
            ts.append(f"claimed_at={ticket.claimed_at}")
        if ticket.closed_at:
            ts.append(f"closed_at={ticket.closed_at}")
        lines.append("History: " + " | ".join(ts))
    if result.links is not None:
        lines.append(_format_links_human(result.links))
    return "\n".join(lines)


def _format_links_human(result: LinksResult) -> str:
    """Format outbound and inbound cross-entity edges concisely."""
    lines = [f"Links for {result.target_kind.value}:{result.target_id} ({result.total_count} total)"]
    for link in result.outbound:
        lines.append(f"  out [{link.link_type.value}] -> {link.dst_kind.value}:{link.dst_id}")
    for link in result.inbound:
        lines.append(f"  in  [{link.link_type.value}] <- {link.src_kind.value}:{link.src_id}")
    return "\n".join(lines)
