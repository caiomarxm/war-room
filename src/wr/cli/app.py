"""CLI composition root (`wr` entrypoint) with concise 13-verb help and structured error handling."""

from __future__ import annotations

import argparse
import sys

from wr.cli.commands.decisions import register_decision_commands
from wr.cli.commands.docs import register_doc_commands
from wr.cli.commands.fog import register_fog_commands
from wr.cli.commands.out_cmds import register_out_commands
from wr.cli.commands.rooms import register_room_commands
from wr.cli.commands.rules import register_rule_commands
from wr.cli.commands.tickets import register_ticket_commands
from wr.cli.context import ActionableArgumentParser, build_shared_flags_parser, use_json_output
from wr.commons.errors import WarRoomError

_STAGE_GROUPED_OVERVIEW = """War Room CLI (v2) — SQLite FTS5 state store for AI agent workflows.

Orientation & work:
  resume      Cold-start brief (phase, tickets, decisions, rules, fog, deferred)
  ready       Unblocked open tickets for the current wave
  grill       HITL grilling context pack [ticket_id]
  ticket      add | claim | close | defer | list | reopen | unclaim

Knowledge & scope:
  decision    add | list | topics [add|merge] | supersede
  fog         add | list | show | defer | resolve
  out         add | list
  rule        add | list | drop

Docs & retrieval:
  doc         add | update | list | archive
  search      Unified live-hydrated FTS5 search across all entities
  read        Read docs, decisions (with conflicts/truth), tickets, or ranges

Phases & room admin:
  phase       list | plan | set | thaw | history
  room        init | list | show | destination | rename | cleanse | backup | export | artifact

Run `wr <command> --help` for flags. Global flags (`-r`, `--json`, `--text`, `--full`) work anywhere."""


def build_root_parser() -> ActionableArgumentParser:
    """Construct the root `argparse` parser wiring the 13 v2 top-level verbs."""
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
    register_ticket_commands(subparsers)
    register_decision_commands(subparsers)
    register_fog_commands(subparsers)
    register_out_commands(subparsers)
    register_rule_commands(subparsers)
    register_doc_commands(subparsers)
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
