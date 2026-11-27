"""Tests for resume-efficiency CLI ergonomics: notes read, --full text, doc list, read auto-outline, grill context."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_cli_inprocess import _invoke


def test_room_notes_read_and_show_full(
    wr_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`wr room notes` reads when text is omitted; `wr room show` previews notes and honors `--full`."""
    _invoke(
        ["init", "notes-room", "--destination", "Ship fast"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )

    code, out, _ = _invoke(
        ["room", "notes", "-r", "notes-room"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys
    )
    assert code == 0 and "(no notes" in out

    long_notes = "Standing note line. " * 25 + "TAIL_MARKER"
    code, out, _ = _invoke(
        ["room", "notes", "-r", "notes-room", long_notes],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "Updated notes" in out

    code, out, _ = _invoke(
        ["room", "notes", "-r", "notes-room"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys
    )
    assert code == 0 and "TAIL_MARKER" in out

    code, out, _ = _invoke(
        ["room", "notes", "-r", "notes-room", "--json", "--full"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "TAIL_MARKER" in json.loads(out)["notes"]

    code, out, _ = _invoke(
        ["room", "show", "-r", "notes-room"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys
    )
    assert code == 0 and "wr room notes -r notes-room" in out and "TAIL_MARKER" not in out

    code, out, _ = _invoke(
        ["room", "show", "-r", "notes-room", "--full"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "TAIL_MARKER" in out


def test_resume_compact_breakdown_and_text_full(
    wr_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`wr resume` shows ticket type/mode & ready counts, omits unset frontier, and expands on `--full`."""
    long_notes = "Context bullet " * 15 + "FULL_NOTE_END"
    _invoke(
        ["init", "res-room", "--destination", "Long unique destination string", "--notes", long_notes],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    _invoke(
        ["ticket", "add", "-r", "res-room", "--id", "t-afk", "--title", "AFK task", "--type", "research"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    _invoke(
        ["ticket", "add", "-r", "res-room", "--id", "t-hitl", "--title", "HITL question", "--type", "grilling"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    for idx in range(1, 7):
        _invoke(
            ["fog", "add", "-r", "res-room", f"Fog unknown #{idx} with detail"],
            wr_home=wr_home,
            monkeypatch=monkeypatch,
            capsys=capsys,
        )

    code, out, _ = _invoke(["resume", "-r", "res-room"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0
    assert "Frontier:" not in out
    assert out.count("Long unique destination string") == 1
    assert "ready: 1 afk, 1 hitl" in out
    assert "wr room notes -r res-room" in out
    assert "FULL_NOTE_END" not in out
    assert "Fog unknown #6" not in out

    code, full_out, _ = _invoke(
        ["resume", "-r", "res-room", "--full"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0
    assert "FULL_NOTE_END" in full_out
    assert "Fog unknown #6" in full_out
    assert "t-afk" in full_out and "t-hitl" in full_out


def test_doc_list_and_read_auto_outline(
    wr_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`wr doc list` lists active/filtered/archived docs; `wr read` auto-outlines long docs unless `--full`."""
    _invoke(["init", "doc-room", "--destination", "Docs"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)

    short_md = tmp_path / "short.md"
    short_md.write_text("## Summary\nShort body content.\n", encoding="utf-8")
    long_md = tmp_path / "long.md"
    long_body = (
        "## Section One\n"
        + ("Detailed paragraph text for benchmark. " * 60)
        + "\n\n## Section Two\nIntro paragraph for section two.\n\nSecond paragraph with TAIL_SEC2.\n"
    )
    long_md.write_text(long_body, encoding="utf-8")

    _invoke(
        [
            "doc",
            "add",
            "-r",
            "doc-room",
            "--doc-id",
            "notes/short",
            "--kind",
            "note",
            "--title",
            "Short",
            "--file",
            str(short_md),
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    _invoke(
        [
            "doc",
            "add",
            "-r",
            "doc-room",
            "--doc-id",
            "research/long",
            "--kind",
            "research",
            "--title",
            "Long",
            "--file",
            str(long_md),
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    _invoke(
        [
            "doc",
            "add",
            "-r",
            "doc-room",
            "--doc-id",
            "notes/old",
            "--kind",
            "note",
            "--title",
            "Old",
            "--file",
            str(short_md),
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    _invoke(["doc", "archive", "-r", "doc-room", "notes/old"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)

    # `wr doc list` active only, --kind filter, --all, and --json
    code, out, _ = _invoke(["doc", "list", "-r", "doc-room"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and "notes/short" in out and "research/long" in out and "notes/old" not in out

    code, out, _ = _invoke(
        ["doc", "list", "-r", "doc-room", "--kind", "research"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "research/long" in out and "notes/short" not in out

    code, out, _ = _invoke(
        ["doc", "list", "-r", "doc-room", "--all"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "notes/old [note/archived]" in out

    code, out, _ = _invoke(
        ["doc", "list", "-r", "doc-room", "--json"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and len(json.loads(out)["docs"]) == 2

    # Short doc reads full body directly
    code, out, _ = _invoke(
        ["read", "notes/short", "-r", "doc-room"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys
    )
    assert code == 0 and "Short body content." in out and "auto-outlined" not in out

    # Long doc auto-outlines by default
    code, out, _ = _invoke(
        ["read", "research/long", "-r", "doc-room"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys
    )
    assert code == 0 and "auto-outlined" in out and "Section Two" in out and "TAIL_SEC2" not in out

    # `--full` prints full body for long doc
    code, out, _ = _invoke(
        ["read", "research/long", "-r", "doc-room", "--full"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "TAIL_SEC2" in out and "auto-outlined" not in out

    # `--section` still jumps straight to the section
    code, out, _ = _invoke(
        ["read", "research/long", "-r", "doc-room", "--section", "Section Two"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "TAIL_SEC2" in out


def test_grill_inlines_linked_decisions_and_sections(
    wr_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`wr grill` renders linked decisions (with detail), linked doc sections, and deduplicates decision hits."""
    _invoke(
        ["init", "grill-room", "--destination", "Design API"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys
    )

    detail_tail = "RATIONALE_TAIL_MARKER"
    long_detail = ("Validation lives at the HTTP boundary so the core model stays agnostic. " * 4) + detail_tail
    _invoke(
        [
            "decide",
            "-r",
            "grill-room",
            "--summary",
            "Task inputs stay separate from labels",
            "--detail",
            long_detail,
            "--topic",
            "inputs",
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )

    doc_file = tmp_path / "inputs.md"
    doc_file.write_text(
        "## Submit contract\nLinked evidence for t-inputs and D1.\n",
        encoding="utf-8",
    )
    _invoke(
        [
            "doc",
            "add",
            "-r",
            "grill-room",
            "--doc-id",
            "research/inputs",
            "--kind",
            "research",
            "--title",
            "Inputs research",
            "--file",
            str(doc_file),
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    _invoke(
        [
            "ticket",
            "add",
            "-r",
            "grill-room",
            "--id",
            "t-inputs",
            "--title",
            "Mandatory process inputs",
            "--type",
            "grilling",
            "--question",
            "Which fields are required given D1 and research/inputs?",
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )

    code, out, _ = _invoke(
        ["grill", "-r", "grill-room", "--ticket", "t-inputs"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0
    assert "Linked decisions (1):" in out
    assert "D1 (inputs): Task inputs stay separate from labels" in out
    assert detail_tail not in out  # truncated at 200 chars in default mode
    assert "Linked sections (1):" in out
    assert "research/inputs #0" in out
    assert "hit: D1 |" not in out  # deduplicated against linked_decisions

    # `--full` expands untruncated linked decision detail in text mode
    code, full_out, _ = _invoke(
        ["grill", "-r", "grill-room", "--ticket", "t-inputs", "--full"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and detail_tail in full_out

    # `--json --full` exposes linked_decisions array cleanly
    code, json_out, _ = _invoke(
        ["grill", "-r", "grill-room", "--ticket", "t-inputs", "--json", "--full"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    payload = json.loads(json_out)
    assert code == 0
    assert [dec["id"] for dec in payload["linked_decisions"]] == ["D1"]
    assert payload["linked_sections"][0]["doc_id"] == "research/inputs"
