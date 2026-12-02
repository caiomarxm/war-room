"""Thin CLI handlers for room-scoped artifacts: `room artifact add|freeze|archive`."""

from __future__ import annotations

import argparse
from pathlib import Path

from wr.cli.context import (
    ActionableArgumentParser,
    build_shared_flags_parser,
    emit_command_output,
    run_with_room_session,
)
from wr.commons.types import ArtifactKind
from wr.modules.artifacts.public import Artifact, ArtifactCreateInput, artifact_service
from wr.modules.rooms.public import cleanse_service


def register_room_artifact_subcommand(
    room_subparsers: argparse._SubParsersAction[ActionableArgumentParser],
) -> None:
    """Register `room artifact` (add, freeze, archive) subparsers."""
    shared = build_shared_flags_parser(suppress_defaults=True)

    p_artifact = room_subparsers.add_parser(
        "artifact",
        help="Register, freeze, or archive disk paths",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Register, freeze, or safely archive disk artifacts and prototypes.",
    )
    art_sub = p_artifact.add_subparsers(dest="artifact_cmd", metavar="<action>", required=True)

    p_add = art_sub.add_parser("add", help="Register a path (deduped by rel_path)", parents=[shared])
    p_add.add_argument("rel_path", help="Relative path under prototypes/ or artifacts/.")
    p_add.add_argument(
        "--kind",
        required=True,
        choices=[item.value for item in ArtifactKind],
        help="Category ('prototype' or 'artifact').",
    )
    p_add.add_argument("--ticket", dest="ticket_id", default=None, help="Link to a ticket public_id.")
    p_add.add_argument("--note", default="", help="Short description.")
    p_add.add_argument("--file", dest="source_file", default=None, help="Local file to copy into the room.")
    p_add.set_defaults(handler=handle_artifact_add)

    p_freeze = art_sub.add_parser("freeze", help="Protect an artifact from cleanse", parents=[shared])
    p_freeze.add_argument("identifier", help="Artifact ID or relative path.")
    p_freeze.set_defaults(handler=handle_artifact_freeze)

    p_archive = art_sub.add_parser("archive", help="Archive an unprotected artifact", parents=[shared])
    p_archive.add_argument("identifier", help="Artifact ID or relative path.")
    p_archive.set_defaults(handler=handle_artifact_archive)


def handle_artifact_add(args: argparse.Namespace) -> int:
    """Handle `wr room artifact add` by calling `artifact_service.add_artifact`."""
    payload = ArtifactCreateInput(
        rel_path=args.rel_path,
        kind=ArtifactKind(args.kind),
        ticket_public_id=args.ticket_id,
        note=args.note,
        source_file=Path(args.source_file) if args.source_file else None,
    )
    artifact = run_with_room_session(
        args,
        lambda session, target, _s: artifact_service.add_artifact(session, payload, room_dir=target.room_dir),
    )
    return emit_command_output(
        args,
        artifact,
        human_text=_format_artifact_human("Registered", artifact),
        command_key="default",
        next_cmd=f"wr read {artifact.artifact_id} --links",
    )


def handle_artifact_freeze(args: argparse.Namespace) -> int:
    """Handle `wr room artifact freeze <id>`."""
    artifact = run_with_room_session(
        args,
        lambda session, _t, _s: artifact_service.freeze_artifact(session, args.identifier),
    )
    return emit_command_output(
        args,
        artifact,
        human_text=_format_artifact_human("Frozen", artifact),
        command_key="default",
        next_cmd=f"wr read {artifact.artifact_id} --links",
    )


def handle_artifact_archive(args: argparse.Namespace) -> int:
    """Handle `wr room artifact archive <id>` with reachability check."""
    artifact = run_with_room_session(
        args,
        lambda session, _t, _s: cleanse_service.archive_artifact_if_unprotected(session, args.identifier),
    )
    return emit_command_output(
        args,
        artifact,
        human_text=_format_artifact_human("Archived", artifact),
        command_key="default",
        next_cmd="wr room cleanse --dry-run",
    )


def _format_artifact_human(verb: str, artifact: Artifact) -> str:
    """Format artifact mutation output concisely."""
    return f"{verb} {artifact.kind.value} {artifact.artifact_id} ({artifact.status.value}) -> {artifact.rel_path}"
