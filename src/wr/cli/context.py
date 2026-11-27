"""Shared CLI parser utilities, session runner, and output rendering helpers."""

from __future__ import annotations

import argparse
import difflib
import re
import sys
from collections.abc import Callable
from typing import NoReturn, TypeVar

from pydantic import BaseModel
from sqlmodel import Session

from wr.commons.formatting import render_json_payload
from wr.database.engine import create_war_room_engine, ensure_database_ready
from wr.database.session import open_session
from wr.modules.rooms.public import RoomTarget, room_service
from wr.settings import WarRoomSettings

TResult = TypeVar("TResult")
_CHOICE_RE = re.compile(r"invalid choice: '([^']+)' \(choose from ([^)]+)\)")


class ActionableArgumentParser(argparse.ArgumentParser):
    """Custom `argparse.ArgumentParser` that emits actionable hints instead of bare usage dumps."""

    def error(self: ActionableArgumentParser, message: str) -> NoReturn:
        """Print a concise error with a concrete flag/command hint and exit with status 2."""
        hint = self._build_hint(message)
        print(f"Error: {message}", file=sys.stderr)
        print(f"Hint: {hint}", file=sys.stderr)
        raise SystemExit(2)

    def _build_hint(self: ActionableArgumentParser, message: str) -> str:
        """Craft a targeted hint naming the right command, flag, or valid choices."""
        choice_match = _CHOICE_RE.search(message)
        if choice_match:
            bad_value = choice_match.group(1)
            raw_choices = [item.strip().strip("'\"") for item in choice_match.group(2).split(",")]
            closest = difflib.get_close_matches(bad_value, raw_choices, n=1, cutoff=0.4)
            valid_str = ", ".join(raw_choices)
            if closest:
                return f"Did you mean '{closest[0]}'? Valid options: {valid_str}. Run `{self.prog} --help`."
            return f"Valid options: {valid_str}. Run `{self.prog} --help` for examples."

        if "the following arguments are required" in message:
            return f"Provide the missing flag(s) above. Run `{self.prog} --help` for copy-paste examples."

        if "unrecognized arguments" in message:
            return f"Check flag spelling and position. Run `{self.prog} --help` for supported flags."

        return f"Run `{self.prog} --help` to see valid flags and copy-paste examples."


def build_shared_flags_parser(*, suppress_defaults: bool = True) -> argparse.ArgumentParser:
    """Build a parent parser providing `-r/--room`, `--json`, `--text`, and `--full` flags."""
    parent = argparse.ArgumentParser(add_help=False)
    default_room: object = argparse.SUPPRESS if suppress_defaults else None
    default_flag: object = argparse.SUPPRESS if suppress_defaults else False

    parent.add_argument(
        "-r",
        "--room",
        dest="room",
        default=default_room,
        metavar="SLUG",
        help="Target war room slug (required on room-scoped commands).",
    )
    parent.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        default=default_flag,
        help="Emit token-bounded machine JSON output.",
    )
    parent.add_argument(
        "--text",
        dest="as_text",
        action="store_true",
        default=default_flag,
        help="Emit compact human-readable text output (default).",
    )
    parent.add_argument(
        "--full",
        dest="full",
        action="store_true",
        default=default_flag,
        help="Lift output truncation and token caps in both text and JSON modes.",
    )
    return parent


def use_json_output(args: argparse.Namespace) -> bool:
    """Return True when the caller requested JSON output via `--json`."""
    if getattr(args, "as_text", False):
        return False
    return bool(getattr(args, "as_json", False))


def resolve_target_room(args: argparse.Namespace) -> tuple[WarRoomSettings, RoomTarget]:
    """Load `WarRoomSettings` and resolve the target room from required `-r <slug>`."""
    settings = WarRoomSettings.from_env()
    target = room_service.resolve_room_target(settings, explicit_room=getattr(args, "room", None))
    return settings, target


def run_with_room_session(
    args: argparse.Namespace,
    operation: Callable[[Session, RoomTarget, WarRoomSettings], TResult],
) -> TResult:
    """Resolve the active room, open a transactional SQLModel session, and execute `operation`."""
    settings, target = resolve_target_room(args)
    engine = create_war_room_engine(target.db_path)
    ensure_database_ready(engine)
    try:
        with open_session(engine) as session:
            return operation(session, target, settings)
    finally:
        engine.dispose()


def emit_command_output(
    args: argparse.Namespace,
    payload: BaseModel,
    *,
    human_text: str,
    command_key: str = "default",
    next_cmd: str | None = None,
) -> int:
    """Write either token-bounded JSON or compact human text to stdout and return exit code 0."""
    if use_json_output(args):
        print(
            render_json_payload(
                payload,
                command_key=command_key,
                full=bool(getattr(args, "full", False)),
                next_cmd=next_cmd,
            )
        )
    else:
        print(human_text)
    return 0
