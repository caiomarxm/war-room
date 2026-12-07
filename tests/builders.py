"""Maestro-style test data builders creating real persisted records through public services."""

from __future__ import annotations

from pathlib import Path

from sqlmodel import Session

from wr.commons.types import ArtifactKind, DocKind, ExecutionMode, TicketType
from wr.modules.artifacts.public import Artifact, ArtifactCreateInput, artifact_service
from wr.modules.decisions.public import Decision, DecisionCreateInput, decision_service
from wr.modules.docs.public import DocWriteResult
from wr.modules.rooms.public import room_service
from wr.modules.tickets.public import TicketCreateInput, TicketCreateResult, ticket_service


def build_ticket(
    session: Session,
    *,
    title: str = "Investigate storage",
    ticket_type: TicketType = TicketType.RESEARCH,
    public_id: str | None = None,
    question: str = "What is the best storage engine?",
    blocks: list[str] | None = None,
    blocked_by: list[str] | None = None,
    discovered_from: str | None = None,
    execution_mode: ExecutionMode | None = None,
    source_fog_id: str | None = None,
    phase: str | None = None,
    until: str | None = None,
    force: bool = True,
) -> TicketCreateResult:
    """Create and flush a real ticket via `ticket_service.add_ticket` (current phase unless `until` is given)."""
    if phase is None and until is None:
        phase = room_service.get_room(session).phase
    return ticket_service.add_ticket(
        session,
        TicketCreateInput(
            title=title,
            ticket_type=ticket_type,
            public_id=public_id,
            question=question,
            blocks=blocks or [],
            blocked_by=blocked_by or [],
            discovered_from=discovered_from,
            execution_mode=execution_mode,
            source_fog_id=source_fog_id,
            phase=phase,
            until=until,
            force=force,
        ),
    )


def build_doc(
    session: Session,
    *,
    doc_id: str = "research/01-sample",
    kind: DocKind = DocKind.RESEARCH,
    title: str = "Sample Research",
    body: str = "# Ignored H1\n\n## Overview\nPorter tokenizer works cleanly.\n",
) -> DocWriteResult:
    """Create and flush a real sectioned document via `room_service.add_doc`."""
    return room_service.add_doc(session, doc_id=doc_id, kind=kind, title=title, body=body)


def build_decision(
    session: Session,
    *,
    summary: str = "Use SQLite WAL mode",
    detail: str = "Fast single-file persistence.",
    topic: str = "storage",
    new_topic: bool = True,
    ticket_public_id: str | None = None,
    contradicts: list[str] | None = None,
) -> Decision:
    """Create and flush a real decision via `decision_service.record_decision`."""
    return decision_service.record_decision(
        session,
        DecisionCreateInput(
            summary=summary,
            detail=detail,
            topic=topic,
            new_topic=new_topic,
            ticket_public_id=ticket_public_id,
            contradicts=contradicts or [],
        ),
    )


def build_artifact(
    session: Session,
    *,
    rel_path: str = "prototypes/sample-proto",
    kind: ArtifactKind = ArtifactKind.PROTOTYPE,
    ticket_public_id: str | None = None,
    linked_doc_id: str | None = None,
    note: str = "Sample prototype",
    source_file: Path | None = None,
    room_dir: Path | None = None,
) -> Artifact:
    """Create and flush a real artifact/prototype row via `artifact_service.add_artifact`."""
    return artifact_service.add_artifact(
        session,
        ArtifactCreateInput(
            rel_path=rel_path,
            kind=kind,
            ticket_public_id=ticket_public_id,
            linked_doc_id=linked_doc_id,
            note=note,
            source_file=source_file,
        ),
        room_dir=room_dir,
    )
