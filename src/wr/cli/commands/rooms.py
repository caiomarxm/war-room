"""Thin CLI handlers for room lifecycle: init, list, resume, phase, cleanse, backup, export."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from wr.cli.context import (
    ActionableArgumentParser,
    build_shared_flags_parser,
    emit_command_output,
    resolve_target_room,
    run_with_room_session,
    use_json_output,
)
from wr.modules.rooms.public import (
    BackupResult,
    CleanseReport,
    InitRoomResult,
    PhaseHistoryResult,
    PhaseSetResult,
    ResumePayload,
    RoomListResult,
    cleanse_service,
    room_service,
)
from wr.settings import WarRoomSettings


def register_room_commands(
    subparsers: argparse._SubParsersAction[ActionableArgumentParser],
) -> None:
    """Register room lifecycle, phase, cleanse, backup, and export subparsers."""
    shared = build_shared_flags_parser(suppress_defaults=True)

    p_init = subparsers.add_parser(
        "init",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Initialize a new war room directory, prototypes/, artifacts/, and warroom.db.",
        epilog=("Examples:\n" '  wr init my-project --destination "Ship v1 CLI"\n' "  wr init my-project --json"),
    )
    p_init.add_argument("slug", help="Unique directory slug for the war room.")
    p_init.add_argument("--destination", default="", help="High-level destination or objective.")
    p_init.add_argument("--notes", default="", help="Standing room notes (stored on room row).")
    p_init.set_defaults(handler=handle_init)

    p_room = subparsers.add_parser(
        "room",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Room metadata: notes, destination history, and show.",
        epilog=(
            "Examples:\n"
            '  wr room notes -r alpha "Plain English, brief."\n'
            '  wr room destination -r alpha "Ship wr v2"\n'
            "  wr room show -r alpha"
        ),
    )
    room_sub = p_room.add_subparsers(dest="room_cmd", metavar="<action>", required=True)
    p_room_notes = room_sub.add_parser(
        "notes",
        help="Read or replace standing room notes",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  wr room notes -r alpha\n"
            '  wr room notes -r alpha "Plain English, brief, evidence over opinion."'
        ),
    )
    p_room_notes.add_argument("text", nargs="?", default=None, help="Notes text to set; omit to read current notes.")
    p_room_notes.set_defaults(handler=handle_room_notes)
    p_room_dest = room_sub.add_parser(
        "destination",
        help="Set destination and keep history",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=('Examples:\n  wr room destination -r alpha "Ship wr CLI v1"'),
    )
    p_room_dest.add_argument("destination", help="New destination text.")
    p_room_dest.set_defaults(handler=handle_room_destination)
    p_room_show = room_sub.add_parser(
        "show",
        help="Show room metadata and destination history",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n  wr room show -r alpha\n  wr room show -r alpha --json",
    )
    p_room_show.set_defaults(handler=handle_room_show)

    p_list = subparsers.add_parser(
        "list",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="List all initialized war rooms under WR_HOME (one line per room).",
        epilog="Examples:\n  wr list\n  wr list --json",
    )
    p_list.set_defaults(handler=handle_list)

    p_resume = subparsers.add_parser(
        "resume",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Print cold-start war-room orientation pack (capped at 600 tokens unless --full).",
        epilog="Examples:\n  wr resume -r my-project\n  wr resume -r my-project --json --full",
    )
    p_resume.set_defaults(handler=handle_resume)

    p_phase = subparsers.add_parser(
        "phase",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Update the active phase or inspect phase transition history.",
        epilog=(
            "Examples:\n"
            '  wr phase set -r my-project --phase build --goal "Ship CLI" --note "Spec locked"\n'
            "  wr phase history -r my-project --limit 5"
        ),
    )
    phase_sub = p_phase.add_subparsers(dest="phase_cmd", metavar="<action>", required=True)

    p_phase_set = phase_sub.add_parser(
        "set",
        help="Update active phase/goal and append phase_history",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Set the current phase, active goal, and append a phase_history entry.",
        epilog=(
            "Examples:\n"
            '  wr phase set -r alpha --phase design --goal "Lock schema"\n'
            '  wr phase set -r alpha --phase build --goal "Implement CLI" --note "Signed off"'
        ),
    )
    p_phase_set.add_argument("--phase", required=True, help="New phase name (e.g. explore, design, build).")
    p_phase_set.add_argument("--goal", default=None, help="Updated active goal for this phase.")
    p_phase_set.add_argument("--note", default="", help="Short transition note stored in phase_history.")
    p_phase_set.add_argument("--frontier", default=None, help="Optional newline-separated frontier bullets.")
    p_phase_set.set_defaults(handler=handle_phase_set)

    p_phase_hist = phase_sub.add_parser(
        "history",
        help="List recent phase transitions",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Show recent phase transitions for the room.",
        epilog="Examples:\n  wr phase history -r alpha\n  wr phase history -r alpha --limit 3 --json",
    )
    p_phase_hist.add_argument("--limit", type=int, default=10, help="Maximum number of transitions (default: 10).")
    p_phase_hist.set_defaults(handler=handle_phase_history)

    p_cleanse = subparsers.add_parser(
        "cleanse",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Analyze reachability, safely archive unprotected DB rows, and optionally prune prototypes/.",
        epilog=(
            "Examples:\n" "  wr cleanse -r alpha --dry-run\n" "  wr cleanse -r alpha --apply --prune-prototypes --trash"
        ),
    )
    p_cleanse.add_argument("--dry-run", action="store_true", help="Report safe candidates without modifying anything.")
    p_cleanse.add_argument("--apply", action="store_true", help="Archive safe unprotected DB rows (no disk deletes).")
    p_cleanse.add_argument(
        "--prune-prototypes",
        action="store_true",
        help="Remove or trash safe unreferenced paths under prototypes/.",
    )
    p_cleanse.add_argument(
        "--trash",
        action="store_true",
        help="Move pruned prototypes into /tmp/wr-trash-<slug>-<ts>/ instead of deleting.",
    )
    p_cleanse.set_defaults(handler=handle_cleanse)

    p_backup = subparsers.add_parser(
        "backup",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Checkpoint WAL and write a verified backup copy of warroom.db.",
        epilog="Examples:\n  wr backup -r alpha\n  wr backup -r alpha --to /tmp/alpha-backup.db --json",
    )
    p_backup.add_argument("--to", dest="to_path", default=None, help="Destination file (default: warroom.db.bak).")
    p_backup.set_defaults(handler=handle_backup)

    p_export = subparsers.add_parser(
        "export",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Export room metadata/decisions/tickets as JSON, or render active design docs to Markdown.",
        epilog=("Examples:\n" "  wr export -r alpha --json\n" "  wr export -r alpha --design --out DESIGN.md"),
    )
    p_export.add_argument("--design", action="store_true", help="Render active kind=design docs to Markdown.")
    p_export.add_argument("--out", dest="out_path", default=None, help="Write export output to a file path.")
    p_export.set_defaults(handler=handle_export)


def handle_init(args: argparse.Namespace) -> int:
    """Handle `wr init <slug>` by delegating to `room_service.init_room`."""
    settings = WarRoomSettings.from_env()
    result = room_service.init_room(
        settings,
        slug=args.slug,
        destination=args.destination,
        notes=getattr(args, "notes", "") or "",
    )
    if result.warning and not use_json_output(args):
        print(f"Warning: {result.warning}", file=sys.stderr)
    return emit_command_output(
        args,
        result,
        human_text=_format_init_human(result),
        command_key="default",
        next_cmd=f"wr resume -r {result.room.slug} --json",
    )


def handle_room_notes(args: argparse.Namespace) -> int:
    """Handle `wr room notes` (read when `text` omitted; replace when provided)."""
    if args.text is None:
        room = run_with_room_session(args, lambda session, _t, _s: room_service.get_room(session))
        human = room.notes.strip() or f"(no notes for '{room.slug}')"
        return emit_command_output(
            args,
            room,
            human_text=human,
            command_key="default",
            next_cmd=f"wr room notes -r {room.slug} --json --full",
        )
    room = run_with_room_session(args, lambda session, _t, _s: room_service.set_room_notes(session, notes=args.text))
    return emit_command_output(
        args,
        room,
        human_text=f"Updated notes for '{room.slug}' ({len(room.notes)} chars)",
        command_key="default",
        next_cmd=f"wr resume -r {room.slug}",
    )


def handle_room_destination(args: argparse.Namespace) -> int:
    """Handle `wr room destination`."""
    room = run_with_room_session(
        args,
        lambda session, _t, _s: room_service.set_room_destination(session, destination=args.destination),
    )
    return emit_command_output(
        args,
        room,
        human_text=f"Destination set for '{room.slug}': {room.destination}",
        command_key="default",
        next_cmd=f"wr room show -r {room.slug}",
    )


def handle_room_show(args: argparse.Namespace) -> int:
    """Handle `wr room show`."""
    include_full = bool(getattr(args, "full", False))
    result = run_with_room_session(args, lambda session, _t, _s: room_service.get_room_show(session))
    hist = ", ".join(f"{item.destination} ({item.set_at})" for item in result.destination_history)
    notes_clean = result.room.notes.strip()
    if not notes_clean:
        notes_line = "Notes: (none)"
    elif include_full or len(notes_clean) <= 300:
        notes_line = f"Notes ({len(notes_clean)} chars):\n{notes_clean}"
    else:
        notes_line = (
            f"Notes ({len(notes_clean)} chars; run `wr room notes -r {result.room.slug}` for full):\n"
            f"{notes_clean[:300]}..."
        )
    human = (
        f"Room {result.room.slug}\n"
        f"Destination: {result.room.destination}\n"
        f"{notes_line}\n"
        f"History: {hist or '(none)'}"
    )
    return emit_command_output(
        args,
        result,
        human_text=human,
        command_key="default",
        next_cmd=f"wr room show -r {result.room.slug} --json --full",
    )


def handle_list(args: argparse.Namespace) -> int:
    """Handle `wr list` by listing all rooms discovered under `WR_HOME`."""
    settings = WarRoomSettings.from_env()
    result = room_service.list_rooms(settings)
    return emit_command_output(
        args,
        result,
        human_text=_format_list_human(result),
        command_key="default",
        next_cmd="wr list --json --full",
    )


def handle_resume(args: argparse.Namespace) -> int:
    """Handle `wr resume` by assembling the cold-start orientation snapshot."""
    include_full = bool(getattr(args, "full", False))
    payload = run_with_room_session(
        args,
        lambda session, _target, _s: room_service.build_resume_pack(session, full=include_full),
    )
    return emit_command_output(
        args,
        payload,
        human_text=_format_resume_human(payload, full=include_full),
        command_key="resume",
        next_cmd=f"wr resume -r {payload.slug} --json --full",
    )


def handle_phase_set(args: argparse.Namespace) -> int:
    """Handle `wr phase set` by updating phase/goal and recording a phase_history entry."""
    result = run_with_room_session(
        args,
        lambda session, _target, _s: room_service.set_phase(
            session,
            phase=args.phase,
            goal=args.goal,
            note=args.note,
            frontier=args.frontier,
        ),
    )
    return emit_command_output(
        args,
        result,
        human_text=_format_phase_set_human(result),
        command_key="default",
        next_cmd=f"wr phase history -r {result.slug} --json",
    )


def handle_phase_history(args: argparse.Namespace) -> int:
    """Handle `wr phase history` by returning recent phase transitions."""
    result = run_with_room_session(
        args,
        lambda session, _target, _s: room_service.get_phase_history(session, limit=args.limit),
    )
    return emit_command_output(
        args,
        result,
        human_text=_format_phase_history_human(result),
        command_key="default",
        next_cmd=f"wr phase history -r {result.slug} --json --full",
    )


def handle_cleanse(args: argparse.Namespace) -> int:
    """Handle `wr cleanse` across dry-run, DB archival (`--apply`), and prototype disk pruning."""
    apply_flag = bool(args.apply) and not bool(args.dry_run)
    prune_flag = bool(args.prune_prototypes) and not bool(args.dry_run)
    report = run_with_room_session(
        args,
        lambda session, target, _s: cleanse_service.run_cleanse(
            session,
            slug=target.slug,
            room_dir=target.room_dir,
            apply=apply_flag,
            prune_prototypes=prune_flag,
            trash=bool(args.trash),
        ),
    )
    return emit_command_output(
        args,
        report,
        human_text=_format_cleanse_human(report),
        command_key="default",
        next_cmd=f"wr cleanse -r {report.slug} --dry-run --json --full",
    )


def handle_backup(args: argparse.Namespace) -> int:
    """Handle `wr backup` by checkpointing WAL and creating a verified copy."""
    _settings, target = resolve_target_room(args)
    dest = Path(args.to_path) if args.to_path else None
    result = room_service.backup_room(target, destination_path=dest)
    return emit_command_output(
        args,
        result,
        human_text=_format_backup_human(result),
        command_key="default",
        next_cmd=f"wr resume -r {result.slug}",
    )


def handle_export(args: argparse.Namespace) -> int:
    """Handle `wr export` for full JSON dumps or `--design` Markdown rendering."""
    out_path = Path(args.out_path) if args.out_path else None
    if args.design:
        result = run_with_room_session(
            args,
            lambda session, _target, _s: room_service.export_design_markdown(session, out_path=out_path),
        )
        if use_json_output(args):
            return emit_command_output(
                args,
                result,
                human_text=result.markdown,
                command_key="default",
                next_cmd=f"wr export -r {result.slug} --design --json --full",
            )
        if result.out_path:
            print(f"Exported {result.doc_count} design doc(s) to {result.out_path}")
        else:
            print(result.markdown, end="")
        return 0

    summary = run_with_room_session(
        args,
        lambda session, _target, _s: room_service.export_room_summary(session, out_path=out_path),
    )
    if use_json_output(args) or out_path is None:
        print(summary.model_dump_json(indent=2))
    else:
        print(f"Exported room '{summary.room.slug}' JSON snapshot to {out_path}")
    return 0


def _format_init_human(result: InitRoomResult) -> str:
    """Format `wr init` result as compact human text."""
    status = "existing" if result.already_existed else "initialized"
    lines = [
        f"Room '{result.room.slug}' ({status}) — phase={result.room.phase}",
        f"  db:         {result.db_path}",
        f"  prototypes: {result.prototypes_dir}",
        f"  artifacts:  {result.artifacts_dir}",
    ]
    if result.room.destination:
        lines.insert(1, f"  destination: {result.room.destination}")
    return "\n".join(lines)


def _format_list_human(result: RoomListResult) -> str:
    """Format `wr list` with strictly 1 line per room (slug, phase, open count, active goal)."""
    if not result.rooms:
        return "No war rooms found. Run `wr init <slug>` to create one."
    lines: list[str] = []
    for room in result.rooms:
        goal_display = room.goal or "-"
        lines.append(f"{room.slug} | phase={room.phase} | open={room.open_ticket_count} | goal={goal_display}")
    return "\n".join(lines)


def _format_resume_human(payload: ResumePayload, *, full: bool = False) -> str:
    """Format `wr resume` as a tight multi-section summary (expanded when `full=True`)."""
    lines = [f"Room: {payload.slug} | phase={payload.phase} | goal={payload.goal or '-'}"]
    if payload.destination:
        lines.append(f"Destination: {payload.destination}")
    if payload.frontier:
        frontier_items = payload.frontier if full else payload.frontier[:4]
        lines.append("Frontier: " + "; ".join(frontier_items))

    type_counts: dict[str, int] = {}
    for stub in payload.open_tickets:
        label = f"{stub.ticket_type.value}/{stub.execution_mode.value}"
        type_counts[label] = type_counts.get(label, 0) + 1
    breakdown = ", ".join(f"{count} {label}" for label, count in type_counts.items())
    open_summary = f"{len(payload.open_tickets)} open" + (f" ({breakdown})" if breakdown else "")
    ready_summary = f" | ready: {payload.ready_afk_count} afk, {payload.ready_hitl_count} hitl"
    lines.append(f"Tickets: {open_summary}, {len(payload.in_progress_tickets)} in_progress{ready_summary}")

    if full and (payload.in_progress_tickets or payload.open_tickets):
        for stub in [*payload.in_progress_tickets, *payload.open_tickets]:
            assignee = f" @{stub.assignee}" if stub.assignee else ""
            lines.append(
                f"  - {stub.public_id} [{stub.ticket_type.value}/{stub.execution_mode.value}/{stub.status.value}]"
                f"{assignee} {stub.title}"
            )
    if payload.suggested_next_ticket:
        nxt = payload.suggested_next_ticket
        lines.append(f"Next ready: {nxt.public_id} [{nxt.ticket_type.value}/{nxt.execution_mode.value}] {nxt.title}")
    if payload.active_decisions:
        shown_decisions = payload.active_decisions if full else payload.active_decisions[:5]
        dec_list = ", ".join(f"{dec.id}: {dec.summary}" for dec in shown_decisions)
        suffix = (
            f" ... (+{len(payload.active_decisions) - 5} more)"
            if not full and len(payload.active_decisions) > 5
            else ""
        )
        lines.append(f"Decisions ({len(payload.active_decisions)}): {dec_list}{suffix}")
    notes_clean = payload.notes.strip()
    if notes_clean:
        if full or len(notes_clean) <= 120:
            lines.append(f"Notes: {notes_clean}")
        else:
            lines.append(
                f"Notes: {notes_clean[:120]}... ({len(notes_clean)} chars — `wr room notes -r {payload.slug}`)"
            )
    if payload.open_fog:
        if full:
            lines.append(f"Fog open ({len(payload.open_fog)}):")
            for stub in payload.open_fog:
                lines.append(f"  - {stub.id}: {stub.text}")
        else:
            fog_line = "; ".join(f"{stub.id}: {stub.text[:60]}" for stub in payload.open_fog[:4])
            more = f" ... (`wr fog list -r {payload.slug}`)" if len(payload.open_fog) > 4 else ""
            lines.append(f"Fog open ({len(payload.open_fog)}): {fog_line}{more}")
    if payload.out_of_scope_count:
        lines.append(f"Out of scope: {payload.out_of_scope_count} (wr out list -r {payload.slug})")
    return "\n".join(lines)


def _format_phase_set_human(result: PhaseSetResult) -> str:
    """Format `wr phase set` output concisely."""
    return f"[{result.slug}] phase={result.phase} | goal={result.goal or '-'} | transition=#{result.transition_id}"


def _format_phase_history_human(result: PhaseHistoryResult) -> str:
    """Format `wr phase history` transitions one per line."""
    if not result.transitions:
        return f"No phase transitions recorded yet for '{result.slug}'."
    return "\n".join(
        f"#{tr.id} [{tr.set_at}] {tr.phase} | goal={tr.goal or '-'} | note={tr.note or '-'}"
        for tr in result.transitions
    )


def _format_cleanse_human(report: CleanseReport) -> str:
    """Format `wr cleanse` report showing DB candidates/archived rows and disk prototype sizes."""
    lines = [f"Cleanse [{report.slug}] mode={report.mode.value} protected={report.protected_count}"]
    if report.db_candidates:
        lines.append(f"DB candidates ({len(report.db_candidates)}):")
        for cand in report.db_candidates:
            lines.append(f"  - {cand.entity_kind.value}:{cand.entity_id} ({cand.current_status}) {cand.detail}")
    if report.archived_rows:
        lines.append(f"Archived DB rows ({len(report.archived_rows)}):")
        for cand in report.archived_rows:
            lines.append(f"  - {cand.entity_kind.value}:{cand.entity_id}")
    if report.reclaimable_prototypes:
        lines.append(f"Reclaimable prototypes on disk ({len(report.reclaimable_prototypes)}):")
        for item in report.reclaimable_prototypes:
            lines.append(f"  - {item.rel_path} ({item.size_human})")
    if report.disk_orphans:
        lines.append(f"Untracked prototype disk orphans ({len(report.disk_orphans)}):")
        for item in report.disk_orphans:
            lines.append(f"  - {item.rel_path} ({item.size_human})")
    if report.pruned_paths:
        lines.append(f"Pruned prototype paths ({len(report.pruned_paths)}):")
        for item in report.pruned_paths:
            lines.append(f"  - {item.rel_path} ({item.size_human})")
    if report.trash_dir:
        lines.append(f"Moved pruned prototypes to trash: {report.trash_dir}")
    if len(lines) == 1:
        lines.append("Nothing to archive or prune.")
    return "\n".join(lines)


def _format_backup_human(result: BackupResult) -> str:
    """Format `wr backup` confirmation line."""
    return f"Backed up '{result.slug}' to {result.backup_path} ({result.size_bytes} bytes)"
