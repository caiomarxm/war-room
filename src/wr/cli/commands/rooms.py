"""Thin CLI handlers for `resume`, `phase`, and `room` (init, list, show, rename, cleanse, backup, export, artifact)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from wr.cli.commands.artifacts import register_room_artifact_subcommand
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
    PhaseListResult,
    PhasePlanResult,
    PhaseSetResult,
    PhaseThawResult,
    ResumePayload,
    RoomListResult,
    RoomRenameResult,
    cleanse_service,
    room_service,
)
from wr.settings import WarRoomSettings

_MAX_RESUME_RULES_TEXT = 6
_MAX_RESUME_FOG_TEXT = 4


def register_room_commands(
    subparsers: argparse._SubParsersAction[ActionableArgumentParser],
) -> None:
    """Register `resume`, `phase`, and `room` top-level parsers."""
    shared = build_shared_flags_parser(suppress_defaults=True)

    p_resume = subparsers.add_parser(
        "resume",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Cold-start brief (phase, tickets, decisions, rules, fog, deferred rollup).",
    )
    p_resume.set_defaults(handler=handle_resume)

    p_phase = subparsers.add_parser(
        "phase",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Manage strict room phases and wake deferred items.",
    )
    phase_sub = p_phase.add_subparsers(dest="phase_cmd", metavar="<action>", required=True)

    p_phase_list = phase_sub.add_parser("list", help="List registered phases + deferred counts", parents=[shared])
    p_phase_list.set_defaults(handler=handle_phase_list)

    p_phase_plan = phase_sub.add_parser("plan", help="Register a future phase without switching", parents=[shared])
    p_phase_plan.add_argument("slug", help="Phase slug to register (e.g. build, phase-2).")
    p_phase_plan.add_argument("--desc", default="", help="Optional phase description.")
    p_phase_plan.set_defaults(handler=handle_phase_plan)

    p_phase_set = phase_sub.add_parser("set", help="Switch active phase and auto-wake gated items", parents=[shared])
    p_phase_set.add_argument("slug", help="Registered phase slug (or pass --new-phase).")
    p_phase_set.add_argument("--goal", default=None, help="Updated active goal.")
    p_phase_set.add_argument("--note", default="", help="Short transition note.")
    p_phase_set.add_argument("--frontier", default=None, help="Optional newline-separated frontier bullets.")
    p_phase_set.add_argument("--new-phase", action="store_true", help="Register unknown phase slug on the fly.")
    p_phase_set.set_defaults(handler=handle_phase_set)

    p_phase_thaw = phase_sub.add_parser("thaw", help="Manually wake deferred items for a target", parents=[shared])
    p_phase_thaw.add_argument("target", help="Phase slug or ticket ID to thaw.")
    p_phase_thaw.set_defaults(handler=handle_phase_thaw)

    p_phase_hist = phase_sub.add_parser("history", help="List recent phase transitions", parents=[shared])
    p_phase_hist.add_argument("--limit", type=int, default=10, help="Maximum transitions (default: 10).")
    p_phase_hist.set_defaults(handler=handle_phase_history)

    p_room = subparsers.add_parser(
        "room",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Room admin: init, list, show, destination, rename, cleanse, backup, export, artifact.",
    )
    room_sub = p_room.add_subparsers(dest="room_cmd", metavar="<action>", required=True)

    p_init = room_sub.add_parser("init", help="Create a new war room", parents=[shared])
    p_init.add_argument("slug", help="Unique directory slug.")
    p_init.add_argument("--destination", default="", help="High-level room objective.")
    p_init.add_argument("--phase", default="explore", help="Initial phase slug (default: explore).")
    p_init.set_defaults(handler=handle_init)

    p_list = room_sub.add_parser("list", help="List all rooms under WR_HOME", parents=[shared])
    p_list.set_defaults(handler=handle_list)

    p_show = room_sub.add_parser("show", help="Show room metadata, rules, and destination history", parents=[shared])
    p_show.set_defaults(handler=handle_room_show)

    p_dest = room_sub.add_parser("destination", help="Update room destination (keeps history)", parents=[shared])
    p_dest.add_argument("destination", help="New destination text.")
    p_dest.set_defaults(handler=handle_room_destination)

    p_rename = room_sub.add_parser("rename", help="Rename room directory and update room.slug", parents=[shared])
    p_rename.add_argument("new_slug", help="New room slug.")
    p_rename.set_defaults(handler=handle_room_rename)

    p_cleanse = room_sub.add_parser("cleanse", help="Archive unreachable DB rows / prune prototypes", parents=[shared])
    p_cleanse.add_argument("--dry-run", action="store_true", help="Report safe candidates without modifying anything.")
    p_cleanse.add_argument("--apply", action="store_true", help="Archive safe unprotected DB rows.")
    p_cleanse.add_argument("--prune-prototypes", action="store_true", help="Remove/trash unreferenced prototypes/.")
    p_cleanse.add_argument("--trash", action="store_true", help="Move pruned prototypes to /tmp/wr-trash-.../")
    p_cleanse.set_defaults(handler=handle_cleanse)

    p_backup = room_sub.add_parser("backup", help="Checkpoint WAL and copy warroom.db", parents=[shared])
    p_backup.add_argument("--out", dest="out_path", default=None, help="Destination file (default: warroom.db.bak).")
    p_backup.set_defaults(handler=handle_backup)

    p_export = room_sub.add_parser("export", help="Export room JSON or active design Markdown", parents=[shared])
    p_export.add_argument("--design", action="store_true", help="Render active design docs to Markdown.")
    p_export.add_argument("--out", dest="out_path", default=None, help="Write output to file path.")
    p_export.set_defaults(handler=handle_export)

    register_room_artifact_subcommand(room_sub)


def handle_init(args: argparse.Namespace) -> int:
    """Handle `wr room init <slug>`."""
    settings = WarRoomSettings.from_env()
    result = room_service.init_room(
        settings,
        slug=args.slug,
        destination=args.destination,
        phase=args.phase,
    )
    if result.warning and not use_json_output(args):
        print(f"Warning: {result.warning}", file=sys.stderr)
    return emit_command_output(
        args,
        result,
        human_text=_format_init_human(result),
        command_key="default",
        next_cmd=f"wr resume -r {result.room.slug}",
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


def handle_room_rename(args: argparse.Namespace) -> int:
    """Handle `wr room rename <new_slug>`."""
    settings, target = resolve_target_room(args)
    result = room_service.rename_room(settings, old_slug=target.slug, new_slug=args.new_slug)
    return emit_command_output(
        args,
        result,
        human_text=_format_rename_human(result),
        command_key="default",
        next_cmd=f"wr resume -r {result.new_slug}",
    )


def handle_room_show(args: argparse.Namespace) -> int:
    """Handle `wr room show`."""
    result = run_with_room_session(args, lambda session, _t, _s: room_service.get_room_show(session))
    hist = ", ".join(f"{item.destination} ({item.set_at})" for item in result.destination_history)
    lines = [
        f"Room {result.room.slug} | phase={result.room.phase} | goal={result.room.goal or '-'}",
        f"Destination: {result.room.destination or '-'}",
        f"History: {hist or '(none)'}",
    ]
    if result.rules:
        lines.append(f"Rules ({len(result.rules)}):")
        for rule in result.rules:
            lines.append(f"  - {rule.id} [{rule.scope.value}]: {rule.text}")
    return emit_command_output(
        args,
        result,
        human_text="\n".join(lines),
        command_key="default",
        next_cmd=f"wr room show -r {result.room.slug} --json --full",
    )


def handle_list(args: argparse.Namespace) -> int:
    """Handle `wr room list`."""
    settings = WarRoomSettings.from_env()
    result = room_service.list_rooms(settings)
    return emit_command_output(
        args,
        result,
        human_text=_format_list_human(result),
        command_key="default",
        next_cmd="wr room list --json --full",
    )


def handle_resume(args: argparse.Namespace) -> int:
    """Handle `wr resume`."""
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


def handle_phase_list(args: argparse.Namespace) -> int:
    """Handle `wr phase list`."""
    result = run_with_room_session(args, lambda session, _t, _s: room_service.list_phases(session))
    return emit_command_output(
        args,
        result,
        human_text=_format_phase_list_human(result),
        command_key="default",
        next_cmd=f"wr phase list -r {result.slug} --json",
    )


def handle_phase_plan(args: argparse.Namespace) -> int:
    """Handle `wr phase plan <slug>`."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: room_service.plan_phase(session, slug=args.slug, description=args.desc),
    )
    return emit_command_output(
        args,
        result,
        human_text=_format_phase_plan_human(result),
        command_key="default",
        next_cmd=f"wr phase list -r {result.slug}",
    )


def handle_phase_set(args: argparse.Namespace) -> int:
    """Handle `wr phase set <slug>`."""
    result = run_with_room_session(
        args,
        lambda session, _target, _s: room_service.set_phase(
            session,
            phase=args.slug,
            goal=args.goal,
            note=args.note,
            frontier=args.frontier,
            new_phase=bool(args.new_phase),
        ),
    )
    return emit_command_output(
        args,
        result,
        human_text=_format_phase_set_human(result),
        command_key="default",
        next_cmd=f"wr phase history -r {result.slug}",
    )


def handle_phase_thaw(args: argparse.Namespace) -> int:
    """Handle `wr phase thaw <target>`."""
    result = run_with_room_session(
        args,
        lambda session, _t, _s: room_service.thaw_target(session, target=args.target),
    )
    return emit_command_output(
        args,
        result,
        human_text=_format_phase_thaw_human(result),
        command_key="default",
        next_cmd=f"wr ready -r {result.slug}",
    )


def handle_phase_history(args: argparse.Namespace) -> int:
    """Handle `wr phase history`."""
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
    """Handle `wr room cleanse`."""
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
        next_cmd=f"wr room cleanse -r {report.slug} --dry-run --json --full",
    )


def handle_backup(args: argparse.Namespace) -> int:
    """Handle `wr room backup`."""
    _settings, target = resolve_target_room(args)
    dest = Path(args.out_path) if args.out_path else None
    result = room_service.backup_room(target, destination_path=dest)
    return emit_command_output(
        args,
        result,
        human_text=_format_backup_human(result),
        command_key="default",
        next_cmd=f"wr resume -r {result.slug}",
    )


def handle_export(args: argparse.Namespace) -> int:
    """Handle `wr room export`."""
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
                next_cmd=f"wr room export -r {result.slug} --design --json --full",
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
    """Format `wr room init` result as compact human text."""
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


def _format_rename_human(result: RoomRenameResult) -> str:
    """Format `wr room rename` confirmation."""
    return f"Renamed room '{result.old_slug}' -> '{result.new_slug}' ({result.room_dir})"


def _format_list_human(result: RoomListResult) -> str:
    """Format `wr room list` with strictly 1 line per room."""
    if not result.rooms:
        return "No war rooms found. Run `wr room init <slug> --destination ...` to create one."
    lines: list[str] = []
    for room in result.rooms:
        goal_display = room.goal or "-"
        lines.append(f"{room.slug} | phase={room.phase} | open={room.open_ticket_count} | goal={goal_display}")
    return "\n".join(lines)


def _format_resume_human(payload: ResumePayload, *, full: bool = False) -> str:
    """Format `wr resume` as a tight cold-start brief."""
    lines = [f"Room: {payload.slug} | phase={payload.phase} | goal={payload.goal or '-'}"]
    if payload.destination:
        lines.append(f"Destination: {payload.destination}")
    if payload.frontier:
        frontier_items = payload.frontier if full else payload.frontier[:4]
        lines.append("Frontier: " + "; ".join(frontier_items))

    type_counts: dict[str, int] = {}
    for stub in payload.open_tickets:
        mode = stub.execution_mode.value if stub.execution_mode else "-"
        label = f"{stub.ticket_type.value}/{mode}"
        type_counts[label] = type_counts.get(label, 0) + 1
    breakdown = ", ".join(f"{count} {label}" for label, count in type_counts.items())
    open_summary = f"{len(payload.open_tickets)} open" + (f" ({breakdown})" if breakdown else "")
    ready_summary = f" | ready: {payload.ready_afk_count} afk, {payload.ready_hitl_count} hitl"
    lines.append(f"Tickets: {open_summary}, {len(payload.in_progress_tickets)} in_progress{ready_summary}")

    if full and (payload.in_progress_tickets or payload.open_tickets):
        for stub in [*payload.in_progress_tickets, *payload.open_tickets]:
            mode = stub.execution_mode.value if stub.execution_mode else "-"
            assignee = f" @{stub.assignee}" if stub.assignee else ""
            lines.append(
                f"  - {stub.public_id} [{stub.ticket_type.value}/{mode}/{stub.status.value}]{assignee} {stub.title}"
            )

    if payload.suggested_next_ticket:
        nxt = payload.suggested_next_ticket
        mode = nxt.execution_mode.value if nxt.execution_mode else "-"
        lines.append(f"Next ready: {nxt.public_id} [{nxt.ticket_type.value}/{mode}] {nxt.title}")

    if payload.active_decisions:
        shown_decisions = payload.active_decisions if full else payload.active_decisions[:5]
        total_decs = payload.active_decision_total or len(payload.active_decisions)
        dec_parts = []
        for dec in shown_decisions:
            topic_tag = f" [{dec.topic}]" if dec.topic else ""
            dec_parts.append(f"{dec.id}{topic_tag}: {dec.summary}")
        suffix = (
            f" ... (+{total_decs - len(shown_decisions)} more)"
            if not full and total_decs > len(shown_decisions)
            else ""
        )
        lines.append(f"Decisions ({total_decs}): {', '.join(dec_parts)}{suffix}")

    if payload.rules:
        shown_rules = payload.rules if full else payload.rules[:_MAX_RESUME_RULES_TEXT]
        lines.append(f"Rules (all, {len(payload.rules)}):")
        for rule in shown_rules:
            lines.append(f"  - {rule.id}: {rule.text}")
        if not full and len(payload.rules) > _MAX_RESUME_RULES_TEXT:
            lines.append(
                f"  ... (+{len(payload.rules) - _MAX_RESUME_RULES_TEXT} more — `wr rule list -r {payload.slug}`)"
            )

    if payload.total_open_fog_count > 0:
        if full:
            lines.append(f"Fog open ({len(payload.open_fog)} of {payload.total_open_fog_count}):")
            for stub in payload.open_fog:
                lines.append(f"  - {stub.id}: {stub.text}")
        else:
            shown_fog = payload.open_fog[:_MAX_RESUME_FOG_TEXT]
            fog_line = "; ".join(f"{stub.id}: {stub.text[:60]}" for stub in shown_fog)
            more = f" ... (`wr fog list -r {payload.slug}`)" if payload.total_open_fog_count > len(shown_fog) else ""
            lines.append(f"Fog open ({len(shown_fog)} of {payload.total_open_fog_count}): {fog_line}{more}")

    if payload.deferred_total_count > 0:
        parts = ", ".join(f"{target}: {count}" for target, count in sorted(payload.deferred_by_target.items()))
        lines.append(f"Deferred: {payload.deferred_total_count} ({parts})")

    if payload.out_of_scope_count:
        lines.append(f"Out of scope: {payload.out_of_scope_count} (`wr out list -r {payload.slug}`)")
    return "\n".join(lines)


def _format_phase_list_human(result: PhaseListResult) -> str:
    """Format `wr phase list` showing current phase and deferred counts."""
    if not result.phases:
        return f"No phases registered for '{result.slug}'."
    lines: list[str] = []
    for phase in result.phases:
        marker = "* " if phase.is_current else "  "
        cur = " [current]" if phase.is_current else ""
        deferred = ""
        if phase.deferred_tickets or phase.deferred_fog:
            deferred = f" | deferred: {phase.deferred_tickets} ticket(s), {phase.deferred_fog} fog"
        desc = f" — {phase.description}" if phase.description else ""
        lines.append(f"{marker}{phase.slug}{cur}{deferred}{desc}")
    return "\n".join(lines)


def _format_phase_plan_human(result: PhasePlanResult) -> str:
    """Format `wr phase plan` confirmation."""
    verb = "Updated" if result.already_existed else "Planned"
    desc = f" — {result.phase.description}" if result.phase.description else ""
    return f"{verb} phase '{result.phase.slug}' for '{result.slug}'{desc}"


def _format_phase_set_human(result: PhaseSetResult) -> str:
    """Format `wr phase set` output including any auto-woken tickets and fog."""
    base = f"[{result.slug}] phase={result.phase} | goal={result.goal or '-'} | transition=#{result.transition_id}"
    woken = [*result.woken_tickets, *result.woken_fog]
    if woken:
        return f"{base}\nWoken: {', '.join(woken)}"
    return base


def _format_phase_thaw_human(result: PhaseThawResult) -> str:
    """Format `wr phase thaw` output."""
    woken = [*result.woken_tickets, *result.woken_fog]
    if not woken:
        return f"No deferred items gated on '{result.target}'."
    return f"Thawed '{result.target}' — woken: {', '.join(woken)}"


def _format_phase_history_human(result: PhaseHistoryResult) -> str:
    """Format `wr phase history` transitions one per line."""
    if not result.transitions:
        return f"No phase transitions recorded yet for '{result.slug}'."
    return "\n".join(
        f"#{tr.id} [{tr.set_at}] {tr.phase} | goal={tr.goal or '-'} | note={tr.note or '-'}"
        for tr in result.transitions
    )


def _format_cleanse_human(report: CleanseReport) -> str:
    """Format `wr room cleanse` report."""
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
    """Format `wr room backup` confirmation line."""
    return f"Backed up '{result.slug}' to {result.backup_path} ({result.size_bytes} bytes)"
