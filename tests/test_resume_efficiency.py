"""Efficiency tests for `wr resume` and `wr grill` token budgets."""

from __future__ import annotations

import json
from pathlib import Path

from tests.conftest import invoke_wr, run_wr


def _seed_heavy_room(wr_home: Path, room: str) -> None:
    def _ok(args: list[str], stdin: str | None = None) -> None:
        res = invoke_wr(args, wr_home=wr_home, input_text=stdin)
        assert res.exit_code == 0, f"seed failed {args}: {res.stderr}"

    _ok(["room", "init", room, "--destination", "Build high-throughput indexing engine"])
    _ok(["rule", "add", "Keep stdout compact and deterministic.", "-r", room])

    # 20 long research docs
    for idx in range(20):
        body = (
            f"## Context\nDetailed research document #{idx} covering SQLite WAL concurrency, "
            f"checkpoint intervals, page sizes, and mmap tuning. " + ("detail " * 80) + "\n\n"
            f"## Benchmarks\nMeasured throughput for run #{idx}: 12,000 queries/sec. " + ("metric " * 80) + "\n"
        )
        _ok(
            [
                "doc",
                "add",
                f"research/topic-{idx:02d}",
                "--kind",
                "research",
                "--title",
                f"Research topic {idx:02d}",
                "--stdin",
                "-r",
                room,
            ],
            stdin=body,
        )

    # 30 decisions
    for idx in range(30):
        _ok(
            [
                "decision",
                "add",
                f"Decision {idx:02d}: keep storage invariant #{idx} enforced",
                "--detail",
                f"Extended rationale for decision #{idx}. " + ("rationale " * 40),
                "--topic",
                f"topic-{idx % 5}",
                "--new-topic",
                "-r",
                room,
            ]
        )

    # 12 open fog items
    for idx in range(12):
        _ok(["fog", "add", f"Open fog question #{idx} about edge case {idx}", "--force", "-r", room])

    # 10 open tickets (mix of afk/hitl, including a grilling ticket)
    for idx in range(1, 10):
        _ok(
            [
                "ticket",
                "add",
                f"{idx:02d}",
                "--phase",
                "explore",
                "--type",
                "research",
                "--title",
                f"Research task {idx:02d}",
                "--question",
                f"Question {idx:02d}",
                "--force",
                "-r",
                room,
            ]
        )
    _ok(
        [
            "ticket",
            "add",
            "10",
            "--phase",
            "explore",
            "--type",
            "grilling",
            "--title",
            "Pick SQLite WAL checkpoint strategy",
            "--question",
            "Should we run PASSIVE or TRUNCATE checkpoints on close?",
            "-r",
            room,
        ]
    )


def test_resume_stays_compact_even_on_heavy_room(wr_home: Path) -> None:
    """`wr resume` text output must stay under 2,500 chars (~600 tokens) even with 20 docs and 30 decisions."""
    room = "heavy-room"
    _seed_heavy_room(wr_home, room)

    res = run_wr(["resume", "-r", room], wr_home=wr_home)
    assert res.returncode == 0
    compact_text = res.stdout
    assert len(compact_text) < 2500, f"resume output too large ({len(compact_text)} chars):\n{compact_text}"
    assert "Decisions (30):" in compact_text
    assert "Fog open (12):" in compact_text
    assert "... 8 more hidden: `wr fog list -r heavy-room`" in compact_text
    assert "... 25 more hidden: `wr decision list -r heavy-room --full`" in compact_text
    assert "[topic-" in compact_text

    # --full returns all 30 decisions and 12 fog items in JSON
    full_res = run_wr(["resume", "--full", "-r", room, "--json"], wr_home=wr_home)
    assert full_res.returncode == 0
    full_json = json.loads(full_res.stdout)
    assert len(full_json["active_decisions"]) == 30
    assert len(full_json["open_fog"]) == 12


def test_grill_pack_stays_focused_on_heavy_room(wr_home: Path) -> None:
    """`wr grill <ticket>` returns bounded evidence (~2,000 chars target) instead of dumping all 20 docs."""
    room = "heavy-grill"
    _seed_heavy_room(wr_home, room)

    grill_res = run_wr(["grill", "10", "-r", room], wr_home=wr_home)
    assert grill_res.returncode == 0
    grill_text = grill_res.stdout
    assert "Pick SQLite WAL checkpoint strategy" in grill_text
    assert len(grill_text) < 2500, f"grill output too large ({len(grill_text)} chars)"

    grill_json_res = run_wr(["grill", "10", "-r", room, "--json"], wr_home=wr_home)
    assert grill_json_res.returncode == 0
    grill_json = json.loads(grill_json_res.stdout)
    assert len(grill_json["search_hits"]) <= 5
