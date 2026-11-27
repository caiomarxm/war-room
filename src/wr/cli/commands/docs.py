"""Thin CLI handlers for documents and retrieval: `doc add|update`, `search`, `read`, `links`."""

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
from wr.commons.types import DocKind
from wr.modules.decisions.public import DecisionReadResult
from wr.modules.docs.public import (
    DocArchiveResult,
    DocFullResult,
    DocListResult,
    DocOutlineResult,
    DocSectionResult,
    DocWriteResult,
    LinksResult,
    SearchResult,
    doc_service,
)
from wr.modules.rooms.public import room_service
from wr.modules.tickets.public import TicketReadResult


def register_doc_commands(
    subparsers: argparse._SubParsersAction[ActionableArgumentParser],
) -> None:
    """Register `doc` (add, update), `search`, `read`, and `links` subparsers."""
    shared = build_shared_flags_parser(suppress_defaults=True)

    p_doc = subparsers.add_parser(
        "doc",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Add, update, list, or archive sectioned Markdown documents indexed in SQLite FTS5.",
        epilog=(
            "Examples:\n"
            '  cat notes.md | wr doc add -r alpha --doc-id research/01-fts --kind research --title "FTS5" --stdin\n'
            "  wr doc list -r alpha\n"
            "  wr doc archive -r alpha research/01-fts"
        ),
    )
    doc_sub = p_doc.add_subparsers(dest="doc_cmd", metavar="<action>", required=True)

    p_doc_add = doc_sub.add_parser(
        "add",
        help="Insert a new sectioned Markdown doc into FTS5",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Insert a new document, split H2/H3 sections, index in FTS5, and extract links.",
        epilog=(
            "Examples:\n"
            '  printf "## Summary\\nWorks.\\n" | wr doc add -r alpha --doc-id note/q --kind note --title Q --stdin\n'
            '  wr doc add -r alpha --doc-id design/v1 --kind design --title "v1 Design" --file DESIGN.md'
        ),
    )
    p_doc_add.add_argument("--doc-id", required=True, help="Unique document slug (e.g. research/07-fts5).")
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

    p_doc_update = doc_sub.add_parser(
        "update",
        help="Replace doc body/title and rebuild sections and FTS5",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Replace a document's body/title and rebuild its sections, FTS5 entries, and links.",
        epilog=(
            "Examples:\n"
            "  cat updated.md | wr doc update -r alpha --doc-id research/07-fts5 --stdin\n"
            '  wr doc update -r alpha --doc-id design/v1 --file DESIGN.md --title "v1.1 Design"'
        ),
    )
    p_doc_update.add_argument("--doc-id", required=True, help="Existing document slug to update.")
    p_doc_update.add_argument("--title", default=None, help="Optional replacement title.")
    p_doc_update.add_argument("--stdin", action="store_true", help="Read updated Markdown body from stdin.")
    p_doc_update.add_argument("--file", dest="file_path", default=None, help="Read updated body from a local file.")
    p_doc_update.set_defaults(handler=handle_doc_update)

    p_doc_archive = doc_sub.add_parser(
        "archive",
        help="Mark a document archived (idempotent)",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Mark any document as archived (same flag cleanse uses); already archived is a no-op.",
        epilog=(
            "Examples:\n" "  wr doc archive -r alpha research/07-fts5\n" "  wr doc archive -r alpha design/v1 --json"
        ),
    )
    p_doc_archive.add_argument("doc_id", help="Document slug to archive.")
    p_doc_archive.set_defaults(handler=handle_doc_archive)

    p_doc_list = doc_sub.add_parser(
        "list",
        help="List documents (active by default)",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="List documents in the room with kind, section count, and estimated token size.",
        epilog=(
            "Examples:\n"
            "  wr doc list -r alpha\n"
            "  wr doc list -r alpha --kind research\n"
            "  wr doc list -r alpha --all --json"
        ),
    )
    p_doc_list.add_argument(
        "--kind",
        default=None,
        choices=[item.value for item in DocKind],
        help="Optional kind filter (research, note, or design).",
    )
    p_doc_list.add_argument(
        "--all",
        dest="include_archived",
        action="store_true",
        help="Include archived documents alongside active ones.",
    )
    p_doc_list.set_defaults(handler=handle_doc_list)

    p_search = subparsers.add_parser(
        "search",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Search sections and decisions using Porter FTS5 BM25 plus ID/path boost.",
        epilog=(
            "Examples:\n"
            '  wr search "tokenizer benchmark" -r alpha\n'
            '  wr search "07-fts5" -r alpha --kind research --limit 5 --json'
        ),
    )
    p_search.add_argument("query", help="Search keywords or doc/decision identifier.")
    p_search.add_argument(
        "--kind",
        default=None,
        choices=[item.value for item in DocKind] + ["decision"],
        help="Optional kind filter (research, note, design, or decision).",
    )
    p_search.add_argument("--limit", type=int, default=5, help="Maximum hits to return (default: 5).")
    p_search.set_defaults(handler=handle_search)

    p_read = subparsers.add_parser(
        "read",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Read a document (full, --outline, or --section), a ticket, or a decision (D#).",
        epilog=(
            "Examples:\n"
            "  wr read research/07-fts5 -r alpha --outline\n"
            '  wr read research/07-fts5 -r alpha --section "Latency results"\n'
            "  wr read D1 -r alpha --json"
        ),
    )
    p_read.add_argument("target", help="Document slug, ticket public_id, or decision ID (D#).")
    p_read.add_argument("--outline", action="store_true", help="Show document section headings and gists only.")
    p_read.add_argument("--section", default=None, help="Read a single section by heading or numeric ID.")
    p_read.set_defaults(handler=handle_read)

    p_links = subparsers.add_parser(
        "links",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Show outbound and inbound cross-entity links (capped at 30).",
        epilog="Examples:\n  wr links research/07-fts5 -r alpha\n  wr links D3 -r alpha --json",
    )
    p_links.add_argument("target", help="Doc slug, ticket public_id, decision ID (D#), or artifact ID.")
    p_links.set_defaults(handler=handle_links)


def handle_doc_add(args: argparse.Namespace) -> int:
    """Handle `wr doc add` by loading Markdown input and calling `room_service.add_doc`."""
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
    """Handle `wr doc archive <doc-id>` by marking the document archived."""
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
    """Handle `wr doc update` by loading optional Markdown input and calling `room_service.update_doc`."""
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
    """Handle `wr doc list` by listing documents with section count and token estimates."""
    kind = DocKind(args.kind) if args.kind else None
    result = run_with_room_session(
        args,
        lambda session, _t, _s: doc_service.list_docs(
            session,
            kind=kind,
            include_archived=bool(args.include_archived),
        ),
    )
    room_flag = f" -r {args.room}" if getattr(args, "room", None) else ""
    return emit_command_output(
        args,
        result,
        human_text=_format_doc_list_human(result),
        command_key="default",
        next_cmd=f"wr doc list{room_flag} --json --full",
    )


def handle_search(args: argparse.Namespace) -> int:
    """Handle `wr search` by delegating to `room_service.search_knowledge`."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: room_service.search_knowledge(
            session,
            query=args.query,
            kind=args.kind,
            limit=args.limit,
        ),
    )
    room_flag = f" -r {args.room}" if getattr(args, "room", None) else ""
    return emit_command_output(
        args,
        result,
        human_text=_format_search_human(result),
        command_key="search",
        next_cmd=f'wr search "{args.query}"{room_flag} --json --full',
    )


def handle_read(args: argparse.Namespace) -> int:
    """Handle `wr read <target>` across documents, sections, tickets, and decisions."""
    include_full = bool(getattr(args, "full", False))
    result = run_with_room_session(
        args,
        lambda session, _t, _s: room_service.read_entity(
            session,
            target=args.target,
            outline=bool(args.outline),
            section=args.section,
            full=include_full,
        ),
    )
    room_flag = f" -r {args.room}" if getattr(args, "room", None) else ""
    return emit_command_output(
        args,
        result,
        human_text=_format_read_human(result),
        command_key="default",
        next_cmd=f"wr read {args.target}{room_flag} --json --full",
    )


def handle_links(args: argparse.Namespace) -> int:
    """Handle `wr links <target>` by returning outbound and inbound cross-entity edges."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: room_service.get_entity_links(session, target=args.target),
    )
    room_flag = f" -r {args.room}" if getattr(args, "room", None) else ""
    return emit_command_output(
        args,
        result,
        human_text=_format_links_human(result),
        command_key="default",
        next_cmd=f"wr links {args.target}{room_flag} --json --full",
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
            hint='Example: `printf "## Note\\nBody\\n" | wr doc add --doc-id note/x --kind note --title X --stdin`.',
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


def _format_doc_list_human(result: DocListResult) -> str:
    """Format `wr doc list` one compact line per document."""
    if not result.docs:
        return "No matching documents."
    lines: list[str] = []
    for doc in result.docs:
        tag = doc.kind.value if doc.status.value == "active" else f"{doc.kind.value}/{doc.status.value}"
        lines.append(f"{doc.doc_id} [{tag}] (~{doc.token_est} tok, {doc.section_count} sec) — {doc.title}")
    return "\n".join(lines)


def _format_search_human(result: SearchResult) -> str:
    """Format `wr search` hits one per line."""
    if not result.hits:
        return f'No matches for "{result.query}".'
    return "\n".join(
        f"{hit.id} [{hit.kind.value}] | {hit.heading} (~{hit.token_est} tok) — {hit.gist}" for hit in result.hits
    )


def _format_read_human(
    result: DocFullResult | DocOutlineResult | DocSectionResult | DecisionReadResult | TicketReadResult,
) -> str:
    """Format `wr read` output depending on which entity variant was resolved."""
    if isinstance(result, DocOutlineResult):
        header = f"{result.doc_id} [{result.kind.value}] — {result.title}"
        rows = [f"  h{s.level} #{s.ord} (~{s.token_est} tok) {s.heading}: {s.gist}" for s in result.sections]
        if result.auto_outlined:
            rows.append(
                f"[auto-outlined: ~{result.total_token_est} tok exceeds 400-tok default; "
                "pass --section <#> or --full to read body]"
            )
        return "\n".join([header, *rows])
    if isinstance(result, DocSectionResult):
        sec = result.section
        return f"# {sec.heading} ({result.doc_id}, ~{sec.token_est} tok)\n\n{sec.body}"
    if isinstance(result, DocFullResult):
        return f"# {result.title} ({result.doc_id})\n\n{result.body}"
    if isinstance(result, DecisionReadResult):
        dec = result.decision
        sup = f" -> superseded by {dec.superseded_by}" if dec.superseded_by else ""
        lines = [f"{dec.id} [{dec.status.value}{sup}] ({dec.topic or '-'}): {dec.summary}"]
        if dec.detail:
            lines.append(dec.detail)
        return "\n".join(lines)
    ticket = result.ticket
    lines = [f"{ticket.public_id} [{ticket.ticket_type.value}/{ticket.status.value}] {ticket.title}"]
    if ticket.source_fog_id:
        lines.append(f"From fog: {ticket.source_fog_id}")
    if ticket.assignee:
        lines.append(f"Assignee: {ticket.assignee}")
    if ticket.question:
        lines.append(f"Question: {ticket.question}")
    if ticket.answer:
        lines.append(f"Answer: {ticket.answer}")
    return "\n".join(lines)


def _format_links_human(result: LinksResult) -> str:
    """Format `wr links` outbound and inbound edges concisely."""
    lines = [f"Links for {result.target_kind.value}:{result.target_id} ({result.total_count} total)"]
    for link in result.outbound:
        lines.append(f"  out [{link.link_type.value}] -> {link.dst_kind.value}:{link.dst_id}")
    for link in result.inbound:
        lines.append(f"  in  [{link.link_type.value}] <- {link.src_kind.value}:{link.src_id}")
    return "\n".join(lines)
