"""Pydantic domain models for war rooms, phases, resume, read, cleanse, backup, and export."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from wr.commons.types import CleanseMode, EntityKind
from wr.modules.decisions.public import Decision, DecisionReadResult, DecisionStub
from wr.modules.docs.public import DocFullResult, DocOutlineResult, DocSectionResult, LinksResult
from wr.modules.fog.public import FogStub
from wr.modules.rules.public import Rule, RuleSeedResult
from wr.modules.tickets.public import TicketReadResult, TicketStub

ReadEntityResult = (
    DocFullResult | DocOutlineResult | DocSectionResult | DecisionReadResult | TicketReadResult | LinksResult
)


class BatchReadResult(BaseModel):
    """Multi-target or range read response returned by `wr read <t1> <t2>` or `wr read D1..D5`."""

    targets: list[str] = Field(default_factory=list, description="Original target arguments requested.")
    items: list[ReadEntityResult] = Field(default_factory=list, description="Resolved entity read payloads in order.")


class Room(BaseModel):
    """Domain model representing war-room metadata."""

    slug: str = Field(description="Unique directory slug identifying this war room.")
    destination: str = Field(default="", description="High-level objective or destination for the war room.")
    frontier: str = Field(default="", description="Current frontier notes (newline-delimited bullets).")
    phase: str = Field(default="explore", description="Current workflow phase name.")
    goal: str = Field(default="", description="Current active phase goal.")
    notes: str = Field(default="", description="Legacy notes field preserved for backward schema compatibility.")
    created_at: str = Field(description="UTC creation timestamp.")
    updated_at: str = Field(description="UTC last update timestamp.")


class RoomPhaseInfo(BaseModel):
    """Registered phase entry with current indicator and deferred item counts."""

    slug: str = Field(description="Canonical phase slug.")
    ord: int = Field(default=0, description="Phase display order.")
    description: str = Field(default="", description="Optional phase description.")
    is_current: bool = Field(default=False, description="True if this is the room's active phase.")
    deferred_tickets: int = Field(default=0, description="Deferred tickets gated on this phase.")
    deferred_fog: int = Field(default=0, description="Deferred fog items gated on this phase.")
    created_at: str = Field(description="UTC registration timestamp.")


class PhaseListResult(BaseModel):
    """Registered phase list returned by `wr phase list`."""

    slug: str = Field(description="Room slug.")
    current_phase: str = Field(description="Current active phase slug.")
    phases: list[RoomPhaseInfo] = Field(default_factory=list, description="Registered phases in order.")


class PhasePlanResult(BaseModel):
    """Confirmation returned by `wr phase plan`."""

    slug: str = Field(description="Room slug.")
    phase: RoomPhaseInfo = Field(description="Registered future phase.")
    already_existed: bool = Field(default=False, description="True if the phase was already registered.")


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
    """Confirmation returned by `wr room init`."""

    room: Room = Field(description="Initialized or existing room metadata.")
    db_path: str = Field(description="Path to the room's SQLite database.")
    prototypes_dir: str = Field(description="Path to the room's `prototypes/` directory.")
    artifacts_dir: str = Field(description="Path to the room's `artifacts/` directory.")
    already_existed: bool = Field(default=False, description="True if the room database already existed.")
    warning: str | None = Field(default=None, description="Optional idempotency warning when room existed.")
    rules_seed: RuleSeedResult | None = Field(default=None, description="Default rules seeded into a new room.")
    rules_seed_skipped: str | None = Field(default=None, description="Why default rules were not seeded, if not.")


class RoomRenameResult(BaseModel):
    """Confirmation returned after renaming a room directory and updating `room.slug`."""

    old_slug: str = Field(description="Previous room slug.")
    new_slug: str = Field(description="New room slug.")
    room_dir: str = Field(description="New room directory path.")
    db_path: str = Field(description="New SQLite database path.")


class RoomSummary(BaseModel):
    """Single-line summary for one war room returned by `wr room list`."""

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
    """Confirmation returned after updating the room phase and auto-waking deferred items."""

    slug: str = Field(description="Room slug.")
    phase: str = Field(description="New current phase.")
    goal: str = Field(default="", description="Active goal.")
    note: str = Field(default="", description="Transition note recorded in phase_history.")
    transition_id: int = Field(description="ID of the newly inserted phase_history row.")
    woken_tickets: list[str] = Field(default_factory=list, description="Deferred ticket IDs auto-woken by this phase.")
    woken_fog: list[str] = Field(default_factory=list, description="Deferred fog IDs auto-woken by this phase.")
    folded_tickets: int = Field(default=0, description="Closed tickets folded into the phase that just ended.")
    folded_fog: int = Field(default=0, description="Resolved fog folded into the phase that just ended.")


class PhaseThawResult(BaseModel):
    """Confirmation returned by `wr phase thaw <target>`."""

    slug: str = Field(description="Room slug.")
    target: str = Field(description="Thawed phase slug or ticket ID.")
    woken_tickets: list[str] = Field(default_factory=list, description="Deferred ticket IDs woken to open.")
    woken_fog: list[str] = Field(default_factory=list, description="Deferred fog IDs woken to open.")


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
    """Room metadata plus destination history and active rules for `wr room show`."""

    room: Room = Field(description="Current room fields.")
    destination_history: list[DestinationEntry] = Field(
        default_factory=list,
        description="Chronological destination history.",
    )
    rules: list[Rule] = Field(default_factory=list, description="Active room rules.")


class PhaseDone(BaseModel):
    """Closed tickets and resolved fog for one phase, shown as one line in `wr resume`."""

    phase: str = Field(description="Phase slug.")
    tickets: int = Field(default=0, description="Closed tickets.")
    fog: int = Field(default=0, description="Resolved fog items.")
    current: bool = Field(default=False, description="True for the current phase (not folded yet).")


class ResumePayload(BaseModel):
    """Cold-start orientation snapshot returned by `wr resume`."""

    slug: str = Field(description="Room slug.")
    destination: str = Field(default="", description="Room destination.")
    phase: str = Field(description="Current phase.")
    goal: str = Field(default="", description="Current phase goal.")
    frontier: list[str] = Field(default_factory=list, description="Frontier bullets (capped unless --full).")
    frontier_total: int = Field(default=0, description="Total frontier bullets.")
    ready_tickets: list[TicketStub] = Field(
        default_factory=list, description="Unblocked open tickets in priority order (capped unless --full)."
    )
    ready_total: int = Field(default=0, description="Total ready tickets.")
    in_progress_count: int = Field(default=0, description="Claimed tickets.")
    blocked_count: int = Field(default=0, description="Open tickets waiting on a blocker.")
    deferred_ticket_count: int = Field(default=0, description="Deferred tickets.")
    active_decisions: list[DecisionStub] = Field(
        default_factory=list,
        description="Active decision stubs (capped at 15 unless `wr resume --full`).",
    )
    active_decision_total: int = Field(default=0, description="Total count of active decisions in the room.")
    rules: list[Rule] = Field(default_factory=list, description="Active `all`-scoped room rules.")
    phase_history: list[PhaseTransition] = Field(
        default_factory=list,
        description="Recent phase transitions (capped at 3 unless `wr resume --full`).",
    )
    phase_history_total: int = Field(default=0, description="Total phase transitions.")
    open_fog: list[FogStub] = Field(default_factory=list, description="Open fog items (capped unless --full).")
    total_open_fog_count: int = Field(default=0, description="Total open fog items (never includes deferred).")
    deferred_total_count: int = Field(default=0, description="Total deferred tickets + deferred fog items.")
    deferred_by_target: dict[str, int] = Field(
        default_factory=dict,
        description="Counts of deferred tickets + fog grouped by gate target.",
    )
    done_by_phase: list[PhaseDone] = Field(
        default_factory=list, description="Closed tickets / resolved fog, one entry per phase."
    )
    out_of_scope_count: int = Field(default=0, description="Count of out-of-scope entries.")
    hidden: dict[str, int] = Field(default_factory=dict, description="Items left out per list field.")
    next_cmd: str | None = Field(default=None, description="Command that shows hidden items.")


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
    """Outcome of `wr room cleanse` across dry-run, DB archival, and explicit prototype disk pruning."""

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
    """Structured JSON snapshot returned by `wr room export` (without `--design`)."""

    room: Room = Field(description="War-room metadata.")
    active_decisions: list[Decision] = Field(default_factory=list, description="All active decisions.")
    open_tickets: list[TicketStub] = Field(default_factory=list, description="Open and in-progress ticket index.")


class DesignExportResult(BaseModel):
    """Confirmation returned by `wr room export --design --out <path>`."""

    slug: str = Field(description="Room slug.")
    doc_count: int = Field(description="Number of active design documents included.")
    out_path: str | None = Field(default=None, description="File written if `--out` was supplied.")
    markdown: str = Field(description="Rendered Markdown content.")
