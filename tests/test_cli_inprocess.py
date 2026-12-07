"""In-process CLI integration tests via `invoke_wr` for the v2 13-verb CLI."""

from __future__ import annotations

import json
from pathlib import Path

from tests.conftest import invoke_wr


def _run_json(wr_home: Path, args: list[str], *, input_text: str | None = None) -> dict:
    result = invoke_wr(args + ["--json"], wr_home=wr_home, input_text=input_text)
    assert result.exit_code == 0, f"cmd={args} failed: stdout={result.stdout!r} stderr={result.stderr!r}"
    return json.loads(result.stdout)


def _run_text(wr_home: Path, args: list[str], *, input_text: str | None = None) -> str:
    result = invoke_wr(args, wr_home=wr_home, input_text=input_text)
    assert result.exit_code == 0, f"cmd={args} failed: stdout={result.stdout!r} stderr={result.stderr!r}"
    return result.stdout


def test_full_cli_lifecycle_inprocess(tmp_path: Path) -> None:
    """Exercise all 13 v2 CLI verbs in-process and assert clean JSON + text contracts."""
    root = tmp_path / "home"
    root.mkdir()
    room = "cli-room"

    # 1. Room init, list, show, destination, rules
    init_data = _run_json(root, ["room", "init", room, "--destination", "Ship CLI v2"])
    assert init_data["room"]["slug"] == room
    assert init_data["room"]["phase"] == "explore"

    assert room in _run_text(root, ["room", "list"])
    assert "Ship CLI v2" in _run_text(root, ["room", "show", "-r", room])

    _run_text(root, ["room", "destination", "Ship clean v2", "-r", room])
    _run_text(root, ["rule", "add", "Keep stdout concise.", "-r", room])
    assert "Keep stdout concise." in _run_text(root, ["rule", "list", "-r", room])

    # 2. Phase plan, set, list, history
    _run_text(root, ["phase", "plan", "design", "--desc", "Architecture", "-r", room])
    _run_text(root, ["phase", "set", "design", "--goal", "Lock API", "--note", "ready", "-r", room])
    assert "design" in _run_text(root, ["phase", "history", "-r", room])
    assert "* design" in _run_text(root, ["phase", "list", "-r", room])

    # 3. Docs add, update, list, read outline/section/full, search, archive
    md_v1 = "## Overview\nUse SQLite WAL.\n\n## Tradeoffs\nSingle file wins.\n"
    _run_text(
        root,
        ["doc", "add", "research/storage", "--kind", "research", "--title", "Storage", "--stdin", "-r", room],
        input_text=md_v1,
    )
    _run_text(
        root,
        ["doc", "add", "design/architecture", "--kind", "design", "--title", "Design", "--stdin", "-r", room],
        input_text="## Core\nUse SQLite WAL.\n",
    )
    md_v2 = md_v1 + "\n## Benchmarks\nWAL handles 10k reads/sec.\n"
    _run_text(
        root,
        ["doc", "update", "research/storage", "--title", "Storage v2", "--stdin", "-r", room],
        input_text=md_v2,
    )
    assert "research/storage" in _run_text(root, ["doc", "list", "-r", room])
    assert "Benchmarks" in _run_text(root, ["read", "research/storage", "--outline", "-r", room])
    assert "10k reads/sec" in _run_text(root, ["read", "research/storage", "--section", "Benchmarks", "-r", room])
    assert "Storage v2" in _run_text(root, ["read", "research/storage", "--full", "-r", room])

    # 4. Tickets add, list, ready, claim, unclaim, close, reopen
    _run_text(
        root,
        [
            "ticket",
            "add",
            "01",
            "--phase",
            "design",
            "--type",
            "research",
            "--title",
            "Benchmark SQLite",
            "--question",
            "Is WAL fast enough?",
            "-r",
            room,
        ],
    )
    _run_text(
        root,
        [
            "ticket",
            "add",
            "02",
            "--phase",
            "design",
            "--type",
            "grilling",
            "--title",
            "Pick DB engine",
            "--question",
            "SQLite or Postgres?",
            "--blocked-by",
            "01",
            "-r",
            room,
        ],
    )
    assert "01" in _run_text(root, ["ticket", "list", "-r", room])
    ready_out = _run_text(root, ["ready", "-r", room])
    assert "01" in ready_out and "02" not in ready_out

    _run_text(root, ["ticket", "claim", "01", "--assignee", "agent-a", "-r", room])
    _run_text(root, ["ticket", "unclaim", "01", "-r", room])
    _run_text(
        root,
        [
            "ticket",
            "close",
            "01",
            "--answer",
            "WAL is 10x faster than required.",
            "--decide",
            "Use SQLite WAL",
            "--topic",
            "storage",
            "--new-topic",
            "-r",
            room,
        ],
    )
    assert "01" in _run_text(root, ["ticket", "list", "--all", "-r", room])
    assert "01" in _run_text(root, ["read", "01", "-r", room])

    # 5. Grill unlocked ticket 02
    grill_text = _run_text(root, ["grill", "02", "-r", room])
    assert "Pick DB engine" in grill_text
    assert "SQLite or Postgres?" in grill_text

    # 6. Decisions add, supersede, read, search, read --links
    d2 = _run_json(
        root,
        [
            "decision",
            "add",
            "Use FTS5 unicode61",
            "--detail",
            "Fast token search.",
            "--topic",
            "search",
            "--new-topic",
            "--ticket",
            "02",
            "-r",
            room,
        ],
    )
    assert d2["id"] == "D2"
    d3 = _run_json(
        root,
        [
            "decision",
            "supersede",
            "D2",
            "--summary",
            "Use FTS5 porter unicode61",
            "--detail",
            "Stemming improves recall.",
            "--topic",
            "search",
            "-r",
            room,
        ],
    )
    assert d3["replaced_by_id"] == "D3"
    assert "Use FTS5 porter unicode61" in _run_text(root, ["read", "D3", "-r", room])
    assert "D3" in _run_text(root, ["read", "D3", "--links", "-r", room])

    search_out = _run_text(root, ["search", "SQLite", "-r", room])
    assert "research/storage" in search_out

    # 7. Fog & Out-of-scope
    _run_text(root, ["fog", "add", "Should we support CSV export?", "-r", room])
    assert "F1" in _run_text(root, ["fog", "list", "-r", room])
    assert "CSV export" in _run_text(root, ["fog", "show", "F1", "-r", room])
    _run_text(root, ["fog", "resolve", "F1", "--out", "CSV export", "-r", room])
    assert "F1" in _run_text(root, ["fog", "list", "--all", "-r", room])

    _run_text(root, ["out", "add", "GraphQL API", "--why", "CLI only", "-r", room])
    assert "GraphQL API" in _run_text(root, ["out", "list", "-r", room])

    # 8. Artifacts under `room artifact` (add, freeze, archive)
    proto_src = tmp_path / "bench.py"
    proto_src.write_text("print('ok')\n", encoding="utf-8")
    _run_text(
        root,
        [
            "room",
            "artifact",
            "add",
            "prototypes/bench.py",
            "--kind",
            "prototype",
            "--ticket",
            "01",
            "--file",
            str(proto_src),
            "-r",
            room,
        ],
    )
    _run_text(root, ["room", "artifact", "freeze", "prototypes/bench.py", "-r", room])
    _run_text(
        root,
        [
            "room",
            "artifact",
            "add",
            "prototypes/scratch.py",
            "--kind",
            "prototype",
            "--file",
            str(proto_src),
            "-r",
            room,
        ],
    )
    _run_text(root, ["room", "artifact", "archive", "prototypes/scratch.py", "-r", room])

    # 9. Resume, Export, Backup, Cleanse, Reopen, Archive doc
    resume_text = _run_text(root, ["resume", "-r", room])
    assert "phase=design" in resume_text
    assert "Use SQLite WAL" in resume_text

    export_design = tmp_path / "DESIGN.md"
    _run_text(root, ["room", "export", "--design", "--out", str(export_design), "-r", room])
    assert "Use SQLite WAL" in export_design.read_text(encoding="utf-8")

    export_snapshot = _run_json(root, ["room", "export", "-r", room])
    assert export_snapshot["room"]["slug"] == room
    assert len(export_snapshot["active_decisions"]) >= 1

    backup_out = tmp_path / "backup.db"
    _run_text(root, ["room", "backup", "--out", str(backup_out), "-r", room])
    assert backup_out.exists()

    _run_text(root, ["room", "cleanse", "-r", room])
    _run_text(root, ["room", "cleanse", "--apply", "--prune-prototypes", "--trash", "-r", room])

    _run_text(root, ["ticket", "reopen", "01", "--reason", "Check concurrency", "-r", room])
    _run_text(root, ["doc", "archive", "research/storage", "-r", room])


def test_cli_error_paths_return_nonzero_and_json_error(tmp_path: Path) -> None:
    """Missing room, unknown IDs, bad flags produce structured non-zero exits."""
    root = tmp_path / "home"
    root.mkdir()

    res_missing = invoke_wr(["resume", "--json"], wr_home=root)
    assert res_missing.exit_code == 1
    assert "not_found" in res_missing.stderr

    _run_json(root, ["room", "init", "err-room", "--destination", "Test errors"])

    res_not_found = invoke_wr(["read", "nonexistent/doc", "-r", "err-room", "--json"], wr_home=root)
    assert res_not_found.exit_code == 1
    assert "not_found" in res_not_found.stderr

    res_bad_resolve = invoke_wr(["fog", "resolve", "F99", "-r", "err-room"], wr_home=root)
    assert res_bad_resolve.exit_code != 0

    res_ambiguous_doc = invoke_wr(
        [
            "doc",
            "add",
            "notes/a",
            "--kind",
            "note",
            "--title",
            "A",
            "--stdin",
            "--file",
            str(tmp_path / "x.md"),
            "-r",
            "err-room",
        ],
        wr_home=root,
    )
    assert res_ambiguous_doc.exit_code != 0


def test_cli_global_flags_work_before_and_after_subcommands(tmp_path: Path) -> None:
    """Global flags (`-r`, `--json`, `--full`) work in any position on the command line."""
    root = tmp_path / "home"
    root.mkdir()
    _run_json(root, ["room", "init", "pos-room", "--destination", "Flag position test"])

    res_before = invoke_wr(["-r", "pos-room", "--json", "resume"], wr_home=root)
    res_after = invoke_wr(["resume", "-r", "pos-room", "--json"], wr_home=root)
    assert res_before.exit_code == 0
    assert res_after.exit_code == 0
    assert json.loads(res_before.stdout)["slug"] == "pos-room"
    assert json.loads(res_after.stdout)["slug"] == "pos-room"
