"""In-process CLI tests exercising `wr.cli.app.main` against real temp WR_HOME dirs (zero mocks)."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from wr.cli.app import main as wr_main


def _invoke(
    argv: list[str],
    *,
    wr_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cwd: Path | None = None,
    stdin_text: str | None = None,
    wr_room: str | None = None,
) -> tuple[int, str, str]:
    """Run `wr_main(argv)` in-process with isolated `WR_HOME`, cwd, and optional stdin."""
    monkeypatch.setenv("WR_HOME", str(wr_home))
    if wr_room is None:
        monkeypatch.delenv("WR_ROOM", raising=False)
    else:
        monkeypatch.setenv("WR_ROOM", wr_room)
    monkeypatch.chdir(cwd or wr_home)
    if stdin_text is not None:
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin_text))

    try:
        code = wr_main(argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_inprocess_help_and_actionable_parser_errors(
    wr_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Test empty args, `--help`, unknown commands, missing required flags, and invalid choices."""
    code, out, _ = _invoke([], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and "Room & lifecycle:" in out

    code, out, _ = _invoke(["--help"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and len(out.splitlines()) <= 50

    code, _, err = _invoke(["resum"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 2 and "Did you mean 'resume'?" in err

    code, _, err = _invoke(["ticket", "add"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 2 and "Hint:" in err

    code, _, err = _invoke(
        ["ticket", "add", "--title", "x", "--type", "bad"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 2 and "Valid options:" in err

    code, _, err = _invoke(["list", "--bogus-flag"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 2 and "Check flag spelling" in err


def test_inprocess_full_cli_surface_human_and_json(
    wr_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Exercise every CLI command in both human text mode and `--json` mode end-to-end."""
    # Empty list
    code, out, _ = _invoke(["list"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and "No war rooms found" in out

    # Init (human + idempotent re-init + json)
    code, out, _ = _invoke(
        ["init", "alpha", "--destination", "Ship CLI"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "initialized" in out

    code, out, err = _invoke(["init", "alpha"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and "existing" in out and "Warning:" in err

    code, out, _ = _invoke(["init", "beta", "--json"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and json.loads(out)["room"]["slug"] == "beta"

    # Phase history empty -> set -> history (human + json)
    code, out, _ = _invoke(["phase", "history", "-r", "alpha"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and "No phase transitions" in out

    code, out, _ = _invoke(
        [
            "phase",
            "set",
            "-r",
            "alpha",
            "--phase",
            "build",
            "--goal",
            "Finish v1",
            "--note",
            "Ready",
            "--frontier",
            "- Ship CLI\n- Verify QA",
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "phase=build" in out

    code, out, _ = _invoke(["phase", "history", "-r", "alpha"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and "Finish v1" in out

    # Ready empty
    code, out, _ = _invoke(["ready", "-r", "alpha"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and "No unblocked open tickets" in out

    # Tickets: add (with blocks & discovered-from), ready, claim, close, human + json + error
    code, out, _ = _invoke(
        [
            "ticket",
            "add",
            "-r",
            "alpha",
            "--id",
            "t-grill",
            "--title",
            "Grill tokenizer",
            "--type",
            "grilling",
            "--question",
            "Use Porter stemming?",
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "t-grill" in out

    code, out, _ = _invoke(
        [
            "ticket",
            "add",
            "-r",
            "alpha",
            "--id",
            "t-impl",
            "--title",
            "Build parser",
            "--type",
            "impl",
            "--blocked-by",
            "t-grill",
            "--discovered-from",
            "t-grill",
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "t-impl" in out

    code, out, _ = _invoke(["ready", "-r", "alpha"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and "t-grill" in out and "t-impl" not in out

    code, out, _ = _invoke(
        ["ticket", "claim", "t-grill", "-r", "alpha", "--assignee", "caio"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "Claimed t-grill" in out

    # Double claim -> JSON error format & human error format
    code, _, err = _invoke(
        ["ticket", "claim", "t-grill", "-r", "alpha", "--json"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 1 and json.loads(err)["code"] == "conflict"

    code, _, err = _invoke(
        ["ticket", "claim", "t-grill", "-r", "alpha"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 1 and "Error:" in err and "Hint:" in err

    # Docs: add via --stdin, add via --file, update, search, read (full/outline/section/ticket/decision), links
    code, out, _ = _invoke(
        [
            "doc",
            "add",
            "-r",
            "alpha",
            "--doc-id",
            "research/porter",
            "--kind",
            "research",
            "--title",
            "Porter Research",
            "--stdin",
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
        stdin_text="## Stemming\nPorter stemming works well for [[t-grill]].\n\n### Bench\nSub-ms latency.\n",
    )
    assert code == 0 and "Added doc research/porter" in out

    design_src = wr_home / "spec.md"
    design_src.write_text("# v1 Spec\n\n## Core\nSQLModel tables.\n", encoding="utf-8")
    code, out, _ = _invoke(
        [
            "doc",
            "add",
            "-r",
            "alpha",
            "--doc-id",
            "design/v1",
            "--kind",
            "design",
            "--title",
            "v1 Spec",
            "--file",
            str(design_src),
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "design/v1" in out

    code, out, _ = _invoke(
        ["doc", "update", "-r", "alpha", "--doc-id", "research/porter", "--title", "Porter Research v2"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "Updated doc research/porter" in out

    # Search human + no hits + decision search
    code, out, _ = _invoke(
        ["search", "stemming", "-r", "alpha"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys
    )
    assert code == 0 and "research/porter" in out

    code, out, _ = _invoke(
        ["search", "zzzznonexistent", "-r", "alpha"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "No matches" in out

    # Decisions: decide, supersede, grill (human + json), read D#, search --kind decision
    code, out, _ = _invoke(
        [
            "decide",
            "-r",
            "alpha",
            "--summary",
            "Try unicode61",
            "--detail",
            "Initial",
            "--topic",
            "search",
            "--ticket",
            "t-grill",
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "Recorded D1" in out

    code, out, _ = _invoke(
        ["supersede", "D1", "-r", "alpha", "--replacement-summary", "Lock Porter tokenizer"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "Superseded D1 -> D2" in out

    code, out, _ = _invoke(
        ["search", "D2", "-r", "alpha", "--kind", "decision", "--json"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and json.loads(out)["hits"][0]["id"] == "D2"

    code, out, _ = _invoke(["grill", "-r", "alpha"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and "Target ticket: t-grill" in out

    # Read variants in human mode
    code, out, _ = _invoke(
        ["read", "research/porter", "-r", "alpha", "--outline"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys
    )
    assert code == 0 and "Stemming" in out

    code, out, _ = _invoke(
        ["read", "research/porter", "-r", "alpha", "--section", "Bench"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "Sub-ms latency." in out

    code, out, _ = _invoke(
        ["read", "research/porter", "-r", "alpha"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys
    )
    assert code == 0 and "Porter Research v2" in out

    code, out, _ = _invoke(["read", "D1", "-r", "alpha"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and "superseded by D2" in out

    code, out, _ = _invoke(["read", "t-grill", "-r", "alpha"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and "Assignee: caio" in out

    # Links human mode across doc & ticket
    code, out, _ = _invoke(["links", "t-grill", "-r", "alpha"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and "Links for ticket:t-grill" in out

    # Close ticket (first + idempotent)
    code, out, _ = _invoke(
        ["ticket", "close", "t-grill", "-r", "alpha", "--answer", "Locked Porter"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "Closed t-grill" in out

    code, out, _ = _invoke(
        ["ticket", "close", "t-grill", "-r", "alpha", "--answer", "Locked Porter"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "idempotent" in out

    # Artifacts: add, freeze, archive (blocked vs allowed)
    sample_art = wr_home / "diagram.txt"
    sample_art.write_text("diagram", encoding="utf-8")
    code, out, _ = _invoke(
        [
            "artifact",
            "add",
            "artifacts/diagram.txt",
            "-r",
            "alpha",
            "--kind",
            "artifact",
            "--file",
            str(sample_art),
            "--note",
            "Arch sketch",
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "Registered artifact" in out

    code, out, _ = _invoke(
        ["artifact", "freeze", "artifacts/diagram.txt", "-r", "alpha"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "Frozen artifact" in out

    code, out, _ = _invoke(
        ["artifact", "add", "prototypes/disposable", "-r", "alpha", "--kind", "prototype", "--note", "Temp"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0
    code, out, _ = _invoke(
        ["artifact", "archive", "prototypes/disposable", "-r", "alpha"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "Archived prototype" in out

    # Cleanse human output across dry-run, apply, and prune --trash
    orphan_dir = wr_home / ".war-rooms" / "alpha" / "prototypes" / "junk-orphan"
    orphan_dir.mkdir(parents=True)
    (orphan_dir / "junk.bin").write_bytes(b"1" * 2048)

    code, out, _ = _invoke(["cleanse", "-r", "alpha"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and "junk-orphan" in out

    code, out, _ = _invoke(
        ["cleanse", "-r", "alpha", "--apply"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys
    )
    assert code == 0 and "mode=apply" in out

    code, out, _ = _invoke(
        ["cleanse", "-r", "alpha", "--apply", "--prune-prototypes", "--trash"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "Pruned prototype paths" in out and "trash:" in out

    # Resume, list, backup, export (--design stdout, --design --out, --design --json, JSON --out)
    code, out, _ = _invoke(["resume", "-r", "alpha"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and "Room: alpha" in out and "Next ready:" in out

    code, out, _ = _invoke(["list"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and len(out.strip().splitlines()) == 2

    code, out, _ = _invoke(["backup", "-r", "alpha"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and "Backed up 'alpha'" in out

    code, out, _ = _invoke(
        ["export", "-r", "alpha", "--design"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys
    )
    assert code == 0 and "SQLModel tables." in out

    design_out = wr_home / "out-design.md"
    code, out, _ = _invoke(
        ["export", "-r", "alpha", "--design", "--out", str(design_out)],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "Exported 1 design doc" in out

    code, out, _ = _invoke(
        ["export", "-r", "alpha", "--design", "--json"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and json.loads(out)["doc_count"] == 1

    json_out = wr_home / "summary.json"
    code, out, _ = _invoke(
        ["export", "-r", "alpha", "--out", str(json_out)],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and json_out.is_file()

    # Global `--text` overrides `--json`
    code, out, _ = _invoke(
        ["list", "--json", "--text"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "phase=" in out

    # Doc input validation errors
    code, _, err = _invoke(
        ["doc", "add", "-r", "alpha", "--doc-id", "note/x", "--kind", "note", "--title", "X"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 2 and "--stdin" in err

    code, _, err = _invoke(
        [
            "doc",
            "add",
            "-r",
            "alpha",
            "--doc-id",
            "note/x",
            "--kind",
            "note",
            "--title",
            "X",
            "--stdin",
            "--file",
            str(design_src),
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 2 and "not both" in err

    code, _, err = _invoke(
        [
            "doc",
            "add",
            "-r",
            "alpha",
            "--doc-id",
            "note/x",
            "--kind",
            "note",
            "--title",
            "X",
            "--file",
            str(wr_home / "missing.md"),
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 1 and "not found" in err


def test_doc_add_and_update_extract_ticket_links_as_ticket_kind(
    wr_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`wr doc add` and `wr doc update` classify `[[ticket-id]]` and bare ticket IDs as `dst_kind='ticket'`."""
    assert _invoke(["init", "links-room"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)[0] == 0
    for ticket_id, title in (
        ("impl-01", "Build storage layer"),
        ("impl-02", "Wire link extractor"),
        ("impl-03", "Ship validation"),
    ):
        code, _, _ = _invoke(
            ["ticket", "add", "-r", "links-room", "--id", ticket_id, "--title", title, "--type", "impl"],
            wr_home=wr_home,
            monkeypatch=monkeypatch,
            capsys=capsys,
        )
        assert code == 0

    # `wr doc add` with both [[ticket-id]] wikilink and bare ticket ID
    code, _, _ = _invoke(
        [
            "doc",
            "add",
            "-r",
            "links-room",
            "--doc-id",
            "research/ticket-refs",
            "--kind",
            "research",
            "--title",
            "Ticket Refs",
            "--stdin",
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
        stdin_text="## Citations\nSee [[impl-01]] and bare impl-02 for implementation notes.\n",
    )
    assert code == 0

    code, out, _ = _invoke(
        ["links", "research/ticket-refs", "-r", "links-room", "--json"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0
    add_outbound = {(item["dst_kind"], item["dst_id"]) for item in json.loads(out)["outbound"]}
    assert ("ticket", "impl-01") in add_outbound
    assert ("ticket", "impl-02") in add_outbound
    assert ("doc", "impl-01") not in add_outbound

    # Inbound links from the cited ticket also reflect `dst_kind='ticket'`
    code, out, _ = _invoke(
        ["links", "impl-02", "-r", "links-room", "--json"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0
    inbound_impl_02 = json.loads(out)["inbound"]
    assert any(
        item["src_kind"] == "doc" and item["src_id"] == "research/ticket-refs" and item["dst_kind"] == "ticket"
        for item in inbound_impl_02
    )

    # `wr doc update` replaces links and classifies new [[ticket-id]] + bare ticket ID as `dst_kind='ticket'`
    code, _, _ = _invoke(
        ["doc", "update", "-r", "links-room", "--doc-id", "research/ticket-refs", "--stdin"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
        stdin_text="## Updated Citations\nNow tracking [[impl-02]] alongside impl-03.\n",
    )
    assert code == 0

    code, out, _ = _invoke(
        ["links", "research/ticket-refs", "-r", "links-room", "--json"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0
    updated_outbound = {(item["dst_kind"], item["dst_id"]) for item in json.loads(out)["outbound"]}
    assert updated_outbound == {("ticket", "impl-02"), ("ticket", "impl-03")}

    # Title-only `wr doc update` preserves `dst_kind='ticket'` links when rebuilding from existing body
    code, _, _ = _invoke(
        [
            "doc",
            "update",
            "-r",
            "links-room",
            "--doc-id",
            "research/ticket-refs",
            "--title",
            "Ticket Refs v2",
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0

    code, out, _ = _invoke(
        ["links", "research/ticket-refs", "-r", "links-room", "--json"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0
    title_only_outbound = {(item["dst_kind"], item["dst_id"]) for item in json.loads(out)["outbound"]}
    assert title_only_outbound == {("ticket", "impl-02"), ("ticket", "impl-03")}


def test_inprocess_fog_out_room_and_required_room_flag(
    wr_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Exercise fog/out/room CLI paths and mandatory `-r` on room-scoped commands."""
    _invoke(
        ["init", "scope-room", "--destination", "Dest v1", "--notes", "init notes"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    code, _, err = _invoke(["resume"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code != 0 and "-r" in err

    code, out, _ = _invoke(
        ["fog", "add", "-r", "scope-room", "Hook ordering unclear"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "F1" in out

    code, out, _ = _invoke(["fog", "list", "-r", "scope-room"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and "Hook ordering" in out

    _invoke(
        ["out", "add", "-r", "scope-room", "Company wiki", "--why", "Local only"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    code, out, _ = _invoke(["out", "list", "-r", "scope-room"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0 and "O1" in out and "Company wiki" in out

    _invoke(
        ["room", "destination", "-r", "scope-room", "Dest v2"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    code, out, _ = _invoke(
        ["room", "show", "-r", "scope-room"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "Dest v2" in out and "History" in out

    code, out, _ = _invoke(
        ["fog", "resolve", "F1", "-r", "scope-room", "--drop", "Not actionable"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0
    code, out, _ = _invoke(
        ["fog", "show", "F1", "-r", "scope-room"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "drop" in out.lower()

    code, _, err = _invoke(
        ["ticket", "add", "-r", "scope-room", "--title", "No mode", "--type", "task"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code != 0 and "mode" in err.lower()

    code, out, _ = _invoke(
        ["resume", "-r", "scope-room", "--json"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    payload = json.loads(out)
    assert payload["notes"] == "init notes"
    assert payload["out_of_scope_count"] == 1

    code, _, err = _invoke(
        [
            "ticket",
            "add",
            "-r",
            "scope-room",
            "--title",
            "Bad",
            "--type",
            "research",
            "--mode",
            "afk",
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code != 0 and "only valid for type `task`" in err


def test_inprocess_ticket_list_reopen_unclaim_and_doc_archive(
    wr_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Exercise wr ticket list, reopen, unclaim, and wr doc archive including refusal paths."""
    _invoke(["init", "verbs-room", "--destination", "Verbs"], wr_home=wr_home, monkeypatch=monkeypatch, capsys=capsys)

    _invoke(
        [
            "ticket",
            "add",
            "-r",
            "verbs-room",
            "--id",
            "gate",
            "--title",
            "Gate",
            "--type",
            "research",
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
            "verbs-room",
            "--id",
            "work",
            "--title",
            "Work",
            "--type",
            "impl",
            "--blocked-by",
            "gate",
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
            "verbs-room",
            "--id",
            "done",
            "--title",
            "Done",
            "--type",
            "impl",
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    _invoke(
        ["ticket", "close", "done", "-r", "verbs-room", "--answer", "Finished"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    _invoke(
        ["ticket", "claim", "work", "-r", "verbs-room", "--assignee", "agent-1"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )

    code, out, _ = _invoke(
        ["ticket", "list", "-r", "verbs-room"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0
    assert "gate | research" in out
    assert "work | impl" in out and "| gate |" in out
    assert "done |" not in out

    code, out, _ = _invoke(
        ["ticket", "list", "-r", "verbs-room", "--all", "--json"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    payload = json.loads(out)
    assert "tickets" in payload
    assert any(row["public_id"] == "done" for row in payload["tickets"])

    code, out, _ = _invoke(
        ["ticket", "reopen", "done", "-r", "verbs-room", "--reason", "Follow-up"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "Reopened done" in out

    code, _, err = _invoke(
        ["ticket", "reopen", "gate", "-r", "verbs-room", "--reason", "Nope"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 1 and "Hint:" in err and "Only closed" in err

    code, out, _ = _invoke(
        ["ticket", "unclaim", "work", "-r", "verbs-room", "--reason", "Stalled"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "Unclaimed work" in out

    code, _, err = _invoke(
        ["ticket", "unclaim", "gate", "-r", "verbs-room"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 1 and "in_progress" in err

    _invoke(
        [
            "doc",
            "add",
            "-r",
            "verbs-room",
            "--doc-id",
            "note/x",
            "--kind",
            "note",
            "--title",
            "Note",
            "--stdin",
        ],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
        stdin_text="## Body\nNote.\n",
    )
    code, out, _ = _invoke(
        ["doc", "archive", "-r", "verbs-room", "note/x"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "Archived doc note/x" in out
    code, out, _ = _invoke(
        ["doc", "archive", "-r", "verbs-room", "note/x"],
        wr_home=wr_home,
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0 and "idempotent" in out
