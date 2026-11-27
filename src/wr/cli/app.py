"""CLI composition root (`wr` entrypoint) with stage-grouped help and structured error handling."""

from __future__ import annotations

import argparse
import sys

from wr.cli.commands.artifacts import register_artifact_commands
from wr.cli.commands.decisions import register_decision_commands
from wr.cli.commands.docs import register_doc_commands
from wr.cli.commands.fog import register_fog_commands
from wr.cli.commands.out_cmds import register_out_commands
from wr.cli.commands.rooms import register_room_commands
from wr.cli.commands.tickets import register_ticket_commands
from wr.cli.context import ActionableArgumentParser, build_shared_flags_parser, use_json_output
from wr.commons.errors import WarRoomError

_STAGE_GROUPED_OVERVIEW = """War Room CLI — SQLite FTS5 state store for AI agent workflows.

Room & lifecycle:
  init        Create .war-rooms/<slug>/, prototypes/, artifacts/, and warroom.db
  list        List all war rooms under WR_HOME (one line per room)
  room        Room notes, destination history (`room show|notes|destination`)
  resume      Cold-start orientation snapshot (frontier, tickets, decisions, fog, next ready)
  phase       Update active phase/goal (`phase set`) or view transitions (`phase history`)
  cleanse     Reachability check, safe DB archival (`--apply`), prototype disk prune
  backup      Checkpoint WAL and write a verified backup copy of warroom.db

Tickets & handoff:
  ticket      Create (`add`), claim (`claim`), list (`list`), reopen/unclaim, or close (`close`)
  ready       Priority-ordered unblocked open tickets (shows AFK/HITL mode per row)

Fog & scope:
  fog         Add/list/show/resolve in-scope questions not yet tickets
  out         Record and list out-of-scope work

Decisions & grilling:
  decide      Record an active decision with monotonic ID (D1, D2, ...)
  supersede   Mark an old decision superseded by another D# or inline replacement
  grill       Build a compact HITL grilling context pack around a ticket

Docs & retrieval:
  doc         Add (`add`), replace (`update`), list (`list`), or archive (`archive`) docs
  search      Porter FTS5 BM25 + ID/path boost search across sections and decisions
  read        Read a doc (auto-outlines long docs; --outline, --section, --full), ticket, or D#
  links       Show outbound and inbound cross-entity graph links (capped at 30)

Artifacts & export:
  artifact    Register (`add`), protect (`freeze`), or safely archive (`archive`) disk paths
  export      Dump room JSON summary or render active design docs (`--design --out`)

Run `wr <command> --help` for flags and copy-paste examples."""


def build_root_parser() -> ActionableArgumentParser:
    """Construct the root `argparse` parser wiring all workflow-stage command routers."""
    shared = build_shared_flags_parser(suppress_defaults=False)
    parser = ActionableArgumentParser(
        prog="wr",
        usage="wr [-h] [-r SLUG] [--json] [--text] [--full] <command> ...",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=_STAGE_GROUPED_OVERVIEW,
        add_help=True,
    )
    subparsers = parser.add_subparsers(
        dest="command",
        metavar="<command>",
        title="commands",
        help=argparse.SUPPRESS,
    )
    register_room_commands(subparsers)
    register_fog_commands(subparsers)
    register_out_commands(subparsers)
    register_ticket_commands(subparsers)
    register_decision_commands(subparsers)
    register_doc_commands(subparsers)
    register_artifact_commands(subparsers)
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint (`wr = wr.cli.app:main`) dispatching commands and mapping errors cleanly."""
    parser = build_root_parser()
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if not raw_args:
        parser.print_help()
        return 0

    args = parser.parse_args(raw_args)
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return 0

    try:
        return int(handler(args))
    except WarRoomError as err:
        if use_json_output(args):
            print(err.to_payload().model_dump_json(exclude_none=True), file=sys.stderr)
        else:
            print(f"Error: {err.message}", file=sys.stderr)
            if err.hint:
                print(f"Hint: {err.hint}", file=sys.stderr)
        return err.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
