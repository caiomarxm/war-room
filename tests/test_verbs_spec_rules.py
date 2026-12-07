"""Spec-rule tests for D18–D21 ticket list, reopen, unclaim, and doc archive verbs (v2 CLI syntax)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from sqlmodel import Session

from tests.builders import build_doc, build_ticket
from tests.conftest import invoke_wr
from wr.commons.errors import ConflictError
from wr.commons.types import DecisionStatus, DocKind, DocStatus, TicketStatus, TicketType
from wr.modules.decisions.public import decision_service
from wr.modules.docs.public import doc_service
from wr.modules.out.public import out_service
from wr.modules.tickets.public import ticket_service

_FROZEN_ISO = "2026-03-15 12:00:00"
_FROZEN_DAY = "2026-03-15"
_LIST_ROW_RE = re.compile(
    r"^[^\s|]+ \| \w+ \| [\w-]+ \| \w+ \| [^|]+ \| [^|]+ \| .+$",
)


@pytest.fixture
def frozen_utc(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin lifecycle note timestamps so assertions do not depend on the run date."""

    def _frozen_now() -> str:
        return _FROZEN_ISO

    for target in (
        "wr.commons.types.utc_now_iso",
        "wr.modules.tickets.core.ticket_service.utc_now_iso",
        "wr.modules.docs.core.doc_service.utc_now_iso",
        "wr.modules.decisions.core.decision_service.utc_now_iso",
        "wr.modules.out.core.out_service.utc_now_iso",
    ):
        monkeypatch.setattr(target, _frozen_now)


def test_d18_ticket_list_status_all_archived_columns_and_json_cap(wr_home: Path) -> None:
    """D18: --status filter, --all includes archived, seven columns, JSON tickets cap trimming."""
    assert invoke_wr(["room", "init", "list-spec", "--destination", "List spec"], wr_home=wr_home).exit_code == 0

    for idx in range(45):
        assert (
            invoke_wr(
                [
                    "ticket",
                    "add",
                    f"bulk-{idx:02d}",
                    "--phase",
                    "explore",
                    "--force",
                    "-r",
                    "list-spec",
                    "--title",
                    f"Bulk listing ticket number {idx:02d} with extra padding for JSON caps",
                    "--type",
                    "research",
                ],
                wr_home=wr_home,
            ).exit_code
            == 0
        )

    assert (
        invoke_wr(
            ["ticket", "add", "gate", "--phase", "explore", "-r", "list-spec", "--title", "Gate", "--type", "research"],
            wr_home=wr_home,
        ).exit_code
        == 0
    )
    assert (
        invoke_wr(
            [
                "ticket",
                "add",
                "scoped",
                "--phase",
                "explore",
                "-r",
                "list-spec",
                "--title",
                "Scoped impl",
                "--type",
                "impl",
                "--blocked-by",
                "gate",
            ],
            wr_home=wr_home,
        ).exit_code
        == 0
    )
    assert (
        invoke_wr(
            [
                "ticket",
                "add",
                "task-hitl",
                "--phase",
                "explore",
                "-r",
                "list-spec",
                "--title",
                "Task row",
                "--type",
                "task",
                "--mode",
                "hitl",
            ],
            wr_home=wr_home,
        ).exit_code
        == 0
    )
    invoke_wr(["ticket", "claim", "task-hitl", "-r", "list-spec", "--assignee", "caio"], wr_home=wr_home)
    invoke_wr(
        ["ticket", "add", "old-done", "--phase", "explore", "-r", "list-spec", "--title", "Done", "--type", "impl"],
        wr_home=wr_home,
    )
    invoke_wr(["ticket", "close", "old-done", "-r", "list-spec", "--answer", "Shipped"], wr_home=wr_home)

    res = invoke_wr(["ticket", "list", "-r", "list-spec", "--status", "closed"], wr_home=wr_home)
    assert res.exit_code == 0
    assert "old-done | impl" in res.stdout and "bulk-00" not in res.stdout

    invoke_wr(
        [
            "ticket",
            "add",
            "archived-one",
            "--phase",
            "explore",
            "-r",
            "list-spec",
            "--title",
            "Archived",
            "--type",
            "research",
        ],
        wr_home=wr_home,
    )
    invoke_wr(["ticket", "close", "archived-one", "-r", "list-spec", "--answer", "Done"], wr_home=wr_home)

    res = invoke_wr(["room", "cleanse", "-r", "list-spec", "--apply"], wr_home=wr_home)
    assert res.exit_code == 0

    expected_active_count = 48  # 45 bulk + gate + scoped + task-hitl (open or in_progress)

    res_def = invoke_wr(["ticket", "list", "-r", "list-spec"], wr_home=wr_home)
    assert res_def.exit_code == 0
    assert "archived-one |" not in res_def.stdout
    assert len([line for line in res_def.stdout.splitlines() if line.strip()]) == expected_active_count

    res_all = invoke_wr(["ticket", "list", "-r", "list-spec", "--all"], wr_home=wr_home)
    assert res_all.exit_code == 0
    archived_row = next(line for line in res_all.stdout.splitlines() if line.startswith("archived-one |"))
    assert archived_row.endswith("| Archived")
    assert " | archived | " in archived_row
    assert len([line for line in res_all.stdout.splitlines() if line.strip()]) > expected_active_count

    res_arch = invoke_wr(["ticket", "list", "-r", "list-spec", "--status", "archived"], wr_home=wr_home)
    assert res_arch.exit_code == 0
    assert "archived-one | research" in res_arch.stdout
    assert "bulk-00 |" not in res_arch.stdout

    claimed_row = next(line for line in res_def.stdout.splitlines() if line.startswith("task-hitl |"))
    assert claimed_row == "task-hitl | task | hitl | in_progress | caio | - | Task row"
    scoped_row = next(line for line in res_def.stdout.splitlines() if line.startswith("scoped |"))
    assert scoped_row == "scoped | impl | afk | open | - | gate | Scoped impl"
    for line in res_def.stdout.splitlines():
        if line.startswith("bulk-"):
            assert _LIST_ROW_RE.match(line)

    res_json = invoke_wr(["ticket", "list", "-r", "list-spec", "--json"], wr_home=wr_home)
    payload = json.loads(res_json.stdout)
    assert payload.get("truncated") is True
    assert "next_cmd" in payload
    capped_count = len(payload["tickets"])
    assert capped_count < expected_active_count

    res_full = invoke_wr(["ticket", "list", "-r", "list-spec", "--json", "--full"], wr_home=wr_home)
    full_payload = json.loads(res_full.stdout)
    assert full_payload.get("truncated") is not True
    assert len(full_payload["tickets"]) == expected_active_count
    assert capped_count < len(full_payload["tickets"])


def test_d19_reopen_refuses_in_progress_via_cli(wr_home: Path) -> None:
    """D19: `wr ticket reopen` refuses in_progress tickets."""
    invoke_wr(["room", "init", "reopen-spec", "--destination", "Reopen"], wr_home=wr_home)
    invoke_wr(
        ["ticket", "add", "live", "--phase", "explore", "-r", "reopen-spec", "--title", "Live", "--type", "impl"],
        wr_home=wr_home,
    )
    invoke_wr(["ticket", "claim", "live", "-r", "reopen-spec", "--assignee", "agent-a"], wr_home=wr_home)
    res = invoke_wr(["ticket", "reopen", "live", "-r", "reopen-spec", "--reason", "Nope"], wr_home=wr_home)
    assert res.exit_code == 1 and "Only closed" in res.stderr


def test_d19_reopen_answer_claimed_at_and_linked_records(
    db_session: Session,
    frozen_utc: None,
) -> None:
    """D19: reopen note format, answer preserved, claimed_at cleared, in_progress refusal, decide/out untouched."""
    ticket = build_ticket(
        db_session,
        public_id="reopen-me",
        title="Reopen me",
        ticket_type=TicketType.IMPL,
    )
    claimed = ticket_service.claim_ticket(db_session, public_id=ticket.public_id, assignee="agent-1")
    assert claimed.claimed_at == _FROZEN_ISO

    closed = ticket_service.close_ticket(
        db_session,
        public_id=ticket.public_id,
        answer="Original shipped answer",
        decide_summary="Keep WAL mode",
    )
    assert closed.decision is not None
    decision_id = closed.decision.decision_id
    before_decision = decision_service.get_decision_by_id(db_session, decision_id)
    assert before_decision is not None

    mid = ticket_service.require_ticket_by_public_id(db_session, ticket.public_id)
    assert mid.claimed_at == _FROZEN_ISO

    reopened = ticket_service.reopen_ticket(db_session, public_id=ticket.public_id, reason="Need follow-up")
    assert reopened.answer == f"Original shipped answer\nReopened {_FROZEN_DAY}: Need follow-up"
    after = ticket_service.require_ticket_by_public_id(db_session, ticket.public_id)
    assert after.claimed_at is None
    assert after.assignee is None
    assert after.closed_at is None
    assert after.status == TicketStatus.OPEN

    decision = decision_service.get_decision_by_id(db_session, decision_id)
    assert decision is not None
    assert decision.status == DecisionStatus.ACTIVE
    assert decision.source_ticket_id == after.id
    assert decision.summary == before_decision.summary
    assert decision.detail == before_decision.detail

    in_prog = build_ticket(db_session, public_id="live", title="Live", ticket_type=TicketType.IMPL)
    ticket_service.claim_ticket(db_session, public_id=in_prog.public_id, assignee="agent-2")
    with pytest.raises(ConflictError):
        ticket_service.reopen_ticket(db_session, public_id=in_prog.public_id, reason="Nope")

    out_ticket = build_ticket(db_session, public_id="out-ticket", title="Out scope", ticket_type=TicketType.RESEARCH)
    out_closed = ticket_service.close_ticket(
        db_session,
        public_id=out_ticket.public_id,
        answer="Not pursuing",
        out_why="Out of product scope",
    )
    assert out_closed.out_entry_id is not None
    out_before = out_service.list_out(db_session)
    out_entry = next(item for item in out_before.entries if item.id == out_closed.out_entry_id)
    ticket_service.reopen_ticket(db_session, public_id=out_ticket.public_id, reason="Reconsider")
    out_after = out_service.list_out(db_session)
    out_after_entry = next(item for item in out_after.entries if item.id == out_closed.out_entry_id)
    assert out_after_entry == out_entry


def test_d20_unclaim_note_claimed_at_and_no_reason(
    db_session: Session,
    frozen_utc: None,
) -> None:
    """D20: exact unclaim note, claimed_at cleared, optional reason, any assignee may unclaim."""
    ticket = build_ticket(db_session, public_id="drop-me", title="Drop claim", ticket_type=TicketType.IMPL)
    ticket_service.claim_ticket(db_session, public_id=ticket.public_id, assignee="owner-a")
    in_progress = ticket_service.require_ticket_by_public_id(db_session, ticket.public_id)
    assert in_progress.claimed_at == _FROZEN_ISO
    assert in_progress.answer == ""

    bare = ticket_service.unclaim_ticket(db_session, public_id=ticket.public_id)
    assert bare.answer == ""
    reopened_open = ticket_service.require_ticket_by_public_id(db_session, ticket.public_id)
    assert reopened_open.claimed_at is None
    assert reopened_open.status == TicketStatus.OPEN

    ticket_service.claim_ticket(db_session, public_id=ticket.public_id, assignee="owner-b")
    with_note = ticket_service.unclaim_ticket(db_session, public_id=ticket.public_id, reason="Stalled agent")
    assert with_note.answer == f"Unclaimed {_FROZEN_DAY}: Stalled agent"


def test_d20_unclaim_succeeds_under_different_cli_user(wr_home: Path) -> None:
    """D20: unclaim clears assignee even when a different USER invokes the CLI (no ownership check)."""
    invoke_wr(["room", "init", "unclaim-spec", "--destination", "Unclaim"], wr_home=wr_home)
    invoke_wr(
        ["ticket", "add", "held", "--phase", "explore", "-r", "unclaim-spec", "--title", "Held", "--type", "impl"],
        wr_home=wr_home,
    )
    invoke_wr(["ticket", "claim", "held", "-r", "unclaim-spec", "--assignee", "owner-a"], wr_home=wr_home)

    res = invoke_wr(["ticket", "unclaim", "held", "-r", "unclaim-spec"], wr_home=wr_home, extra_env={"USER": "owner-b"})
    assert res.exit_code == 0 and "Unclaimed held" in res.stdout

    res_read = invoke_wr(["read", "held", "-r", "unclaim-spec", "--json"], wr_home=wr_home)
    assert res_read.exit_code == 0
    ticket_payload = json.loads(res_read.stdout)["ticket"]
    assert ticket_payload["status"] == "open"
    assert ticket_payload.get("assignee") is None
    assert ticket_payload.get("claimed_at") is None


def test_d21_design_archive_search_export_and_read(wr_home: Path) -> None:
    """D21: archive design doc; hidden from search/export; still readable."""
    assert invoke_wr(["room", "init", "doc-spec", "--destination", "Doc spec"], wr_home=wr_home).exit_code == 0
    unique = "zeta-archive-marker-token"
    assert (
        invoke_wr(
            ["doc", "add", "design/v2", "-r", "doc-spec", "--kind", "design", "--title", "Design v2", "--stdin"],
            wr_home=wr_home,
            input_text=f"## Architecture\n{unique}\n",
        ).exit_code
        == 0
    )

    res = invoke_wr(["search", unique, "-r", "doc-spec", "--kind", "doc"], wr_home=wr_home)
    assert res.exit_code == 0 and "design/v2" in res.stdout

    res = invoke_wr(["room", "export", "-r", "doc-spec", "--design"], wr_home=wr_home)
    assert res.exit_code == 0 and unique in res.stdout

    res = invoke_wr(["doc", "archive", "-r", "doc-spec", "design/v2"], wr_home=wr_home)
    assert res.exit_code == 0 and "Archived doc design/v2" in res.stdout

    res = invoke_wr(["search", unique, "-r", "doc-spec", "--kind", "doc"], wr_home=wr_home)
    assert res.exit_code == 0 and "design/v2" not in res.stdout

    res = invoke_wr(["room", "export", "-r", "doc-spec", "--design"], wr_home=wr_home)
    assert res.exit_code != 0 and "No active design documents" in res.stderr

    res = invoke_wr(["read", "design/v2", "-r", "doc-spec"], wr_home=wr_home)
    assert res.exit_code == 0 and unique in res.stdout


def test_d21_design_archive_service_path(db_session: Session) -> None:
    """D21 (service): archived design doc excluded from active design listing."""
    build_doc(
        db_session,
        doc_id="design/active",
        kind=DocKind.DESIGN,
        title="Active design",
        body="## Body\nActive.\n",
    )
    build_doc(
        db_session,
        doc_id="design/retired",
        kind=DocKind.DESIGN,
        title="Retired design",
        body="## Body\nRetired.\n",
    )
    archived = doc_service.archive_doc(db_session, "design/retired")
    assert archived.status == DocStatus.ARCHIVED
    active = doc_service.list_active_design_docs(db_session)
    assert [doc.doc_id for doc in active] == ["design/active"]
