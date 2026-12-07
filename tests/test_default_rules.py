"""Default rules seeded into new rooms (D41) and cuts that always carry a marker or a runnable footer (D8)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlmodel import Session

from tests.conftest import invoke_wr
from wr.commons.errors import NotFoundError, ValidationError
from wr.commons.formatting import CUT_MARKER, cut_text, render_json_payload
from wr.commons.types import RuleScope
from wr.modules.rules.public import DefaultRule, rule_service

RULES_FILE = """# Default war room rules

Prose lines are ignored; every bullet is a rule.

```
not a bullet: ignored too
```

- all: Never write access commands into docs.
- impl: Reuse existing code first.
"""


def _write_rules(path: Path, body: str = RULES_FILE) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def test_load_default_rules_reads_bullets_only(tmp_path: Path) -> None:
    """Only `- scope: text` bullets become rules."""
    rules = rule_service.load_default_rules(_write_rules(tmp_path / "rules.md"))

    assert rules == [
        DefaultRule(scope=RuleScope.ALL, text="Never write access commands into docs."),
        DefaultRule(scope=RuleScope.IMPL, text="Reuse existing code first."),
    ]


@pytest.mark.parametrize("bullet", ["- deploy: Unknown scope.", "- No scope at all."])
def test_load_default_rules_rejects_bad_bullets(tmp_path: Path, bullet: str) -> None:
    """A bullet without a known scope fails fast and names the line."""
    path = _write_rules(tmp_path / "rules.md", f"# Rules\n{bullet}\n")

    with pytest.raises(ValidationError, match=r"rules\.md:2"):
        rule_service.load_default_rules(path)


def test_load_default_rules_missing_file(tmp_path: Path) -> None:
    """A missing file is an error with a hint naming WR_DEFAULT_RULES."""
    with pytest.raises(NotFoundError) as excinfo:
        rule_service.load_default_rules(tmp_path / "nope.md")
    assert "WR_DEFAULT_RULES" in (excinfo.value.hint or "")


def test_seed_rules_adds_only_missing_and_keeps_dropped(db_session: Session, tmp_path: Path) -> None:
    """Seeding never duplicates, never removes, and never revives a dropped rule."""
    rules = rule_service.load_default_rules(_write_rules(tmp_path / "rules.md"))
    first = rule_service.add_rule(db_session, text="Reuse existing code first.", scope=RuleScope.IMPL)
    rule_service.drop_rule(db_session, first.id)
    rule_service.add_rule(db_session, text="Room-specific rule.")

    result = rule_service.seed_rules(db_session, rules, source=tmp_path / "rules.md")
    again = rule_service.seed_rules(db_session, rules, source=tmp_path / "rules.md")

    assert [rule.text for rule in result.added] == ["Never write access commands into docs."]
    assert result.present_count == 1
    assert (again.added, again.present_count) == ([], 2)
    active = [rule.text for rule in rule_service.list_rules(db_session).rules]
    assert active == ["Room-specific rule.", "Never write access commands into docs."]


def test_room_init_seeds_from_default_path(wr_home: Path) -> None:
    """`wr room init` seeds from `<WR_HOME>/.war-rooms/default-rules.md`; `--no-default-rules` skips."""
    _write_rules(wr_home / ".war-rooms" / "default-rules.md")

    seeded = invoke_wr(["room", "init", "alpha"], wr_home=wr_home)
    skipped = invoke_wr(["room", "init", "beta", "--no-default-rules"], wr_home=wr_home)

    assert seeded.exit_code == 0, seeded.stderr
    assert "rules:      2 default rules from" in seeded.stdout
    assert "none seeded (--no-default-rules)" in skipped.stdout
    alpha_rules = invoke_wr(["rule", "list", "-r", "alpha"], wr_home=wr_home).stdout
    assert "R1 [all]: Never write access commands into docs." in alpha_rules
    assert "R2 [impl]: Reuse existing code first." in alpha_rules
    assert invoke_wr(["rule", "list", "-r", "beta"], wr_home=wr_home).stdout.strip() == "No active rules."


def test_room_init_without_rules_file(wr_home: Path) -> None:
    """No file at the default path: the room is created and the output says why nothing was seeded."""
    result = invoke_wr(["room", "init", "alpha"], wr_home=wr_home)

    assert result.exit_code == 0, result.stderr
    assert "none seeded (no default rules file at" in result.stdout


def test_room_init_fails_fast_on_missing_env_file(wr_home: Path, tmp_path: Path) -> None:
    """An explicit WR_DEFAULT_RULES that does not exist stops init before the room is created."""
    result = invoke_wr(
        ["room", "init", "alpha"],
        wr_home=wr_home,
        extra_env={"WR_DEFAULT_RULES": str(tmp_path / "missing.md")},
    )

    assert result.exit_code != 0
    assert "Default rules file not found" in result.stderr
    assert not (wr_home / ".war-rooms" / "alpha").exists()


def test_rule_seed_uses_env_path_and_adds_missing(wr_home: Path, tmp_path: Path) -> None:
    """`wr rule seed` reads WR_DEFAULT_RULES and only adds what the room lacks."""
    rules_path = _write_rules(tmp_path / "custom.md")
    env = {"WR_DEFAULT_RULES": str(rules_path)}
    invoke_wr(["room", "init", "alpha", "--no-default-rules"], wr_home=wr_home)
    invoke_wr(["rule", "add", "-r", "alpha", "Reuse existing code first.", "--for", "impl"], wr_home=wr_home)

    result = invoke_wr(["rule", "seed", "-r", "alpha"], wr_home=wr_home, extra_env=env)
    payload = json.loads(invoke_wr(["rule", "seed", "-r", "alpha", "--json"], wr_home=wr_home, extra_env=env).stdout)

    assert result.exit_code == 0, result.stderr
    assert "Added rule R2 [all]: Never write access commands into docs." in result.stdout
    assert "1 added, 1 already present" in result.stdout
    assert (payload["added"], payload["present_count"]) == ([], 2)


def test_cut_text_ends_on_word_with_marker() -> None:
    """D8: a cut string ends on a word boundary with a visible marker and fits the limit."""
    text = "Default rules live in the home repo and are seeded into every new room"

    cut = cut_text(text, 40)

    assert cut.endswith(CUT_MARKER)
    assert len(cut) <= 40
    assert text.startswith(cut.removesuffix(CUT_MARKER))
    assert cut.removesuffix(CUT_MARKER).split()[-1] in text.split()
    assert cut_text("short", 40) == "short"


def test_json_trimming_marks_every_cut_string() -> None:
    """D8: strings shortened to fit the token cap carry the marker; the payload names the full command."""
    payload = {"summary": "word " * 400, "detail": {"body": "detail " * 900}}

    trimmed = json.loads(render_json_payload(payload, next_cmd="wr thing -r alpha --full"))

    assert trimmed["truncated"] is True
    assert trimmed["next_cmd"] == "wr thing -r alpha --full"
    assert trimmed["summary"].endswith(CUT_MARKER)
    assert trimmed["detail"]["body"].endswith(CUT_MARKER)


def test_decision_and_doc_list_footers_name_runnable_commands(wr_home: Path) -> None:
    """D8: list footers carry `-r <room>` and the filters, so the named command shows the hidden items."""
    invoke_wr(["room", "init", "alpha", "--no-default-rules"], wr_home=wr_home)
    for i in range(27):
        invoke_wr(
            ["decision", "add", "-r", "alpha", f"Choice number {i} about topic {i * 7}", "--topic", "t", "--new-topic"],
            wr_home=wr_home,
        )

    listed = invoke_wr(["decision", "list", "-r", "alpha", "--topic", "t"], wr_home=wr_home).stdout
    resume = invoke_wr(["resume", "-r", "alpha"], wr_home=wr_home).stdout

    assert "... 2 more hidden: `wr decision list -r alpha --topic t --full`" in listed
    assert "more hidden: `wr decision list -r alpha --full`" in resume
