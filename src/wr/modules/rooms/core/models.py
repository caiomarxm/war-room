"""Pydantic domain models for war rooms, phase history, resume, cleanse, backup, and export."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from wr.commons.types import CleanseMode, EntityKind
from wr.modules.decisions.public import Decision, DecisionStub
from wr.modules.fog.public import FogStub
from wr.modules.tickets.public import TicketStub


class Room(BaseModel):
    """Domain model representing war-room metadata."""

    slug: str = Field(description="Unique directory slug identifying this war room.")
    destination: str = Field(default="", description="High-level objective or destination for the war room.")
    frontier: str = Field(default="", description="Current frontier notes (newline-delimited bullets).")
    phase: str = Field(default="explore", description="Current workflow phase name.")
    goal: str = Field(default="", description="Current active phase goal.")
    notes: str = Field(default="", description="Standing room notes (not a doc).")
    created_at: str = Field(description="UTC creation timestamp.")
    updated_at: str = Field(description="UTC last update timestamp.")


class PhaseTransition(BaseModel):
    """A single recorded phase transition from `phase_history`."""

    id: int = Field(description="Monotonic transition identifier.")
    phase: str = Field(description="Phase name set by this transition.")
    goal: str = Field(default="", description="Goal active during this phase.")
    note: str = Field(default="", description="Optional transition rationale note.")
    set_at: str = Field(description="UTC timestamp when the phase was set.")


class RoomTarget(BaseModel):
    """Resolved filesystem locations for an active war room."""

    slug: str = Field(description="Resolved room slug.")
    room_dir: Path = Field(description="Absolute path to `.war-rooms/<slug>/`.")
    db_path: Path = Field(description="Absolute path to `warroom.db`.")
    prototypes_dir: Path = Field(description="Absolute path to `prototypes/`.")
    artifacts_dir: Path = Field(description="Absolute path to `artifacts/`.")


class InitRoomResult(BaseModel):
    """Confirmation returned by `wr init`."""

    room: Room = Field(description="Initialized or existing room metadata.")
    db_path: str = Field(description="Path to the room's SQLite database.")
    prototypes_dir: str = Field(description="Path to the room's `prototypes/` directory.")
    artifacts_dir: str = Field(description="Path to the room's `artifacts/` directory.")
    already_existed: bool = Field(default=False, description="True if the room database already existed.")
    warning: str | None = Field(default=None, description="Optional idempotency warning when room existed.")


class RoomSummary(BaseModel):
    """Single-line summary for one war room returned by `wr list`."""

    slug: str = Field(description="Room slug.")
    phase: str = Field(description="Current workflow phase.")
    goal: str = Field(default="", description="Active goal.")
    open_ticket_count: int = Field(default=0, description="Number of open tickets in this room.")
    in_progress_ticket_count: int = Field(default=0, description="Number of in-progress tickets in this room.")
    destination: str = Field(default="", description="Room destination summary.")


class RoomListResult(BaseModel):
    """Collection of war rooms discovered under `WR_HOME`."""

    wr_home: str = Field(description="Resolved WR_HOME root directory.")
    rooms: list[RoomSummary] = Field(default_factory=list, description="Discovered war rooms ordered by slug.")


class PhaseSetResult(BaseModel):
    """Confirmation returned after updating the room phase."""

    slug: str = Field(description="Room slug.")
    phase: str = Field(description="New current phase.")
    goal: str = Field(default="", description="Active goal.")
    note: str = Field(default="", description="Transition note recorded in phase_history.")
    transition_id: int = Field(description="ID of the newly inserted phase_history row.")


class PhaseHistoryResult(BaseModel):
    """List of recent phase transitions returned by `wr phase history`."""

    slug: str = Field(description="Room slug.")
    transitions: list[PhaseTransition] = Field(default_factory=list, description="Recent transitions newest-first.")


class DestinationEntry(BaseModel):
    """A single recorded destination value from history."""

    id: int = Field(description="History row id.")
    destination: str = Field(description="Destination text at that point in time.")
    set_at: str = Field(description="UTC timestamp when recorded.")


class RoomShowResult(BaseModel):
    """Room metadata plus destination history for `wr room show`."""

    room: Room = Field(description="Current room fields.")
    destination_history: list[DestinationEntry] = Field(
        default_factory=list,
        description="Chronological destination history.",
    )


class ResumePayload(BaseModel):
    """Cold-start orientation snapshot returned by `wr resume` (capped at 600 tokens)."""

    slug: str = Field(description="Room slug.")
    destination: str = Field(default="", description="Room destination.")
    notes: str = Field(default="", description="Standing room notes.")
    phase: str = Field(description="Current phase.")
    goal: str = Field(default="", description="Current phase goal.")
    frontier: list[str] = Field(default_factory=list, description="Up to 8 concise frontier bullets.")
    open_tickets: list[TicketStub] = Field(default_factory=list, description="Open ticket stubs.")
    in_progress_tickets: list[TicketStub] = Field(default_factory=list, description="In-progress ticket stubs.")
    active_decisions: list[DecisionStub] = Field(
        default_factory=list,
        description="Active decision stubs (capped at 15 unless `wr resume --full`).",
    )
    phase_history: list[PhaseTransition] = Field(
        default_factory=list,
        description="Recent phase transitions (capped at 3 unless `wr resume --full`).",
    )
    suggested_next_ticket: TicketStub | None = Field(
        default=None,
        description="Highest-priority unblocked open ticket from `wr ready` logic.",
    )
    ready_afk_count: int = Field(default=0, description="Count of unblocked open AFK tickets ready to dispatch.")
    ready_hitl_count: int = Field(default=0, description="Count of unblocked open HITL tickets awaiting user input.")
    open_fog: list[FogStub] = Field(default_factory=list, description="Open fog items (capped unless --full).")
    out_of_scope_count: int = Field(default=0, description="Count of out-of-scope entries.")


class CleanseCandidate(BaseModel):
    """An unprotected database row eligible for safe archival during `wr cleanse`."""

    entity_kind: EntityKind = Field(description="Kind of row ('ticket', 'decision', 'doc', or 'artifact').")
    entity_id: str = Field(description="Identifier of the candidate row.")
    current_status: str = Field(description="Current row status before archival.")
    detail: str = Field(default="", description="Short title, summary, or relative path.")


class PrototypeDiskItem(BaseModel):
    """A reclaimable or untracked path discovered on disk inside `prototypes/`."""

    rel_path: str = Field(description="Path relative to the room directory (under `prototypes/`).")
    tracked: bool = Field(description="True if registered in `artifacts` table, False if untracked disk orphan.")
    artifact_id: str | None = Field(default=None, description="Registered artifact_id when tracked is True.")
    size_bytes: int = Field(description="Recursive size on disk in bytes.")
    size_human: str = Field(description="Human-readable size string (KB/MB/GB).")


class CleanseReport(BaseModel):
    """Outcome of `wr cleanse` across dry-run, DB archival, and explicit prototype disk pruning."""

    slug: str = Field(description="Room slug.")
    mode: CleanseMode = Field(description="Execution mode ('dry_run', 'apply', or 'prune_prototypes').")
    protected_count: int = Field(description="Count of protected entity nodes reachable from active roots.")
    db_candidates: list[CleanseCandidate] = Field(
        default_factory=list,
        description="Unprotected DB rows eligible for archival (dry-run) or skipped.",
    )
    archived_rows: list[CleanseCandidate] = Field(
        default_factory=list,
        description="DB rows transitioned to `archived` during `--apply`.",
    )
    reclaimable_prototypes: list[PrototypeDiskItem] = Field(
        default_factory=list,
        description="Unprotected registered prototype paths still present on disk.",
    )
    disk_orphans: list[PrototypeDiskItem] = Field(
        default_factory=list,
        description="Untracked orphan files/folders inside `prototypes/`.",
    )
    pruned_paths: list[PrototypeDiskItem] = Field(
        default_factory=list,
        description="Prototype disk paths removed or moved to trash when `--prune-prototypes` was passed.",
    )
    trash_dir: str | None = Field(
        default=None,
        description="Destination `/tmp/wr-trash-<slug>-<ts>/` folder when `--trash` was used.",
    )


class BackupResult(BaseModel):
    """Confirmation returned after checkpointing WAL and backing up `warroom.db`."""

    slug: str = Field(description="Room slug.")
    source_db: str = Field(description="Path to the live `warroom.db`.")
    backup_path: str = Field(description="Path to the generated backup file.")
    size_bytes: int = Field(description="Size of the backup file in bytes.")


class RoomExportPayload(BaseModel):
    """Structured JSON snapshot returned by `wr export` (without `--design`)."""

    room: Room = Field(description="War-room metadata.")
    active_decisions: list[Decision] = Field(default_factory=list, description="All active decisions.")
    open_tickets: list[TicketStub] = Field(default_factory=list, description="Open and in-progress ticket index.")


class DesignExportResult(BaseModel):
    """Confirmation returned by `wr export --design --out <path>`."""

    slug: str = Field(description="Room slug.")
    doc_count: int = Field(description="Number of active design documents included.")
    out_path: str | None = Field(default=None, description="File written if `--out` was supplied.")
    markdown: str = Field(description="Rendered Markdown content.")
