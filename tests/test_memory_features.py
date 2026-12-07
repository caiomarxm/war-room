"""Resume summaries, footers, length limits, folding, duplicate checks and ticket placement (D7-D11, D39)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlmodel import Session

from tests.builders import build_ticket
from tests.conftest import invoke_wr
from wr.commons.errors import ConflictError, ValidationError
from wr.commons.formatting import render_json_payload
from wr.commons.types import TicketStatus, TicketType, UntilKind
from wr.database.engine import create_war_room_engine, ensure_database_ready
from wr.modules.decisions.public import DecisionCreateInput, decision_service
from wr.modules.fog.public import fog_service
from wr.modules.rooms.public import room_service
from wr.modules.tickets.public import TicketCreateInput, ticket_service


def test_resume_lists_ready_tickets_and_counts_the_rest(db_session: Session) -> None:
    """D7: only ready tickets get lines; in-progress, blocked and deferred are counts."""
    build_ticket(db_session, public_id="blocker", title="Pick storage engine")
    build_ticket(db_session, public_id="waits", title="Write migration plan", blocked_by=["blocker"])
    build_ticket(db_session, public_id="busy", title="Benchmark WAL mode")
    ticket_service.claim_ticket(db_session, public_id="busy", assignee="agent")
    room_service.plan_phase(db_session, slug="build")
    build_ticket(db_session, public_id="later", title="Ship the CLI", until="build")

    pack = room_service.build_resume_pack(db_session)

    assert [stub.public_id for stub in pack.ready_tickets] == ["blocker"]
    assert (pack.ready_total, pack.in_progress_count, pack.blocked_count, pack.deferred_ticket_count) == (1, 1, 1, 1)


def test_ticket_add_needs_phase_or_until(db_session: Session) -> None:
    """D39: no silent default phase; current phase opens it, a later phase defers it."""
    room_service.plan_phase(db_session, slug="build")

    def add(public_id: str, **placement: str) -> TicketStatus:
        payload = TicketCreateInput(title=public_id, ticket_type=TicketType.RESEARCH, public_id=public_id, force=True)
        return ticket_service.add_ticket(db_session, payload.model_copy(update=placement)).status

    with pytest.raises(ValidationError, match="Pick where") as missing:
        add("none")
    assert "--blocked-by" in (missing.value.hint or "")
    with pytest.raises(ValidationError, match="not both"):
        add("both", phase="explore", until="build")

    assert add("now", phase="explore") == TicketStatus.OPEN
    assert add("next", phase="build") == TicketStatus.DEFERRED
    assert ticket_service.require_ticket_by_public_id(db_session, "next").until_kind == UntilKind.PHASE


def test_long_question_and_summary_are_rejected_whole(db_session: Session) -> None:
    """D9: over-limit text is refused with a pointer to docs, never truncated."""
    with pytest.raises(ValidationError, match="limit is 800") as err:
        build_ticket(db_session, public_id="long", question="x" * 801)
    assert "doc" in (err.value.hint or "")
    assert ticket_service.get_ticket_by_public_id(db_session, "long") is None

    with pytest.raises(ValidationError, match="limit is 300"):
        decision_service.record_decision(
            db_session, DecisionCreateInput(summary="y" * 301, topic="storage", new_topic=True)
        )
    assert decision_service.count_active_decisions(db_session) == 0


def test_near_duplicates_need_force(db_session: Session) -> None:
    """D11: a close match to an active ticket or open fog stops creation until --force."""
    build_ticket(db_session, public_id="monitors", title="Plan orchestration monitors for v2")
    with pytest.raises(ConflictError, match="monitors"):
        build_ticket(db_session, public_id="dup", title="Plan v2 orchestration monitors", force=False)
    build_ticket(db_session, public_id="other", title="Rotate the API keys", force=False)
    build_ticket(db_session, public_id="dup", title="Plan v2 orchestration monitors", force=True)

    fog_service.add_fog(db_session, text="Which hook fires first on session start?")
    with pytest.raises(ConflictError, match="F1"):
        fog_service.add_fog(db_session, text="Which hook fires first at session start?")
    assert fog_service.add_fog(db_session, text="Which hook fires first at session start?", force=True).id == "F2"


def test_phase_change_folds_closed_work_out_of_search_and_resume(db_session: Session) -> None:
    """D10: closed tickets / resolved fog fold per phase at a phase change; --history and reopen bring them back."""
    build_ticket(db_session, public_id="probe", title="Probe zephyr latency")
    ticket_service.close_ticket(db_session, public_id="probe", answer="Fine")
    fog_service.add_fog(db_session, text="Is zephyr cached?")
    fog_service.resolve_fog(db_session, fog_id="F1", drop_why="Answered")

    before = room_service.search_knowledge(db_session, query="zephyr", limit=10)
    assert {hit.id for hit in before.hits} == {"probe", "F1"}
    assert [done.current for done in room_service.build_resume_pack(db_session).done_by_phase] == [True]

    result = room_service.set_phase(db_session, phase="build", new_phase=True)
    assert (result.folded_tickets, result.folded_fog) == (1, 1)

    after = room_service.search_knowledge(db_session, query="zephyr", limit=10)
    assert after.hits == []
    assert [(g.phase, g.tickets, g.fog) for g in after.folded] == [("explore", 1, 1)]
    history = room_service.search_knowledge(db_session, query="zephyr", history=True, limit=10)
    assert {hit.id for hit in history.hits} == {"probe", "F1"}
    done = room_service.build_resume_pack(db_session).done_by_phase
    assert [(d.phase, d.tickets, d.fog, d.current) for d in done] == [("explore", 1, 1, False)]

    ticket_service.reopen_ticket(db_session, public_id="probe")
    reopened = room_service.search_knowledge(db_session, query="zephyr", limit=10)
    assert [hit.id for hit in reopened.hits] == ["probe"]


def test_migration_folds_existing_history_by_close_time(tmp_path: Path) -> None:
    """D10 upgrade: items closed before the current phase began fold into the phase they were closed in."""
    engine = create_war_room_engine(tmp_path / "warroom.db")
    ensure_database_ready(engine)
    with Session(engine) as session:
        room_service.ensure_room_in_session(session, slug="old-room")
        session.execute(
            text(
                "INSERT INTO phase_history (phase, goal, note, set_at) VALUES "
                "('design', '', '', '2026-01-02 00:00:00'), ('build', '', '', '2026-01-03 00:00:00')"
            )
        )
        session.execute(
            text(
                "INSERT INTO tickets (public_id, title, ticket_type, status, question, answer, closed_at) VALUES "
                "('t-explore', 'a', 'research', 'closed', '', '', '2026-01-01 12:00:00'), "
                "('t-design', 'b', 'research', 'closed', '', '', '2026-01-02 12:00:00'), "
                "('t-build', 'c', 'research', 'closed', '', '', '2026-01-03 12:00:00')"
            )
        )
        session.execute(text("UPDATE meta SET value = '3' WHERE key = 'schema_version'"))
        session.commit()

    ensure_database_ready(engine)
    with Session(engine) as session:
        rows = session.execute(text("SELECT public_id, folded_phase FROM tickets ORDER BY id")).all()
    engine.dispose()
    assert [tuple(row) for row in rows] == [("t-explore", "explore"), ("t-design", "design"), ("t-build", None)]


def test_cut_output_names_hidden_counts_and_command(wr_home: Path) -> None:
    """D8: text and JSON both say how many items were cut and how to see them."""
    assert invoke_wr(["room", "init", "cuts", "--destination", "Footers"], wr_home=wr_home).exit_code == 0
    for idx in range(7):
        args = ["fog", "add", f"Distinct question {idx} about topic-{idx}", "--force", "-r", "cuts"]
        assert invoke_wr(args, wr_home=wr_home).exit_code == 0

    search = invoke_wr(["search", "question", "--limit", "2", "-r", "cuts"], wr_home=wr_home).stdout
    assert '... 5 more hidden: `wr search "question" -r cuts --limit 7`' in search
    resume = invoke_wr(["resume", "-r", "cuts"], wr_home=wr_home).stdout
    assert "... 3 more hidden: `wr fog list -r cuts`" in resume

    trimmed = json.loads(render_json_payload({"items": [{"text": "x" * 200} for _ in range(40)]}, command_key="ready"))
    assert trimmed["truncated"] is True
    assert trimmed["hidden"]["items"] == 40 - len(trimmed["items"])
