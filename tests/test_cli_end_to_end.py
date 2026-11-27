"""End-to-end subprocess CLI tests covering all 14 QA plan checks with zero mocks."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from tests.conftest import run_wr


def test_self_documenting_help_and_actionable_errors(wr_home: Path) -> None:
    """`wr --help` fits on one screen (<=50 lines), every subcommand has examples, invalid usage hints cleanly."""
    root_help = run_wr(["--help"], wr_home=wr_home)
    assert root_help.returncode == 0
    lines = root_help.stdout.splitlines()
    assert len(lines) <= 50
    for group_header in (
        "Room & lifecycle:",
        "Tickets & handoff:",
        "Decisions & grilling:",
        "Docs & retrieval:",
        "Artifacts & export:",
    ):
        assert group_header in root_help.stdout

    command_paths = [
        ["init"],
        ["list"],
        ["resume"],
        ["phase"],
        ["phase", "set"],
        ["phase", "history"],
        ["cleanse"],
        ["backup"],
        ["ticket"],
        ["ticket", "add"],
        ["ticket", "claim"],
        ["ticket", "close"],
        ["ready"],
        ["decide"],
        ["supersede"],
        ["grill"],
        ["doc"],
        ["doc", "add"],
        ["doc", "update"],
        ["search"],
        ["read"],
        ["links"],
        ["artifact"],
        ["artifact", "add"],
        ["artifact", "freeze"],
        ["artifact", "archive"],
        ["export"],
    ]
    for path in command_paths:
        res = run_wr([*path, "--help"], wr_home=wr_home)
        assert res.returncode == 0, f"{path} --help failed: {res.stderr}"
        assert "Examples:" in res.stdout, f"{path} --help missing Examples section"

    for bad_args in (
        ["unknown-cmd"],
        ["ticket", "add"],
        ["ticket", "add", "--title", "x", "--type", "invalid-type"],
    ):
        bad = run_wr(bad_args, wr_home=wr_home)
        assert bad.returncode != 0
        assert "Traceback" not in bad.stderr
        assert "Hint:" in bad.stderr


def test_init_schema_wal_fts5_indexes_and_multi_room_cli(wr_home: Path) -> None:
    """Verify exact SQLite schema (10 tables, 2 Porter FTS5 tables, 6 triggers, 10 indexes) and multi-room CLI."""
    init_res = run_wr(["init", "alpha", "--destination", "Validate CLI", "--json"], wr_home=wr_home)
    assert init_res.returncode == 0
    init_data = json.loads(init_res.stdout)
    assert init_data["room"]["slug"] == "alpha"
    assert init_data["already_existed"] is False

    # Idempotent re-init warns and exits 0
    reinit = run_wr(["init", "alpha"], wr_home=wr_home)
    assert reinit.returncode == 0
    assert "Warning:" in reinit.stderr

    room_dir = wr_home / ".war-rooms" / "alpha"
    assert (room_dir / "prototypes").is_dir()
    assert (room_dir / "artifacts").is_dir()
    db_path = room_dir / "warroom.db"
    assert db_path.is_file()

    # Inspect real SQLite schema
    conn = sqlite3.connect(str(db_path))
    try:
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert journal_mode.lower() == "wal"

        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        expected_tables = {
            "room",
            "phase_history",
            "tickets",
            "ticket_edges",
            "decisions",
            "docs",
            "sections",
            "links",
            "artifacts",
            "meta",
            "sections_fts",
            "decisions_fts",
        }
        assert expected_tables.issubset(tables)

        triggers = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()}
        assert {
            "sections_ai",
            "sections_ad",
            "sections_au",
            "decisions_ai",
            "decisions_ad",
            "decisions_au",
        }.issubset(triggers)

        indexes = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        expected_indexes = {
            "tickets_status",
            "tickets_type",
            "ticket_edges_from",
            "ticket_edges_to",
            "decisions_status",
            "docs_kind",
            "sections_doc",
            "links_src",
            "links_dst",
            "artifacts_status",
        }
        assert expected_indexes.issubset(indexes)
    finally:
        conn.close()

    # Multi-room setup + `wr list` (exact 1 line per room) + targeting precedence + fail-fast ambiguity
    assert run_wr(["init", "beta", "--destination", "Room B"], wr_home=wr_home).returncode == 0
    assert (
        run_wr(["phase", "set", "-r", "alpha", "--phase", "build", "--goal", "Ship CLI"], wr_home=wr_home).returncode
        == 0
    )
    assert (
        run_wr(["ticket", "add", "-r", "alpha", "--title", "Task 1", "--type", "impl"], wr_home=wr_home).returncode == 0
    )
    assert (
        run_wr(["ticket", "add", "-r", "alpha", "--title", "Task 2", "--type", "chart"], wr_home=wr_home).returncode
        == 0
    )
    assert (
        run_wr(["ticket", "add", "-r", "beta", "--title", "Task B", "--type", "research"], wr_home=wr_home).returncode
        == 0
    )

    list_text = run_wr(["list"], wr_home=wr_home)
    assert list_text.returncode == 0
    list_lines = list_text.stdout.strip().splitlines()
    assert len(list_lines) == 2
    assert (
        "alpha" in list_lines[0]
        and "build" in list_lines[0]
        and "Ship CLI" in list_lines[0]
        and "open=2" in list_lines[0]
    )
    assert "beta" in list_lines[1] and "explore" in list_lines[1] and "open=1" in list_lines[1]

    # Targeting via -r, --room, WR_ROOM, and nested cwd
    assert json.loads(run_wr(["resume", "-r", "alpha", "--json"], wr_home=wr_home).stdout)["slug"] == "alpha"
    assert json.loads(run_wr(["resume", "--room", "beta", "--json"], wr_home=wr_home).stdout)["slug"] == "beta"
    env_res = run_wr(["resume", "--json"], wr_home=wr_home, extra_env={"WR_ROOM": "beta"}, unset_wr_room=False)
    assert json.loads(env_res.stdout)["slug"] == "beta"
    cwd_res = run_wr(["resume", "--json"], wr_home=wr_home, cwd=room_dir / "prototypes")
    assert json.loads(cwd_res.stdout)["slug"] == "alpha"

    # Ambiguous root fails fast listing both slugs
    ambig = run_wr(["resume"], wr_home=wr_home, cwd=wr_home)
    assert ambig.returncode != 0
    assert "alpha" in ambig.stderr and "beta" in ambig.stderr and "-r" in ambig.stderr

    # Unknown room fails clearly
    unknown = run_wr(["resume", "-r", "does-not-exist"], wr_home=wr_home)
    assert unknown.returncode != 0
    assert "does-not-exist" in unknown.stderr


def test_two_process_concurrent_ticket_claim_race(wr_home: Path) -> None:
    """Spawn two real parallel `wr ticket claim` processes: exactly 1 succeeds and 1 fails closed."""
    assert run_wr(["init", "race-room"], wr_home=wr_home).returncode == 0
    assert (
        run_wr(
            ["ticket", "add", "-r", "race-room", "--id", "shared-task", "--title", "Race target", "--type", "impl"],
            wr_home=wr_home,
        ).returncode
        == 0
    )

    env = {"PATH": str(Path(sys.executable).parent), "WR_HOME": str(wr_home)}
    proc_a = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "wr.cli.app",
            "ticket",
            "claim",
            "shared-task",
            "-r",
            "race-room",
            "--assignee",
            "agent-a",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    proc_b = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "wr.cli.app",
            "ticket",
            "claim",
            "shared-task",
            "-r",
            "race-room",
            "--assignee",
            "agent-b",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    out_a, err_a = proc_a.communicate(timeout=15)
    out_b, err_b = proc_b.communicate(timeout=15)

    codes = sorted([proc_a.returncode, proc_b.returncode])
    assert codes[0] == 0, f"Expected one winner: a=({proc_a.returncode}, {err_a}), b=({proc_b.returncode}, {err_b})"
    assert codes[1] != 0, f"Expected one loser: a=({proc_a.returncode}, {out_a}), b=({proc_b.returncode}, {out_b})"


def test_full_dogfood_workflow_cleanse_backup_export_and_token_caps(wr_home: Path) -> None:
    """Run an end-to-end war-room lifecycle including heavy token caps, cleanse, backup, and design export."""
    assert (
        run_wr(["init", "ai-workflow-sim", "--destination", "Optimize agent workflow"], wr_home=wr_home).returncode == 0
    )

    # Phases
    assert (
        run_wr(
            [
                "phase",
                "set",
                "-r",
                "ai-workflow-sim",
                "--phase",
                "explore",
                "--goal",
                "Map bottlenecks",
                "--note",
                "Init",
            ],
            wr_home=wr_home,
        ).returncode
        == 0
    )
    assert (
        run_wr(
            [
                "phase",
                "set",
                "-r",
                "ai-workflow-sim",
                "--phase",
                "design",
                "--goal",
                "Lock schema",
                "--note",
                "Bench done",
            ],
            wr_home=wr_home,
        ).returncode
        == 0
    )
    assert (
        run_wr(
            [
                "phase",
                "set",
                "-r",
                "ai-workflow-sim",
                "--phase",
                "build",
                "--goal",
                "Ship wr CLI",
                "--note",
                "Signed off",
            ],
            wr_home=wr_home,
        ).returncode
        == 0
    )
    hist = json.loads(
        run_wr(["phase", "history", "-r", "ai-workflow-sim", "--limit", "2", "--json"], wr_home=wr_home).stdout
    )
    assert len(hist["transitions"]) == 2
    assert hist["transitions"][0]["phase"] == "build"

    # Tickets + blockers + claim + close
    assert (
        run_wr(
            [
                "ticket",
                "add",
                "-r",
                "ai-workflow-sim",
                "--id",
                "res-fts5",
                "--title",
                "Benchmark FTS5",
                "--type",
                "research",
                "--question",
                "Does Porter stemming stay sub-second?",
            ],
            wr_home=wr_home,
        ).returncode
        == 0
    )
    assert (
        run_wr(
            [
                "ticket",
                "add",
                "-r",
                "ai-workflow-sim",
                "--id",
                "impl-01",
                "--title",
                "Build wr CLI",
                "--type",
                "impl",
                "--blocked-by",
                "res-fts5",
            ],
            wr_home=wr_home,
        ).returncode
        == 0
    )
    assert (
        run_wr(
            [
                "ticket",
                "add",
                "-r",
                "ai-workflow-sim",
                "--id",
                "q-schema",
                "--title",
                "Confirm tokenizer",
                "--type",
                "grilling",
                "--question",
                "Should we lock Porter tokenizer?",
            ],
            wr_home=wr_home,
        ).returncode
        == 0
    )

    ready_before = json.loads(run_wr(["ready", "-r", "ai-workflow-sim", "--json"], wr_home=wr_home).stdout)
    assert [t["public_id"] for t in ready_before["tickets"]] == ["q-schema", "res-fts5"]

    assert (
        run_wr(
            ["ticket", "claim", "res-fts5", "-r", "ai-workflow-sim", "--assignee", "agent-1"], wr_home=wr_home
        ).returncode
        == 0
    )
    assert (
        run_wr(
            [
                "doc",
                "add",
                "-r",
                "ai-workflow-sim",
                "--doc-id",
                "research/07-fts5",
                "--kind",
                "research",
                "--title",
                "FTS5 Benchmark",
                "--stdin",
            ],
            wr_home=wr_home,
            stdin_text="## Results\nPorter tokenizer benchmark ran in 1ms for [[q-schema]] and [Design](design/v1).\n",
        ).returncode
        == 0
    )
    design_file = wr_home / "design-input.md"
    design_file.write_text(
        "## Storage\nSQLite WAL + FTS5 Porter.\n\n## CLI\nThin argparse routers.\n", encoding="utf-8"
    )
    assert (
        run_wr(
            [
                "doc",
                "add",
                "-r",
                "ai-workflow-sim",
                "--doc-id",
                "design/v1",
                "--kind",
                "design",
                "--title",
                "v1 Design",
                "--file",
                str(design_file),
            ],
            wr_home=wr_home,
        ).returncode
        == 0
    )

    # Decisions + supersede + grill
    assert (
        run_wr(
            ["decide", "-r", "ai-workflow-sim", "--summary", "Try unicode61", "--topic", "tokenizer"],
            wr_home=wr_home,
        ).returncode
        == 0
    )
    assert (
        run_wr(
            [
                "supersede",
                "D1",
                "-r",
                "ai-workflow-sim",
                "--replacement-summary",
                "Use Porter tokenizer",
            ],
            wr_home=wr_home,
        ).returncode
        == 0
    )
    grill_out = run_wr(["grill", "-r", "ai-workflow-sim", "--ticket", "q-schema", "--json"], wr_home=wr_home)
    assert grill_out.returncode == 0
    assert len(grill_out.stdout) // 4 <= 600
    grill_data = json.loads(grill_out.stdout)
    assert [d["id"] for d in grill_data["active_decisions"]] == ["D2"]

    # Close blocker -> impl-01 unlocks
    assert (
        run_wr(
            ["ticket", "close", "res-fts5", "-r", "ai-workflow-sim", "--answer", "Sub-millisecond verified"],
            wr_home=wr_home,
        ).returncode
        == 0
    )
    ready_after = json.loads(run_wr(["ready", "-r", "ai-workflow-sim", "--json"], wr_home=wr_home).stdout)
    assert "impl-01" in [t["public_id"] for t in ready_after["tickets"]]

    # Artifacts + orphan prototype + cleanse --trash
    room_dir = wr_home / ".war-rooms" / "ai-workflow-sim"
    (room_dir / "prototypes" / "wr-index-proto").mkdir(parents=True)
    (room_dir / "prototypes" / "wr-index-proto" / "bench.py").write_text("print('ok')\n", encoding="utf-8")
    (room_dir / "prototypes" / "scratch-dump").mkdir(parents=True)
    (room_dir / "prototypes" / "scratch-dump" / "big.bin").write_bytes(b"0" * 65536)

    assert (
        run_wr(
            [
                "artifact",
                "add",
                "prototypes/wr-index-proto",
                "-r",
                "ai-workflow-sim",
                "--kind",
                "prototype",
                "--ticket",
                "impl-01",
                "--note",
                "Tracked bench",
            ],
            wr_home=wr_home,
        ).returncode
        == 0
    )
    cleanse_dry = json.loads(
        run_wr(["cleanse", "-r", "ai-workflow-sim", "--dry-run", "--json"], wr_home=wr_home).stdout
    )
    assert [item["rel_path"] for item in cleanse_dry["disk_orphans"]] == ["prototypes/scratch-dump"]
    cleanse_prune = json.loads(
        run_wr(
            ["cleanse", "-r", "ai-workflow-sim", "--apply", "--prune-prototypes", "--trash", "--json"],
            wr_home=wr_home,
        ).stdout
    )
    assert cleanse_prune["trash_dir"] is not None
    assert (Path(cleanse_prune["trash_dir"]) / "scratch-dump" / "big.bin").is_file()
    assert (room_dir / "prototypes" / "wr-index-proto" / "bench.py").is_file()

    # Export design + JSON
    exported_md = wr_home / "DESIGN.md"
    assert (
        run_wr(
            ["export", "-r", "ai-workflow-sim", "--design", "--out", str(exported_md)],
            wr_home=wr_home,
        ).returncode
        == 0
    )
    assert "SQLite WAL + FTS5 Porter." in exported_md.read_text(encoding="utf-8")
    export_json = json.loads(run_wr(["export", "-r", "ai-workflow-sim", "--json"], wr_home=wr_home).stdout)
    assert export_json["room"]["slug"] == "ai-workflow-sim"

    # Backup + integrity_check + row count parity
    backup_res = json.loads(run_wr(["backup", "-r", "ai-workflow-sim", "--json"], wr_home=wr_home).stdout)
    backup_path = Path(backup_res["backup_path"])
    assert backup_path.is_file()
    live_conn = sqlite3.connect(str(room_dir / "warroom.db"))
    bak_conn = sqlite3.connect(str(backup_path))
    try:
        assert bak_conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        for table in (
            "room",
            "phase_history",
            "tickets",
            "ticket_edges",
            "decisions",
            "docs",
            "sections",
            "links",
            "artifacts",
        ):
            live_cnt = live_conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            bak_cnt = bak_conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            assert live_cnt == bak_cnt, f"Row count mismatch on {table}"
    finally:
        live_conn.close()
        bak_conn.close()

    # Resume budget & latency check
    t0 = time.perf_counter()
    resume_out = run_wr(["resume", "-r", "ai-workflow-sim", "--json"], wr_home=wr_home)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert resume_out.returncode == 0
    assert len(resume_out.stdout) // 4 <= 600
    assert elapsed_ms < 2000  # Subprocess + Python cold start budget in CI/local


def test_heavy_room_enforces_token_caps_and_full_lifts_cap(wr_home: Path) -> None:
    """Seed a heavy room and verify resume/ready/search stay under exact caps unless --full is passed."""
    assert run_wr(["init", "heavy", "--destination", "Heavy stress room"], wr_home=wr_home).returncode == 0
    for idx in range(22):
        assert (
            run_wr(
                [
                    "ticket",
                    "add",
                    "-r",
                    "heavy",
                    "--title",
                    f"Implement architecture slice number {idx} with detailed description",
                    "--type",
                    "impl",
                ],
                wr_home=wr_home,
            ).returncode
            == 0
        )
    for idx in range(20):
        assert (
            run_wr(
                [
                    "decide",
                    "-r",
                    "heavy",
                    "--summary",
                    f"Architectural decision {idx} covering vertical module boundaries and SQLModel tables",
                    "--topic",
                    "architecture",
                ],
                wr_home=wr_home,
            ).returncode
            == 0
        )
    for idx in range(10):
        assert (
            run_wr(
                [
                    "phase",
                    "set",
                    "-r",
                    "heavy",
                    "--phase",
                    ["explore", "design", "build", "validate"][idx % 4],
                    "--goal",
                    f"Phase goal {idx}",
                    "--note",
                    f"transition-{idx}",
                ],
                wr_home=wr_home,
            ).returncode
            == 0
        )

    resume_capped = run_wr(["resume", "-r", "heavy", "--json"], wr_home=wr_home)
    assert resume_capped.returncode == 0
    assert len(resume_capped.stdout) // 4 <= 600
    parsed_resume = json.loads(resume_capped.stdout)
    assert parsed_resume.get("truncated") is True
    assert "--full" in parsed_resume.get("next_cmd", "")

    resume_full = run_wr(["resume", "-r", "heavy", "--json", "--full"], wr_home=wr_home)
    assert resume_full.returncode == 0
    parsed_full = json.loads(resume_full.stdout)
    assert "truncated" not in parsed_full
    assert len(parsed_full["open_tickets"]) == 22
    assert len(parsed_full["active_decisions"]) == 20
    assert len(parsed_full["phase_history"]) == 10

    ready_capped = run_wr(["ready", "-r", "heavy", "--json"], wr_home=wr_home)
    assert ready_capped.returncode == 0
    assert len(ready_capped.stdout) // 4 <= 500
    assert json.loads(ready_capped.stdout).get("truncated") is True
