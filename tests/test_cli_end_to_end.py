"""End-to-end CLI tests running `wr` via subprocess against a temporary `WR_HOME`."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path


def _run_wr(
    args: list[str],
    *,
    root: Path,
    stdin: str | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "WR_HOME": str(root)}
    env.pop("WR_ROOM", None)
    return subprocess.run(
        [sys.executable, "-m", "wr.cli.app", *args],
        input=stdin,
        text=True,
        capture_output=True,
        env=env,
        check=check,
    )


def test_help_and_version_work(tmp_path: Path) -> None:
    """`wr --help` lists all 13 top-level verbs concisely."""
    res = _run_wr(["--help"], root=tmp_path)
    assert res.returncode == 0
    for verb in (
        "resume",
        "ready",
        "grill",
        "ticket",
        "decision",
        "fog",
        "out",
        "rule",
        "doc",
        "search",
        "read",
        "phase",
        "room",
    ):
        assert verb in res.stdout


def test_init_creates_v3_schema_with_all_fts5_tables(tmp_path: Path) -> None:
    """`wr room init` creates `warroom.db` with all v3 tables, FTS5 virtual tables, and triggers."""
    root = tmp_path / "home"
    root.mkdir()
    res = _run_wr(["room", "init", "alpha", "--destination", "Ship alpha", "--json"], root=root)
    payload = json.loads(res.stdout)
    assert payload["room"]["slug"] == "alpha"
    assert payload["room"]["phase"] == "explore"
    db_path = Path(payload["db_path"])
    assert db_path.exists()

    conn = sqlite3.connect(db_path)
    try:
        objects = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'trigger')").fetchall()
        }
    finally:
        conn.close()

    expected = {
        "meta",
        "room",
        "room_phases",
        "phase_history",
        "destination_history",
        "docs",
        "sections",
        "decisions",
        "decision_topics",
        "tickets",
        "ticket_edges",
        "fog_items",
        "fog_ticket_links",
        "out_of_scope",
        "rules",
        "artifacts",
        "links",
        "sections_fts",
        "decisions_fts",
        "tickets_fts",
        "fog_fts",
        "out_fts",
        "sections_ai",
        "sections_ad",
        "sections_au",
        "decisions_ai",
        "decisions_ad",
        "decisions_au",
        "tickets_ai",
        "tickets_ad",
        "tickets_au",
        "fog_ai",
        "fog_ad",
        "fog_au",
        "out_ai",
        "out_ad",
        "out_au",
    }
    assert expected.issubset(objects)


def test_end_to_end_room_workflow_and_cleanse(tmp_path: Path) -> None:
    """Run a realistic end-to-end war-room flow: init, doc, ticket, decision, grill, search, export, cleanse."""
    root = tmp_path / "home"
    root.mkdir()
    room = "pricing-v2"

    _run_wr(["room", "init", room, "--destination", "Ship usage-based billing"], root=root)
    _run_wr(["phase", "set", "design", "--goal", "Lock data model", "--new-phase", "-r", room], root=root)

    # Ingest a research doc and a design doc via stdin
    research_md = (
        "## Overview\nUsage metering needs idempotent event ingestion.\n\n"
        "## Tradeoffs\nSQLite ledger vs Postgres queue. SQLite wins for single-node latency.\n"
    )
    _run_wr(
        [
            "doc",
            "add",
            "research/metering",
            "--kind",
            "research",
            "--title",
            "Metering research",
            "--stdin",
            "-r",
            room,
        ],
        root=root,
        stdin=research_md,
    )
    _run_wr(
        [
            "doc",
            "add",
            "design/metering",
            "--kind",
            "design",
            "--title",
            "Metering design",
            "--stdin",
            "-r",
            room,
        ],
        root=root,
        stdin="## Design\nIdempotency via (account_id, event_id).\n",
    )

    # Create tickets with dependency
    _run_wr(
        [
            "ticket",
            "add",
            "01",
            "--phase",
            "design",
            "--type",
            "research",
            "--title",
            "Check idempotency",
            "--question",
            "What key prevents double billing?",
            "-r",
            room,
        ],
        root=root,
    )
    _run_wr(
        [
            "ticket",
            "add",
            "02",
            "--phase",
            "design",
            "--type",
            "grilling",
            "--title",
            "Choose ledger store",
            "--question",
            "SQLite or Postgres for metering ledger?",
            "--blocked-by",
            "01",
            "-r",
            room,
        ],
        root=root,
    )

    # Ready shows only 01
    ready_before = json.loads(_run_wr(["ready", "-r", room, "--json"], root=root).stdout)
    assert [t["public_id"] for t in ready_before["tickets"]] == ["01"]

    # Claim and close 01 with a decision
    _run_wr(["ticket", "claim", "01", "--assignee", "researcher", "-r", room], root=root)
    _run_wr(
        [
            "ticket",
            "close",
            "01",
            "--answer",
            "Use event_id + account_id composite key.",
            "--decide",
            "Idempotency via (account_id, event_id)",
            "--topic",
            "metering",
            "--new-topic",
            "-r",
            room,
        ],
        root=root,
    )

    # Ticket 02 is now ready & grillable
    ready_after = json.loads(_run_wr(["ready", "-r", room, "--json"], root=root).stdout)
    assert [t["public_id"] for t in ready_after["tickets"]] == ["02"]

    grill_pack = json.loads(_run_wr(["grill", "02", "-r", room, "--json"], root=root).stdout)
    assert grill_pack["target_ticket"]["public_id"] == "02"
    assert grill_pack["target_ticket"]["question"] == "SQLite or Postgres for metering ledger?"

    # Search finds sections and decisions
    search_res = json.loads(_run_wr(["search", "idempotency", "-r", room, "--json"], root=root).stdout)
    assert len(search_res["hits"]) >= 1

    # Read outline & section
    outline = json.loads(_run_wr(["read", "research/metering", "--outline", "-r", room, "--json"], root=root).stdout)
    assert [s["heading"] for s in outline["sections"]] == ["Overview", "Tradeoffs"]
    section = json.loads(
        _run_wr(["read", "research/metering", "--section", "Tradeoffs", "-r", room, "--json"], root=root).stdout
    )
    assert "single-node latency" in section["section"]["body"]

    # Resume text is compact and includes our decision
    resume_txt = _run_wr(["resume", "-r", room], root=root).stdout
    assert "pricing-v2" in resume_txt
    assert "phase=design" in resume_txt
    assert "Idempotency via (account_id, event_id)" in resume_txt

    # Export design markdown
    export_path = tmp_path / "DESIGN.md"
    _run_wr(["room", "export", "--design", "--out", str(export_path), "-r", room], root=root)
    exported = export_path.read_text(encoding="utf-8")
    assert "Idempotency via (account_id, event_id)" in exported

    # Cleanse dry-run then apply on an untracked prototype orphan
    proto_dir = root / ".war-rooms" / room / "prototypes"
    proto_dir.mkdir(parents=True, exist_ok=True)
    scratch = proto_dir / "scratch.tmp"
    scratch.write_text("junk", encoding="utf-8")
    dry = json.loads(_run_wr(["room", "cleanse", "-r", room, "--json"], root=root).stdout)
    assert any(item["rel_path"] == "prototypes/scratch.tmp" for item in dry["disk_orphans"])
    assert scratch.exists()

    applied = json.loads(
        _run_wr(["room", "cleanse", "--apply", "--prune-prototypes", "--trash", "-r", room, "--json"], root=root).stdout
    )
    assert applied["mode"] == "prune_prototypes"
    assert not scratch.exists()
    assert any(item["rel_path"] == "prototypes/scratch.tmp" for item in applied["pruned_paths"])
    assert applied["trash_dir"] is not None

    # Backup produces a valid SQLite copy
    backup_path = tmp_path / "backup.db"
    _run_wr(["room", "backup", "--out", str(backup_path), "-r", room], root=root)
    assert backup_path.exists()
    assert backup_path.stat().st_size > 0
