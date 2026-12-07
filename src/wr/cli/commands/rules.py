"""Thin CLI handlers for scoped room rules: `rule add|list|drop|seed`."""

from __future__ import annotations

import argparse

from wr.cli.context import (
    ActionableArgumentParser,
    build_shared_flags_parser,
    emit_command_output,
    run_with_room_session,
)
from wr.commons.types import RuleScope
from wr.modules.rules.public import Rule, RuleDropResult, RuleListResult, RuleSeedResult, rule_service


def register_rule_commands(
    subparsers: argparse._SubParsersAction[ActionableArgumentParser],
) -> None:
    """Register `rule` (add, list, drop, seed) subparsers."""
    shared = build_shared_flags_parser(suppress_defaults=True)
    p_rule = subparsers.add_parser(
        "rule",
        parents=[shared],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Manage scoped room rules auto-injected into resume, ticket claim/read, and grill.",
    )
    rule_sub = p_rule.add_subparsers(dest="rule_cmd", metavar="<action>", required=True)

    p_add = rule_sub.add_parser("add", help="Add an active rule", parents=[shared])
    p_add.add_argument("text", help="Rule statement.")
    p_add.add_argument(
        "--for",
        dest="scope",
        default=RuleScope.ALL.value,
        choices=[s.value for s in RuleScope],
        help="Injection scope (default: all).",
    )
    p_add.set_defaults(handler=handle_rule_add)

    p_list = rule_sub.add_parser("list", help="List active rules", parents=[shared])
    p_list.add_argument(
        "--for",
        dest="scope",
        default=None,
        choices=[s.value for s in RuleScope],
        help="Optional scope filter.",
    )
    p_list.set_defaults(handler=handle_rule_list)

    p_drop = rule_sub.add_parser("drop", help="Drop a rule by ID (e.g. R1)", parents=[shared])
    p_drop.add_argument("rule_id", help="Rule ID to drop.")
    p_drop.set_defaults(handler=handle_rule_drop)

    p_seed = rule_sub.add_parser(
        "seed",
        help="Add default rules the room lacks (never removes; dropped rules stay dropped)",
        parents=[shared],
    )
    p_seed.set_defaults(handler=handle_rule_seed)


def handle_rule_add(args: argparse.Namespace) -> int:
    """Handle `wr rule add`."""
    rule = run_with_room_session(
        args,
        lambda session, _t, _s: rule_service.add_rule(session, text=args.text, scope=RuleScope(args.scope)),
    )
    return emit_command_output(
        args,
        rule,
        human_text=_format_rule_add(rule),
        command_key="default",
        next_cmd=f"wr rule list -r {args.room}",
    )


def handle_rule_list(args: argparse.Namespace) -> int:
    """Handle `wr rule list`."""
    scope = RuleScope(args.scope) if args.scope else None
    result = run_with_room_session(args, lambda session, _t, _s: rule_service.list_rules(session, scope=scope))
    return emit_command_output(
        args,
        result,
        human_text=_format_rule_list(result),
        command_key="default",
        next_cmd=f"wr rule list -r {args.room} --json --full",
    )


def handle_rule_drop(args: argparse.Namespace) -> int:
    """Handle `wr rule drop`."""
    result = run_with_room_session(args, lambda session, _t, _s: rule_service.drop_rule(session, args.rule_id))
    return emit_command_output(
        args,
        result,
        human_text=_format_rule_drop(result),
        command_key="default",
        next_cmd=f"wr rule list -r {args.room}",
    )


def handle_rule_seed(args: argparse.Namespace) -> int:
    """Handle `wr rule seed`: add missing rules from the default rules file."""
    result = run_with_room_session(
        args,
        lambda session, _t, settings: rule_service.seed_rules(
            session,
            rule_service.load_default_rules(settings.default_rules_path),
            source=settings.default_rules_path,
        ),
    )
    return emit_command_output(
        args,
        result,
        human_text=_format_rule_seed(result),
        command_key="default",
        next_cmd=f"wr rule list -r {args.room}",
    )


def _format_rule_add(rule: Rule) -> str:
    """Format `wr rule add` confirmation."""
    return f"Added rule {rule.id} [{rule.scope.value}]: {rule.text}"


def _format_rule_list(result: RuleListResult) -> str:
    """Format `wr rule list` one line per rule."""
    if not result.rules:
        return "No active rules."
    return "\n".join(f"{rule.id} [{rule.scope.value}]: {rule.text}" for rule in result.rules)


def _format_rule_drop(result: RuleDropResult) -> str:
    """Format `wr rule drop` confirmation."""
    suffix = " (already dropped)" if result.idempotent else ""
    return f"Dropped rule {result.id} [{result.scope.value}]{suffix}: {result.text}"


def _format_rule_seed(result: RuleSeedResult) -> str:
    """Format `wr rule seed`: one line per added rule, then the count already present."""
    lines = [f"Added rule {rule.id} [{rule.scope.value}]: {rule.text}" for rule in result.added]
    lines.append(f"{len(result.added)} added, {result.present_count} already present (from {result.source})")
    return "\n".join(lines)
