"""Vertical module service tests against real `:memory:` SQLModel SQLite engines (zero mocks)."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlmodel import Session

from tests.builders import build_artifact, build_decision, build_doc, build_ticket
from wr.commons.errors import (
    ConflictError,
    NotFoundError,
    ProtectedEntityError,
    ValidationError,
)
from wr.commons.types import (
    ArtifactKind,
    ArtifactStatus,
    DocKind,
    DocStatus,
    EntityKind,
    ExecutionMode,
    FogResolutionKind,
    TicketStatus,
    TicketType,
)
from wr.database.meta_repository import meta_repository
from wr.modules.artifacts.public import ArtifactCreateInput, artifact_service
from wr.modules.decisions.public import DecisionReadResult, decision_service
from wr.modules.docs.public import DocFullResult, DocOutlineResult, DocSectionResult, doc_service
from wr.modules.fog.public import fog_service
from wr.modules.out.public import out_service
from wr.modules.rooms.public import cleanse_service, room_service
from wr.modules.tickets.public import TicketReadResult, ticket_service
from wr.settings import WarRoomSettings


def test_ticket_lifecycle_edges_ready_priority_and_idempotency(db_session: Session) -> None:
    """Verify ticket creation, dependency blocking, priority ordering, atomic claim, and idempotent close."""
    task = build_ticket(
        db_session,
        title="Task scope",
        ticket_type=TicketType.TASK,
        execution_mode=ExecutionMode.AFK,  # type: ignore[call-arg]
    )
    research = build_ticket(db_session, title="Research WAL", ticket_type=TicketType.RESEARCH)
    proto = build_ticket(db_session, title="Build bench", ticket_type=TicketType.PROTOTYPE)
    impl_open = build_ticket(db_session, title="Implement parser", ticket_type=TicketType.IMPL)
    grill = build_ticket(db_session, title="Grill schema", ticket_type=TicketType.GRILLING)
    blocked_impl = build_ticket(
        db_session,
        public_id="impl-blocked",
        title="Ship feature",
        ticket_type=TicketType.IMPL,
        blocked_by=[research.public_id],
        discovered_from=task.public_id,
    )
    db_session.commit()

    ready = ticket_service.find_unblocked_ready_tickets(db_session)
    ready_ids = [t.public_id for t in ready.tickets]
    assert blocked_impl.public_id not in ready_ids
    assert ready_ids == [
        grill.public_id,
        impl_open.public_id,
        proto.public_id,
        research.public_id,
        task.public_id,
    ]

    claimed = ticket_service.claim_ticket(db_session, public_id=research.public_id, assignee="agent-1")
    assert claimed.status == TicketStatus.IN_PROGRESS
    assert claimed.assignee == "agent-1"

    with pytest.raises(ConflictError):
        ticket_service.claim_ticket(db_session, public_id=research.public_id, assignee="agent-2")

    with pytest.raises(NotFoundError):
        ticket_service.claim_ticket(db_session, public_id="does-not-exist", assignee="agent-1")

    closed = ticket_service.close_ticket(db_session, public_id=research.public_id, answer="WAL verified")
    assert closed.status == TicketStatus.CLOSED
    assert closed.idempotent is False

    reclosed = ticket_service.close_ticket(db_session, public_id=research.public_id, answer="WAL verified")
    assert reclosed.idempotent is True

    with pytest.raises(ConflictError):
        ticket_service.close_ticket(db_session, public_id=research.public_id, answer="Different answer")

    ready_after = ticket_service.find_unblocked_ready_tickets(db_session)
    assert blocked_impl.public_id in [t.public_id for t in ready_after.tickets]


def test_ticket_list_reopen_unclaim_and_doc_archive(db_session: Session) -> None:
    """Verify ticket list filters, reopen/unclaim rules, and idempotent doc archive."""
    blocker = build_ticket(db_session, public_id="blocker", title="Blocker", ticket_type=TicketType.RESEARCH)
    blocked = build_ticket(
        db_session,
        public_id="blocked-impl",
        title="Blocked work",
        ticket_type=TicketType.IMPL,
        blocked_by=[blocker.public_id],
    )
    closed = build_ticket(db_session, public_id="done", title="Finished", ticket_type=TicketType.IMPL)
    ticket_service.close_ticket(db_session, public_id=closed.public_id, answer="Shipped")
    claimed = build_ticket(db_session, public_id="busy", title="Busy", ticket_type=TicketType.IMPL)
    ticket_service.claim_ticket(db_session, public_id=claimed.public_id, assignee="agent-1")
    build_doc(db_session, doc_id="note/old", kind=DocKind.NOTE, title="Old Note", body="## Body\nOld.\n")
    db_session.commit()

    active = ticket_service.list_tickets(db_session)
    active_ids = {item.public_id for item in active.tickets}
    assert active_ids == {blocker.public_id, blocked.public_id, claimed.public_id}
    blocked_row = next(item for item in active.tickets if item.public_id == blocked.public_id)
    assert blocked_row.blocked_by == [blocker.public_id]

    all_tickets = ticket_service.list_tickets(db_session, include_all_statuses=True)
    assert {item.public_id for item in all_tickets.tickets} >= {closed.public_id, blocker.public_id}

    impl_only = ticket_service.list_tickets(db_session, type_filters=[TicketType.IMPL])
    assert {item.public_id for item in impl_only.tickets} == {blocked.public_id, claimed.public_id}

    reopened = ticket_service.reopen_ticket(db_session, public_id=closed.public_id, reason="More work")
    assert reopened.status == TicketStatus.OPEN
    full = ticket_service.require_ticket_by_public_id(db_session, closed.public_id)
    assert full.assignee is None and full.closed_at is None
    assert "Reopened" in full.answer and "More work" in full.answer

    with pytest.raises(ConflictError):
        ticket_service.reopen_ticket(db_session, public_id=blocker.public_id, reason="Nope")
    ticket_service.close_ticket(db_session, public_id=closed.public_id, answer=full.answer)
    ticket_service.mark_ticket_archived(db_session, public_id=closed.public_id)
    with pytest.raises(ConflictError):
        ticket_service.reopen_ticket(db_session, public_id=closed.public_id, reason="Nope")

    with pytest.raises(ConflictError):
        ticket_service.unclaim_ticket(db_session, public_id=blocker.public_id)
    unclaimed = ticket_service.unclaim_ticket(db_session, public_id=claimed.public_id, reason="Stalled")
    assert unclaimed.status == TicketStatus.OPEN
    open_busy = ticket_service.require_ticket_by_public_id(db_session, claimed.public_id)
    assert open_busy.assignee is None and "Unclaimed" in open_busy.answer

    with pytest.raises(ConflictError):
        ticket_service.unclaim_ticket(db_session, public_id=claimed.public_id)

    archived = doc_service.archive_doc(db_session, "note/old")
    assert archived.status == DocStatus.ARCHIVED and archived.idempotent is False
    again = doc_service.archive_doc(db_session, "note/old")
    assert again.idempotent is True


def test_decisions_supersede_and_grill_pack(db_session: Session) -> None:
    """Verify monotonic D# IDs, supersede chains, and grill pack assembly."""
    build_ticket(
        db_session,
        public_id="q1-tokenizer",
        title="Pick FTS5 tokenizer",
        ticket_type=TicketType.GRILLING,
        question="Which SQLite tokenizer should wr use for Porter stemming?",
    )
    build_doc(
        db_session,
        doc_id="research/tokenizer",
        kind=DocKind.RESEARCH,
        title="Tokenizer Notes",
        body="## Porter Benchmark\nPorter tokenizer benchmark confirms fast stemming for [[q1-tokenizer]].\n",
    )
    d1 = build_decision(db_session, summary="Use unicode61", topic="tokenizer", ticket_public_id="q1-tokenizer")
    d2 = build_decision(db_session, summary="Keep runtime deps small", topic="packaging")
    assert d1.id == "D1"
    assert d2.id == "D2"

    sup1 = decision_service.mark_decision_superseded(
        db_session,
        old_decision_id="D1",
        replacement_summary="Use Porter tokenizer for FTS5",
    )
    assert sup1.replaced_by_id == "D3"
    assert sup1.created_new_decision is True

    d4 = build_decision(db_session, summary="Use sqlmodel + pydantic only", topic="packaging")
    assert d4.id == "D4"
    sup2 = decision_service.mark_decision_superseded(db_session, old_decision_id="D2", by_decision_id="D4")
    assert sup2.replaced_by_id == "D4"
    assert sup2.created_new_decision is False

    assert meta_repository.get_value(db_session, "last_decision_id") == "4"

    with pytest.raises(NotFoundError):
        decision_service.mark_decision_superseded(db_session, old_decision_id="D999", replacement_summary="Nope")
    with pytest.raises(ValidationError):
        decision_service.mark_decision_superseded(db_session, old_decision_id="D3")

    pack = decision_service.build_grill_pack(db_session, ticket_public_id="q1-tokenizer")
    assert pack.target_ticket is not None
    assert pack.target_ticket.public_id == "q1-tokenizer"
    active_ids = {dec.id for dec in pack.active_decisions}
    assert active_ids == {"D3", "D4"}
    assert any(hit.id == "research/tokenizer" for hit in pack.search_hits)
    assert any(sec.doc_id == "research/tokenizer" for sec in pack.linked_sections)


def test_docs_fts5_search_boost_update_read_and_links(db_session: Session) -> None:
    """Verify FTS5 Porter stemming, ID/path boost, clean doc update without stale FTS, read, and links."""
    build_decision(db_session, summary="Use FTS5 Porter", topic="search")
    build_doc(
        db_session,
        doc_id="research/07-fts5-bench",
        kind=DocKind.RESEARCH,
        title="FTS5 Benchmark",
        body=(
            "# Ignored H1\n\n"
            "## Methodology\nBenchmarked unicorn-token query latency.\n\n"
            "### Latency results\nLinks to [Design](design/v1) and [[D1]].\n"
        ),
    )
    build_doc(
        db_session,
        doc_id="design/v1",
        kind=DocKind.DESIGN,
        title="v1 Design",
        body="## Architecture\nVertical slices with SQLModel.\n",
    )
    db_session.commit()

    # Stemmed search ("benchmarking" -> "benchmark")
    stemmed = room_service.search_knowledge(db_session, query="benchmarking", limit=5)
    assert any(hit.id == "research/07-fts5-bench" for hit in stemmed.hits)

    # ID/path boost ranks exact/suffix doc #1
    boosted = room_service.search_knowledge(db_session, query="07-fts5-bench", limit=5)
    assert boosted.hits[0].id == "research/07-fts5-bench"

    # Kind filter excludes research
    design_only = room_service.search_knowledge(db_session, query="benchmark", kind="design", limit=5)
    assert all(hit.doc_kind == DocKind.DESIGN for hit in design_only.hits)

    # Common kind word ("design") must not overpower strong FTS5 BM25 body matches,
    # and trailing 'm'/'d' characters (e.g. "room") must not be stripped by .md suffix handling.
    build_doc(
        db_session,
        doc_id="note/room-layout",
        kind=DocKind.NOTE,
        title="Room Layout",
        body="## Storage\nThe room layout uses a single design database file.\n",
    )
    db_session.commit()
    room_hits = room_service.search_knowledge(db_session, query="room", limit=5)
    assert any(hit.id == "note/room-layout" for hit in room_hits.hits)
    design_word_hits = room_service.search_knowledge(db_session, query="design database", limit=5)
    assert design_word_hits.hits[0].id == "note/room-layout"

    # Read variants across docs, decisions, and tickets
    outline = room_service.read_entity(db_session, target="research/07-fts5-bench", outline=True)
    assert isinstance(outline, DocOutlineResult)
    assert [sec.heading for sec in outline.sections] == ["Methodology", "Latency results"]

    section = room_service.read_entity(db_session, target="research/07-fts5-bench", section="Latency results")
    assert isinstance(section, DocSectionResult)
    assert section.section.level == 3

    full_doc = room_service.read_entity(db_session, target="research/07-fts5-bench")
    assert isinstance(full_doc, DocFullResult)

    dec_read = room_service.read_entity(db_session, target="D1")
    assert isinstance(dec_read, DecisionReadResult)

    t1 = build_ticket(db_session, public_id="t-read", title="Readable ticket")
    ticket_read = room_service.read_entity(db_session, target=t1.public_id)
    assert isinstance(ticket_read, TicketReadResult)

    # Ticket prose citing bare ticket IDs and decision prose citing [[ticket-id]] store dst_kind='ticket'
    t2 = build_ticket(
        db_session,
        public_id="t-citer",
        title="Follow-up ticket",
        question="Verify dependency on t-read and D1",
    )
    d_citer = build_decision(db_session, summary="Follow [[t-read]] approach", detail="Extends t-citer")
    db_session.commit()
    t2_links = room_service.get_entity_links(db_session, target=t2.public_id)
    assert any(link.dst_kind == EntityKind.TICKET and link.dst_id == "t-read" for link in t2_links.outbound)
    d_citer_links = room_service.get_entity_links(db_session, target=d_citer.id)
    assert any(link.dst_kind == EntityKind.TICKET and link.dst_id == "t-read" for link in d_citer_links.outbound)
    assert any(link.dst_kind == EntityKind.TICKET and link.dst_id == "t-citer" for link in d_citer_links.outbound)

    # Links inbound + outbound
    links_doc = room_service.get_entity_links(db_session, target="research/07-fts5-bench")
    assert any(link.dst_id == "D1" for link in links_doc.outbound)
    links_d1 = room_service.get_entity_links(db_session, target="D1")
    assert any(link.src_id == "research/07-fts5-bench" for link in links_d1.inbound)

    # Update replaces sections & leaves zero stale FTS entries
    doc_service.update_doc(
        db_session,
        doc_id="research/07-fts5-bench",
        body="## Throughput results\nHigh sustained throughput.\n",
    )
    db_session.commit()
    stale = room_service.search_knowledge(db_session, query="unicorn-token", limit=5)
    assert stale.hits == []
    fresh = room_service.search_knowledge(db_session, query="Throughput", limit=5)
    assert any(hit.heading == "Throughput results" for hit in fresh.hits)


def test_artifacts_and_cleanse_protection_invariant(db_session: Session, tmp_path: Path) -> None:
    """Verify full transitive protection invariant and safe prototype disk pruning."""
    room_dir = tmp_path / "room"
    (room_dir / "prototypes" / "proto-linked").mkdir(parents=True)
    (room_dir / "prototypes" / "proto-linked" / "keep.py").write_bytes(b"x" * 1024)
    (room_dir / "prototypes" / "proto-reclaimable").mkdir(parents=True)
    (room_dir / "prototypes" / "proto-reclaimable" / "old.bin").write_bytes(b"y" * 4096)
    (room_dir / "prototypes" / "untracked-orphan").mkdir(parents=True)
    (room_dir / "prototypes" / "untracked-orphan" / "junk.bin").write_bytes(b"z" * 8192)
    sample_file = tmp_path / "keep-src.txt"
    sample_file.write_text("frozen diagram", encoding="utf-8")

    # Protected chain: T_open -> T_closed_linked -> D_linked -> proto-linked
    t_closed_linked = build_ticket(db_session, public_id="t-closed-linked", title="Linked closed")
    ticket_service.close_ticket(db_session, public_id="t-closed-linked", answer="See research/linked")
    build_ticket(
        db_session,
        public_id="t-open",
        title="Active work",
        discovered_from=t_closed_linked.public_id,
    )
    build_doc(
        db_session,
        doc_id="research/linked",
        kind=DocKind.RESEARCH,
        title="Linked Research",
        body="## Bench\nUses [proto](prototypes/proto-linked).\n",
    )
    proto_linked = build_artifact(
        db_session,
        rel_path="prototypes/proto-linked",
        kind=ArtifactKind.PROTOTYPE,
        note="Linked prototype",
    )

    # Active decision -> linked note
    build_doc(db_session, doc_id="note/linked", kind=DocKind.NOTE, title="Linked Note", body="Important note.")
    build_decision(db_session, summary="Keep note/linked", detail="Depends on note/linked")

    # Frozen artifact & active design doc
    frozen_art = artifact_service.add_artifact(
        db_session,
        ArtifactCreateInput(
            rel_path="artifacts/keep.txt",
            kind=ArtifactKind.ARTIFACT,
            source_file=sample_file,
        ),
        room_dir=room_dir,
    )
    artifact_service.freeze_artifact(db_session, frozen_art.artifact_id)
    build_doc(db_session, doc_id="design/main", kind=DocKind.DESIGN, title="Main Design", body="## Core\nSpec.")

    # Unprotected DB candidates
    build_ticket(db_session, public_id="t-closed-orphan", title="Orphan closed")
    ticket_service.close_ticket(db_session, public_id="t-closed-orphan", answer="Done")
    build_doc(db_session, doc_id="research/orphan", kind=DocKind.RESEARCH, title="Orphan Research", body="Unused.")
    proto_reclaim = build_artifact(
        db_session,
        rel_path="prototypes/proto-reclaimable",
        kind=ArtifactKind.PROTOTYPE,
        note="Old scratch",
    )
    db_session.commit()

    # Archive fails closed on frozen or protected artifact
    with pytest.raises(ProtectedEntityError):
        cleanse_service.archive_artifact_if_unprotected(db_session, frozen_art.artifact_id)
    with pytest.raises(ProtectedEntityError):
        cleanse_service.archive_artifact_if_unprotected(db_session, proto_linked.artifact_id)

    # Cross-root registration is rejected so prototypes/ cannot be smuggled in as kind=artifact
    with pytest.raises(ValidationError):
        artifact_service.add_artifact(
            db_session,
            ArtifactCreateInput(rel_path="prototypes/wrong-kind", kind=ArtifactKind.ARTIFACT),
            room_dir=room_dir,
        )

    # Nested orphan beside a tracked protected prototype is still discovered recursively
    (room_dir / "prototypes" / "suite" / "tracked-sub").mkdir(parents=True)
    (room_dir / "prototypes" / "suite" / "tracked-sub" / "keep.py").write_bytes(b"k" * 512)
    (room_dir / "prototypes" / "suite" / "nested-orphan").mkdir(parents=True)
    (room_dir / "prototypes" / "suite" / "nested-orphan" / "temp.bin").write_bytes(b"n" * 1024)
    nested_tracked = build_artifact(
        db_session,
        rel_path="prototypes/suite/tracked-sub",
        kind=ArtifactKind.PROTOTYPE,
        note="Frozen nested prototype",
    )
    artifact_service.freeze_artifact(db_session, nested_tracked.artifact_id)

    # Unreached archived decision is reported in dry-run (not re-archived on --apply)
    d_old = build_decision(db_session, summary="Old retired decision")
    decision_service.mark_decision_archived(db_session, d_old.id)
    db_session.commit()

    # Dry-run lists unprotected DB candidates and disk orphans, never protected nodes
    dry = cleanse_service.run_cleanse(db_session, slug="cleanse-sim", room_dir=room_dir, apply=False)
    candidate_ids = {(c.entity_kind, c.entity_id) for c in dry.db_candidates}
    assert (EntityKind.TICKET, "t-closed-orphan") in candidate_ids
    assert (EntityKind.DOC, "research/orphan") in candidate_ids
    assert (EntityKind.ARTIFACT, proto_reclaim.artifact_id) in candidate_ids
    assert (EntityKind.DECISION, d_old.id) in candidate_ids
    assert (EntityKind.TICKET, "t-open") not in candidate_ids
    assert (EntityKind.TICKET, "t-closed-linked") not in candidate_ids
    assert (EntityKind.DOC, "research/linked") not in candidate_ids
    assert (EntityKind.DOC, "note/linked") not in candidate_ids
    assert (EntityKind.DOC, "design/main") not in candidate_ids
    assert (EntityKind.ARTIFACT, proto_linked.artifact_id) not in candidate_ids
    assert (EntityKind.ARTIFACT, frozen_art.artifact_id) not in candidate_ids
    assert [o.rel_path for o in dry.disk_orphans] == [
        "prototypes/suite/nested-orphan",
        "prototypes/untracked-orphan",
    ]
    assert [r.rel_path for r in dry.reclaimable_prototypes] == ["prototypes/proto-reclaimable"]

    # Apply archives DB rows only (skipping already-archived decisions), leaves disk intact
    applied = cleanse_service.run_cleanse(db_session, slug="cleanse-sim", room_dir=room_dir, apply=True)
    assert len(applied.archived_rows) == 3
    assert (room_dir / "prototypes" / "proto-reclaimable").exists()
    assert (room_dir / "prototypes" / "untracked-orphan").exists()
    assert doc_service.get_doc(db_session, "research/orphan").status == DocStatus.ARCHIVED
    assert artifact_service.get_artifact(db_session, proto_reclaim.artifact_id).status == ArtifactStatus.ARCHIVED

    # Prune with --trash moves reclaimable + orphans to /tmp/wr-trash-... and keeps protected files
    pruned = cleanse_service.run_cleanse(
        db_session,
        slug="cleanse-sim",
        room_dir=room_dir,
        apply=True,
        prune_prototypes=True,
        trash=True,
    )
    assert pruned.trash_dir is not None
    trash_path = Path(pruned.trash_dir)
    assert (trash_path / "proto-reclaimable" / "old.bin").is_file()
    assert (trash_path / "untracked-orphan" / "junk.bin").is_file()
    assert (trash_path / "suite" / "nested-orphan" / "temp.bin").is_file()
    assert not (room_dir / "prototypes" / "proto-reclaimable").exists()
    assert not (room_dir / "prototypes" / "untracked-orphan").exists()
    assert not (room_dir / "prototypes" / "suite" / "nested-orphan").exists()
    assert (room_dir / "prototypes" / "suite" / "tracked-sub" / "keep.py").is_file()
    assert (room_dir / "prototypes" / "proto-linked" / "keep.py").is_file()
    assert (room_dir / "artifacts" / "keep.txt").is_file()


def test_build_resume_pack_respects_caps_and_full_flag(db_session: Session) -> None:
    """Verify default resume caps decisions/transitions while `full=True` returns the complete sets."""
    for idx in range(20):
        build_decision(db_session, summary=f"Decision {idx}", topic="resume-cap")
    phase_cycle = ["explore", "design", "build", "validate", "ship"]
    for idx in range(10):
        room_service.set_phase(
            db_session,
            phase=phase_cycle[idx % len(phase_cycle)],
            goal=f"Goal {idx}",
            note=f"transition-{idx}",
            new_phase=True,
        )
    db_session.commit()

    capped = room_service.build_resume_pack(db_session)
    assert len(capped.active_decisions) == 15
    assert len(capped.phase_history) == 3

    full_pack = room_service.build_resume_pack(db_session, full=True)
    assert len(full_pack.active_decisions) == 20
    assert len(full_pack.phase_history) == 10


def test_fog_out_room_notes_and_ticket_close_extras(db_session: Session) -> None:
    """Fog resolve paths, out list, room notes/destination, task mode, and close --decide/--out."""
    fog = fog_service.add_fog(db_session, text="Which hook fires first?")
    assert fog.id == "F1"

    with pytest.raises(ValidationError):
        fog_service.resolve_fog(db_session, fog_id="F1")
    with pytest.raises(ValidationError):
        fog_service.resolve_fog(db_session, fog_id="F1", drop_why="N/A", out_why="Because")

    out = out_service.add_out(db_session, what="Company memory", why="Stay local")
    assert out.id == "O1"

    ticket = build_ticket(
        db_session,
        title="Hooks task",
        ticket_type=TicketType.TASK,
        execution_mode=ExecutionMode.AFK,
        source_fog_id="F1",
    )
    fog_service.resolve_fog(db_session, fog_id="F1", ticket_public_ids=[ticket.public_id])
    shown = fog_service.get_fog(db_session, "F1")
    assert shown.status.value == "resolved"
    assert shown.resolution_kind == FogResolutionKind.TICKET

    with pytest.raises(ValidationError):
        build_ticket(db_session, title="Needs mode", ticket_type=TicketType.TASK)
    with pytest.raises(ValidationError):
        build_ticket(
            db_session,
            title="Bad mode flag",
            ticket_type=TicketType.RESEARCH,
            execution_mode=ExecutionMode.AFK,
        )

    close_ticket = build_ticket(db_session, title="Close me", ticket_type=TicketType.IMPL)
    closed = ticket_service.close_ticket(
        db_session,
        public_id=close_ticket.public_id,
        answer="Done",
        decide_summary="Ship it",
    )
    assert closed.decision is not None
    assert closed.decision.decision_id == "D1"

    scoped = build_ticket(db_session, title="Scoped away", ticket_type=TicketType.RESEARCH)
    closed_out = ticket_service.close_ticket(
        db_session,
        public_id=scoped.public_id,
        out_why="Past destination",
    )
    assert closed_out.out_entry_id == "O2"

    from wr.modules.rules.public import rule_service

    rule_service.add_rule(db_session, text="Brief notes.")
    room_service.set_room_destination(db_session, destination="New destination")
    show = room_service.get_room_show(db_session)
    assert any(rule.text == "Brief notes." for rule in show.rules)
    assert show.room.destination == "New destination"
    assert len(show.destination_history) >= 1


def test_backfill_destination_history_is_idempotent(db_session: Session) -> None:
    """Backfill never duplicates rows (may already be seeded by `ensure_database_ready`)."""
    assert room_service.backfill_destination_history(db_session) is False


def test_room_init_multi_room_resolution_and_export(wr_settings: WarRoomSettings) -> None:
    """Verify room init idempotency, required -r slug, and design export."""
    init_a = room_service.init_room(wr_settings, slug="alpha", destination="Room A")
    assert init_a.already_existed is False
    init_a_again = room_service.init_room(wr_settings, slug="alpha")
    assert init_a_again.already_existed is True
    assert init_a_again.warning is not None

    with pytest.raises(ValidationError) as missing_room:
        room_service.resolve_room_target(wr_settings)
    assert "`-r <slug>`" in (missing_room.value.hint or "")

    room_service.init_room(wr_settings, slug="beta", destination="Room B")
    with pytest.raises(ValidationError):
        room_service.resolve_room_target(wr_settings)

    assert room_service.resolve_room_target(wr_settings, explicit_room="beta").slug == "beta"
    single_target = room_service.resolve_room_target(wr_settings, explicit_room="alpha")
    with pytest.raises(NotFoundError):
        room_service.resolve_room_target(wr_settings, explicit_room="missing")

    # Backup & list
    listing = room_service.list_rooms(wr_settings)
    assert [room.slug for room in listing.rooms] == ["alpha", "beta"]
    backup = room_service.backup_room(single_target)
    assert Path(backup.backup_path).is_file()
    assert backup.size_bytes > 0
