"""Shared domain enums and cross-module Pydantic value objects."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum


def utc_now_iso() -> str:
    """Return the current UTC timestamp formatted consistently for storage."""
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")


class TicketType(StrEnum):
    """Supported work item categories ordered by default ready priority."""

    GRILLING = "grilling"
    IMPL = "impl"
    PROTOTYPE = "prototype"
    RESEARCH = "research"
    TASK = "task"


TICKET_TYPE_PRIORITY: dict[TicketType, int] = {
    TicketType.GRILLING: 0,
    TicketType.IMPL: 1,
    TicketType.PROTOTYPE: 2,
    TicketType.RESEARCH: 3,
    TicketType.TASK: 4,
}


class ExecutionMode(StrEnum):
    """Whether work runs AFK (subagent alone) or HITL (user in the loop)."""

    AFK = "afk"
    HITL = "hitl"


class FogStatus(StrEnum):
    """Lifecycle of a fog item (in-scope question not yet sharp enough to ticket)."""

    OPEN = "open"
    DEFERRED = "deferred"
    RESOLVED = "resolved"


class FogResolutionKind(StrEnum):
    """How a resolved fog item was dispositioned."""

    TICKET = "ticket"
    DECISION = "decision"
    OUT = "out"
    DROP = "drop"


class OutOfScopeSource(StrEnum):
    """Provenance of an out-of-scope entry."""

    MANUAL = "manual"
    FOG = "fog"
    TICKET = "ticket"


class TicketStatus(StrEnum):
    """Lifecycle states of a war-room ticket."""

    OPEN = "open"
    IN_PROGRESS = "in_progress"
    DEFERRED = "deferred"
    CLOSED = "closed"
    ARCHIVED = "archived"


class UntilKind(StrEnum):
    """Gate category for a deferred ticket or fog item."""

    PHASE = "phase"
    TICKET = "ticket"


class RuleScope(StrEnum):
    """Execution scope controlling when a room rule is auto-injected."""

    ALL = "all"
    IMPL = "impl"
    RESEARCH = "research"
    GRILLING = "grilling"


class RuleStatus(StrEnum):
    """Lifecycle state of a room rule."""

    ACTIVE = "active"
    DROPPED = "dropped"


class TicketEdgeType(StrEnum):
    """Directed relationship types between two tickets."""

    BLOCKS = "blocks"
    DISCOVERED_FROM = "discovered_from"


class DecisionStatus(StrEnum):
    """Lifecycle states of a recorded decision."""

    ACTIVE = "active"
    SUPERSEDED = "superseded"
    ARCHIVED = "archived"


class DocKind(StrEnum):
    """Document categories stored in a war room."""

    RESEARCH = "research"
    NOTE = "note"
    DESIGN = "design"


class DocStatus(StrEnum):
    """Lifecycle states of a document."""

    ACTIVE = "active"
    ARCHIVED = "archived"


class EntityKind(StrEnum):
    """Node categories participating in the cross-entity links graph."""

    DOC = "doc"
    TICKET = "ticket"
    DECISION = "decision"
    ARTIFACT = "artifact"
    SECTION = "section"
    FOG = "fog"
    OUT = "out"


class LinkType(StrEnum):
    """Edge labels stored in the cross-entity links table."""

    REF = "ref"
    BLOCKS = "blocks"
    EVIDENCE = "evidence"
    SUPERSEDES = "supersedes"
    ARTIFACT = "artifact"
    CONTRADICTS = "contradicts"


class ArtifactKind(StrEnum):
    """Storage category for tracked disk paths."""

    ARTIFACT = "artifact"
    PROTOTYPE = "prototype"


class ArtifactStatus(StrEnum):
    """Lifecycle states of a tracked artifact or prototype."""

    ACTIVE = "active"
    FROZEN = "frozen"
    ARCHIVED = "archived"


class SearchEntityKind(StrEnum):
    """Target entity categories returned by knowledge search hits."""

    SECTION = "section"
    DECISION = "decision"
    TICKET = "ticket"
    FOG = "fog"
    OUT = "out"


class SearchResultKind(StrEnum):
    """Category label for a search hit or `--kind` filter."""

    DOC = "doc"
    RESEARCH = "research"
    NOTE = "note"
    DESIGN = "design"
    DECISION = "decision"
    TICKET = "ticket"
    FOG = "fog"
    OUT = "out"


class CleanseMode(StrEnum):
    """Execution modes supported by `wr cleanse`."""

    DRY_RUN = "dry_run"
    APPLY = "apply"
    PRUNE_PROTOTYPES = "prune_prototypes"
