"""Stateless domain service for rooms, strict phases, deferral resolution, resume, search, read, backup, and export."""

from __future__ import annotations

import difflib
import re
import shutil
from pathlib import Path
from typing import TypeVar

from sqlmodel import Session

from wr.commons.errors import ConflictError, NotFoundError, ValidationError
from wr.commons.markdown import normalize_slug
from wr.commons.types import (
    DocKind,
    EntityKind,
    LinkType,
    RuleScope,
    SearchResultKind,
    TicketEdgeType,
    TicketStatus,
    UntilKind,
    utc_now_iso,
)
from wr.database.engine import (
    checkpoint_and_copy_database,
    checkpoint_wal_file,
    create_war_room_engine,
    ensure_database_ready,
)
from wr.database.session import open_session
from wr.modules.artifacts.public import artifact_service
from wr.modules.decisions.public import decision_service
from wr.modules.docs.public import (
    DocWriteResult,
    FoldedMatches,
    LinkEntry,
    LinksResult,
    RankedSearchHit,
    SearchResult,
    doc_service,
)
from wr.modules.fog.public import fog_service
from wr.modules.out.public import out_service
from wr.modules.rooms.core.models import (
    BackupResult,
    BatchReadResult,
    DesignExportResult,
    DestinationEntry,
    InitRoomResult,
    PhaseDone,
    PhaseHistoryResult,
    PhaseListResult,
    PhasePlanResult,
    PhaseSetResult,
    PhaseThawResult,
    PhaseTransition,
    ReadEntityResult,
    ResumePayload,
    Room,
    RoomExportPayload,
    RoomListResult,
    RoomPhaseInfo,
    RoomRenameResult,
    RoomShowResult,
    RoomSummary,
    RoomTarget,
)
from wr.modules.rooms.database.room_repository import room_repository
from wr.modules.rooms.database.tables import PhaseHistoryRow, RoomPhaseRow, RoomRow
from wr.modules.rules.public import DefaultRule, rule_service
from wr.modules.tickets.public import ticket_service
from wr.settings import WarRoomSettings

_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_DECISION_RANGE_RE = re.compile(r"^D(\d+)\.\.D(\d+)$", flags=re.IGNORECASE)
_MAX_RESUME_FRONTIER_BULLETS = 8
_MAX_RESUME_OPEN_FOG = 8
_MAX_RESUME_DECISIONS = 15
_MAX_RESUME_PHASE_HISTORY = 3
_MAX_RESUME_READY = 10
_SEARCH_TOTAL_CAP = 200
_MAX_LINKS_RETURNED = 30
LinkKey = tuple[EntityKind, str, EntityKind, str, LinkType]
T = TypeVar("T")


class RoomService:
    """Stateless orchestrator for room lifecycle, strict phases, resume, unified search/read, backup, and export."""

    def ensure_room_in_session(
        self: RoomService,
        session: Session,
        *,
        slug: str,
        destination: str = "",
        goal: str = "",
        phase: str = "explore",
    ) -> Room:
        """Return the existing primary room row in `session`, or insert a fresh one and seed its initial phase."""
        existing_row = room_repository.get_by_slug(session, slug) or room_repository.get_primary_room(session)
        if existing_row is not None:
            norm_existing = normalize_slug(existing_row.phase) or "explore"
            if room_repository.get_phase(session, norm_existing) is None:
                room_repository.save_phase(
                    session,
                    RoomPhaseRow(
                        slug=norm_existing,
                        ord=room_repository.next_phase_ord(session),
                        description="",
                        created_at=utc_now_iso(),
                    ),
                )
            return self._to_room_model(existing_row)

        now = utc_now_iso()
        clean_destination = destination.strip()
        initial_phase = normalize_slug(phase) or "explore"
        created_row = room_repository.save_row(
            session,
            RoomRow(
                slug=slug,
                destination=clean_destination,
                frontier="",
                phase=initial_phase,
                goal=goal.strip(),
                notes="",
                created_at=now,
                updated_at=now,
            ),
        )
        if room_repository.get_phase(session, initial_phase) is None:
            room_repository.save_phase(
                session,
                RoomPhaseRow(slug=initial_phase, ord=0, description="", created_at=now),
            )
        if clean_destination:
            room_repository.append_destination(session, destination=clean_destination, set_at=now)
        return self._to_room_model(created_row)

    def init_room(
        self: RoomService,
        settings: WarRoomSettings,
        *,
        slug: str,
        destination: str = "",
        phase: str = "explore",
        seed_default_rules: bool = True,
    ) -> InitRoomResult:
        """Create `.war-rooms/<slug>/`, `prototypes/`, `artifacts/`, and `warroom.db` idempotently.

        A new room is seeded from the default rules file (D41) unless `seed_default_rules` is False.
        A missing file at the default path skips seeding; a missing `WR_DEFAULT_RULES` file or a malformed
        file fails before anything is created.
        """
        clean_slug = slug.strip()
        if not _SLUG_RE.match(clean_slug):
            raise ValidationError(
                f"Invalid room slug '{slug}'.",
                hint="Use letters, digits, dashes, underscores, or dots (e.g. `wr room init my-project`).",
            )

        room_dir = settings.room_dir(clean_slug)
        prototypes_dir = room_dir / "prototypes"
        artifacts_dir = room_dir / "artifacts"
        db_path = settings.room_db_path(clean_slug)

        already_existed = db_path.is_file()
        default_rules, skipped = self._default_rules_for_init(
            settings, seed=seed_default_rules, already_existed=already_existed
        )
        room_dir.mkdir(parents=True, exist_ok=True)
        prototypes_dir.mkdir(parents=True, exist_ok=True)
        artifacts_dir.mkdir(parents=True, exist_ok=True)

        engine = create_war_room_engine(db_path)
        try:
            ensure_database_ready(engine)
            with open_session(engine) as session:
                room_model = self.ensure_room_in_session(
                    session,
                    slug=clean_slug,
                    destination=destination,
                    phase=phase,
                )
                rules_seed = (
                    rule_service.seed_rules(session, default_rules, source=settings.default_rules_path)
                    if default_rules is not None
                    else None
                )
                warning = (
                    f"War room '{clean_slug}' already exists at {db_path}; preserved existing data."
                    if already_existed
                    else None
                )
        finally:
            engine.dispose()

        return InitRoomResult(
            room=room_model,
            db_path=str(db_path),
            prototypes_dir=str(prototypes_dir),
            artifacts_dir=str(artifacts_dir),
            already_existed=already_existed,
            warning=warning,
            rules_seed=rules_seed,
            rules_seed_skipped=skipped,
        )

    @staticmethod
    def _default_rules_for_init(
        settings: WarRoomSettings, *, seed: bool, already_existed: bool
    ) -> tuple[list[DefaultRule] | None, str | None]:
        """Return (rules to seed, None) or (None, reason seeding is skipped) for `init_room`."""
        if already_existed:
            return None, "room already existed; run `wr rule seed -r <slug>` to add missing default rules"
        if not seed:
            return None, "--no-default-rules"
        path = settings.default_rules_path
        if settings.default_rules_file is None and not path.is_file():
            return None, f"no default rules file at {path}"
        return rule_service.load_default_rules(path), None

    def rename_room(
        self: RoomService,
        settings: WarRoomSettings,
        *,
        old_slug: str,
        new_slug: str,
    ) -> RoomRenameResult:
        """Checkpoint WAL, move `.war-rooms/<old_slug>` to `<new_slug>`, and update `room.slug` in SQLite."""
        clean_new = new_slug.strip()
        if not _SLUG_RE.match(clean_new):
            raise ValidationError(
                f"Invalid room slug '{new_slug}'.",
                hint="Use letters, digits, dashes, underscores, or dots.",
            )
        target = self.resolve_room_target(settings, explicit_room=old_slug)
        if clean_new == target.slug:
            raise ValidationError(
                f"Room is already named '{clean_new}'.",
                hint="Pass a different target slug.",
            )

        dest_dir = settings.room_dir(clean_new)
        if dest_dir.exists():
            raise ConflictError(
                f"Target room directory already exists: {dest_dir}",
                hint="Choose a unique new slug.",
            )

        checkpoint_wal_file(target.db_path)
        shutil.move(str(target.room_dir), str(dest_dir))

        new_db_path = settings.room_db_path(clean_new)
        engine = create_war_room_engine(new_db_path)
        try:
            ensure_database_ready(engine)
            with open_session(engine) as session:
                room_repository.rename_room_slug(
                    session,
                    old_slug=target.slug,
                    new_slug=clean_new,
                    updated_at=utc_now_iso(),
                )
        finally:
            engine.dispose()

        return RoomRenameResult(
            old_slug=target.slug,
            new_slug=clean_new,
            room_dir=str(dest_dir),
            db_path=str(new_db_path),
        )

    def list_rooms(self: RoomService, settings: WarRoomSettings) -> RoomListResult:
        """Discover every initialized war room under `WR_HOME` and return single-line summaries."""
        slugs = self.discover_room_slugs(settings)
        summaries: list[RoomSummary] = []

        for slug in slugs:
            db_path = settings.room_db_path(slug)
            engine = create_war_room_engine(db_path)
            try:
                ensure_database_ready(engine)
                with open_session(engine) as session:
                    row = room_repository.get_primary_room(session)
                    open_count = ticket_service.count_open_tickets(session)
                    active_stubs = ticket_service.list_active_ticket_stubs(session)
                    in_progress_count = sum(1 for stub in active_stubs if stub.status == TicketStatus.IN_PROGRESS)
                    summaries.append(
                        RoomSummary(
                            slug=row.slug if row else slug,
                            phase=row.phase if row else "explore",
                            goal=row.goal if row else "",
                            open_ticket_count=open_count,
                            in_progress_ticket_count=in_progress_count,
                            destination=row.destination if row else "",
                        )
                    )
            finally:
                engine.dispose()

        return RoomListResult(wr_home=str(settings.wr_home), rooms=summaries)

    def resolve_room_target(
        self: RoomService,
        settings: WarRoomSettings,
        *,
        explicit_room: str | None = None,
        cwd: Path | None = None,
    ) -> RoomTarget:
        """Resolve which war room to operate on; `-r <slug>` is required (never guessed)."""
        _ = cwd
        available_slugs = self.discover_room_slugs(settings)
        chosen_slug = (explicit_room or "").strip() or None

        if chosen_slug is None:
            if len(available_slugs) == 0:
                raise NotFoundError(
                    f"No war rooms found under {settings.war_rooms_dir}.",
                    hint="Run `wr room init <slug> --destination ...` to create your first war room.",
                )
            slug_list = ", ".join(available_slugs)
            raise ValidationError(
                "Room slug is required.",
                hint=f"Pass `-r <slug>` (available: {slug_list}).",
            )

        db_path = settings.room_db_path(chosen_slug)
        if not db_path.is_file():
            if available_slugs:
                slug_list = ", ".join(available_slugs)
                hint = f"Available rooms: {slug_list}. Or create it with `wr room init {chosen_slug}`."
            else:
                hint = f"Create it with `wr room init {chosen_slug}`."
            raise NotFoundError(f"War room '{chosen_slug}' not found at {db_path}.", hint=hint)

        room_dir = settings.room_dir(chosen_slug)
        return RoomTarget(
            slug=chosen_slug,
            room_dir=room_dir,
            db_path=db_path,
            prototypes_dir=room_dir / "prototypes",
            artifacts_dir=room_dir / "artifacts",
        )

    def discover_room_slugs(self: RoomService, settings: WarRoomSettings) -> list[str]:
        """Return sorted slugs for all directories under `.war-rooms/` containing `warroom.db`."""
        war_rooms_dir = settings.war_rooms_dir
        if not war_rooms_dir.is_dir():
            return []
        slugs: list[str] = []
        for entry in sorted(war_rooms_dir.iterdir(), key=lambda p: p.name):
            if entry.is_dir() and (entry / "warroom.db").is_file():
                slugs.append(entry.name)
        return slugs

    def list_phases(self: RoomService, session: Session) -> PhaseListResult:
        """List registered phases with current phase marker and deferred ticket/fog counts."""
        room_row = self._require_room_row(session)
        phase_rows = room_repository.list_phases(session)
        deferred_tickets = ticket_service.list_deferred_tickets(session)
        deferred_fog = fog_service.list_deferred_fog(session)

        ticket_counts: dict[str, int] = {}
        for item in deferred_tickets:
            if item.until_kind == UntilKind.PHASE and item.until_target:
                ticket_counts[item.until_target] = ticket_counts.get(item.until_target, 0) + 1
        fog_counts: dict[str, int] = {}
        for item in deferred_fog:
            if item.until_kind == UntilKind.PHASE and item.until_target:
                fog_counts[item.until_target] = fog_counts.get(item.until_target, 0) + 1

        phases = [
            RoomPhaseInfo(
                slug=row.slug,
                ord=row.ord,
                description=row.description,
                is_current=(row.slug == room_row.phase),
                deferred_tickets=ticket_counts.get(row.slug, 0),
                deferred_fog=fog_counts.get(row.slug, 0),
                created_at=row.created_at,
            )
            for row in phase_rows
        ]
        return PhaseListResult(slug=room_row.slug, current_phase=room_row.phase, phases=phases)

    def plan_phase(
        self: RoomService,
        session: Session,
        *,
        slug: str,
        description: str = "",
    ) -> PhasePlanResult:
        """Register a future phase in `room_phases` without switching the active phase."""
        room_row = self._require_room_row(session)
        norm = normalize_slug(slug)
        if not norm:
            raise ValidationError(
                f"Invalid phase slug '{slug}'.",
                hint="Use alphanumeric words separated by dashes (e.g. `design`, `phase-2`).",
            )
        existing = room_repository.get_phase(session, norm)
        if existing is not None:
            if description.strip() and existing.description != description.strip():
                existing.description = description.strip()
                room_repository.save_phase(session, existing)
            return PhasePlanResult(
                slug=room_row.slug,
                phase=RoomPhaseInfo(
                    slug=existing.slug,
                    ord=existing.ord,
                    description=existing.description,
                    is_current=(existing.slug == room_row.phase),
                    created_at=existing.created_at,
                ),
                already_existed=True,
            )

        created = room_repository.save_phase(
            session,
            RoomPhaseRow(
                slug=norm,
                ord=room_repository.next_phase_ord(session),
                description=description.strip(),
                created_at=utc_now_iso(),
            ),
        )
        return PhasePlanResult(
            slug=room_row.slug,
            phase=RoomPhaseInfo(
                slug=created.slug,
                ord=created.ord,
                description=created.description,
                is_current=(created.slug == room_row.phase),
                created_at=created.created_at,
            ),
            already_existed=False,
        )

    def resolve_until_target(
        self: RoomService,
        session: Session,
        raw_target: str,
        *,
        new_phase: bool = False,
        self_ticket_id: str | None = None,
    ) -> tuple[UntilKind, str]:
        """Resolve `--until <target>` against open/in_progress tickets or registered phases."""
        cleaned = raw_target.strip()
        if not cleaned:
            raise ValidationError(
                "`--until` target cannot be empty.",
                hint="Pass an open ticket ID or registered phase slug (e.g. `--until build`).",
            )

        existing_ticket = ticket_service.get_ticket_by_public_id(session, cleaned)
        if existing_ticket is not None and existing_ticket.status in (TicketStatus.OPEN, TicketStatus.IN_PROGRESS):
            if self_ticket_id and existing_ticket.public_id == self_ticket_id:
                raise ValidationError(
                    f"Ticket '{self_ticket_id}' cannot be deferred until itself.",
                    hint="Pass another ticket ID or a phase slug.",
                )
            return UntilKind.TICKET, existing_ticket.public_id

        if not normalize_slug(cleaned):
            raise ValidationError(
                f"Invalid `--until` target '{raw_target}'.",
                hint="Pass an open ticket ID or a valid phase slug.",
            )
        closed_note = (
            f" (Ticket '{cleaned}' is already {existing_ticket.status.value}.)" if existing_ticket is not None else ""
        )
        phase = self.resolve_phase(session, cleaned, new_phase=new_phase, unknown_note=closed_note)
        return UntilKind.PHASE, phase

    def resolve_phase(
        self: RoomService,
        session: Session,
        raw_phase: str,
        *,
        new_phase: bool = False,
        unknown_note: str = "",
    ) -> str:
        """Return a registered phase slug; register it when `new_phase`, else raise with close matches."""
        norm_phase = normalize_slug(raw_phase)
        if not norm_phase:
            raise ValidationError(
                f"Invalid phase '{raw_phase}'.",
                hint="Use alphanumeric words separated by dashes (e.g. `design`, `phase-2`).",
            )
        if room_repository.get_phase(session, norm_phase) is not None:
            return norm_phase
        if new_phase:
            room_repository.save_phase(
                session,
                RoomPhaseRow(
                    slug=norm_phase,
                    ord=room_repository.next_phase_ord(session),
                    description="",
                    created_at=utc_now_iso(),
                ),
            )
            return norm_phase

        registered = [row.slug for row in room_repository.list_phases(session)]
        closest = difflib.get_close_matches(norm_phase, registered, n=3, cutoff=0.4)
        suggestion = f" Did you mean '{closest[0]}'?" if closest else ""
        phases_str = ", ".join(registered) if registered else "(none)"
        raise ValidationError(
            f"Unknown phase '{norm_phase}'.{unknown_note}{suggestion} Registered phases: {phases_str}.",
            hint=f"Pass `--new-phase` to register '{norm_phase}', or run `wr phase plan {norm_phase}`.",
        )

    def set_phase(
        self: RoomService,
        session: Session,
        *,
        phase: str,
        goal: str | None = None,
        note: str = "",
        frontier: str | None = None,
        new_phase: bool = False,
    ) -> PhaseSetResult:
        """Switch to a registered phase (or register with `new_phase`), log history, and auto-wake gated items."""
        norm_phase = normalize_slug(phase)
        if not norm_phase:
            raise ValidationError(
                "Phase name cannot be empty.",
                hint='Pass a registered phase slug (e.g. `wr phase set build --goal "Ship"`).',
            )

        if room_repository.get_phase(session, norm_phase) is None:
            if new_phase:
                room_repository.save_phase(
                    session,
                    RoomPhaseRow(
                        slug=norm_phase,
                        ord=room_repository.next_phase_ord(session),
                        description="",
                        created_at=utc_now_iso(),
                    ),
                )
            else:
                registered = [row.slug for row in room_repository.list_phases(session)]
                closest = difflib.get_close_matches(norm_phase, registered, n=3, cutoff=0.4)
                suggestion = f" Did you mean '{closest[0]}'?" if closest else ""
                phases_str = ", ".join(registered) if registered else "(none)"
                raise ValidationError(
                    f"Unknown phase '{norm_phase}'.{suggestion} Registered phases: {phases_str}.",
                    hint=f"Pass `--new-phase` to register '{norm_phase}', or run `wr phase plan {norm_phase}`.",
                )

        room_row = self._require_room_row(session)
        now = utc_now_iso()
        folded_tickets = folded_fog = 0
        if room_row.phase != norm_phase:
            folded_tickets = ticket_service.fold_closed(session, phase=room_row.phase)
            folded_fog = fog_service.fold_resolved(session, phase=room_row.phase)
        room_row.phase = norm_phase
        if goal is not None:
            room_row.goal = goal.strip()
        if frontier is not None:
            room_row.frontier = frontier.strip()
        room_row.updated_at = now
        room_repository.save_row(session, room_row)

        transition = room_repository.append_phase_transition(
            session,
            PhaseHistoryRow(
                phase=norm_phase,
                goal=room_row.goal,
                note=note.strip(),
                set_at=now,
            ),
        )
        woken_tickets = ticket_service.wake_by_target(session, until_kind=UntilKind.PHASE, until_target=norm_phase)
        woken_fog = fog_service.wake_by_target(session, until_kind=UntilKind.PHASE, until_target=norm_phase)
        return PhaseSetResult(
            slug=room_row.slug,
            phase=room_row.phase,
            goal=room_row.goal,
            note=transition.note,
            transition_id=int(transition.id or 0),
            woken_tickets=woken_tickets,
            woken_fog=woken_fog,
            folded_tickets=folded_tickets,
            folded_fog=folded_fog,
        )

    def thaw_target(self: RoomService, session: Session, *, target: str) -> PhaseThawResult:
        """Manually wake all deferred tickets and fog gated on a ticket ID or phase slug."""
        room_row = self._require_room_row(session)
        cleaned = target.strip()
        if not cleaned:
            raise ValidationError("Thaw target cannot be empty.", hint="Pass a phase slug or ticket ID.")

        woken_tickets: list[str] = []
        woken_fog: list[str] = []

        woken_tickets.extend(ticket_service.wake_by_target(session, until_kind=UntilKind.TICKET, until_target=cleaned))
        woken_fog.extend(fog_service.wake_by_target(session, until_kind=UntilKind.TICKET, until_target=cleaned))

        norm_phase = normalize_slug(cleaned)
        if norm_phase:
            for tid in ticket_service.wake_by_target(session, until_kind=UntilKind.PHASE, until_target=norm_phase):
                if tid not in woken_tickets:
                    woken_tickets.append(tid)
            for fid in fog_service.wake_by_target(session, until_kind=UntilKind.PHASE, until_target=norm_phase):
                if fid not in woken_fog:
                    woken_fog.append(fid)

        return PhaseThawResult(
            slug=room_row.slug,
            target=cleaned,
            woken_tickets=woken_tickets,
            woken_fog=woken_fog,
        )

    def get_phase_history(
        self: RoomService,
        session: Session,
        *,
        limit: int = 10,
    ) -> PhaseHistoryResult:
        """Return up to `limit` most recent phase transitions ordered newest-first."""
        if limit < 1:
            raise ValidationError("Limit must be at least 1.", hint="Pass `--limit 10`.")
        room_row = self._require_room_row(session)
        rows = room_repository.list_recent_phase_history(session, limit=limit)
        return PhaseHistoryResult(
            slug=room_row.slug,
            transitions=[self._to_phase_transition(row) for row in rows],
        )

    def build_resume_pack(self: RoomService, session: Session, *, full: bool = False) -> ResumePayload:
        """Build the `wr resume` pack: ready tickets as lines, other tickets as counts, history folded per phase."""
        room_row = self._require_room_row(session)
        active_stubs = ticket_service.list_active_ticket_stubs(session)
        open_count = sum(1 for stub in active_stubs if stub.status == TicketStatus.OPEN)
        in_progress_count = len(active_stubs) - open_count
        ready = ticket_service.find_unblocked_ready_tickets(session).tickets
        deferred_tickets = ticket_service.list_deferred_tickets(session)

        frontier_bullets = self._extract_frontier_bullets(room_row.frontier)
        active_decisions = decision_service.list_active_decision_stubs(
            session, limit=None if full else _MAX_RESUME_DECISIONS
        )
        active_decision_total = decision_service.count_active_decisions(session)
        all_history = room_repository.list_recent_phase_history(session, limit=None)
        all_open_fog = fog_service.list_open_fog(session).items

        deferred_by_target: dict[str, int] = {}
        for item in [*deferred_tickets, *fog_service.list_deferred_fog(session)]:
            key = item.until_target or "unassigned"
            deferred_by_target[key] = deferred_by_target.get(key, 0) + 1

        hidden: dict[str, int] = {}

        def cap(items: list[T], limit: int, key: str) -> list[T]:
            if full or len(items) <= limit:
                return items
            hidden[key] = len(items) - limit
            return items[:limit]

        if not full and active_decision_total > len(active_decisions):
            hidden["active_decisions"] = active_decision_total - len(active_decisions)
        payload = ResumePayload(
            slug=room_row.slug,
            destination=room_row.destination,
            phase=room_row.phase,
            goal=room_row.goal,
            frontier=cap(frontier_bullets, _MAX_RESUME_FRONTIER_BULLETS, "frontier"),
            frontier_total=len(frontier_bullets),
            ready_tickets=cap(ready, _MAX_RESUME_READY, "ready_tickets"),
            ready_total=len(ready),
            in_progress_count=in_progress_count,
            blocked_count=open_count - len(ready),
            deferred_ticket_count=len(deferred_tickets),
            active_decisions=active_decisions,
            active_decision_total=active_decision_total,
            rules=rule_service.list_active_rules_for_scope(session, RuleScope.ALL),
            phase_history=[
                self._to_phase_transition(row) for row in cap(all_history, _MAX_RESUME_PHASE_HISTORY, "phase_history")
            ],
            phase_history_total=len(all_history),
            open_fog=cap(all_open_fog, _MAX_RESUME_OPEN_FOG, "open_fog"),
            total_open_fog_count=len(all_open_fog),
            deferred_total_count=sum(deferred_by_target.values()),
            deferred_by_target=deferred_by_target,
            done_by_phase=self._done_by_phase(session, current_phase=room_row.phase),
            out_of_scope_count=out_service.count_out(session),
        )
        payload.hidden = hidden
        payload.next_cmd = f"wr resume -r {room_row.slug} --full" if hidden else None
        return payload

    def _done_by_phase(self: RoomService, session: Session, *, current_phase: str) -> list[PhaseDone]:
        """One entry per phase with closed tickets / resolved fog, in phase order; current phase last."""
        ticket_counts = ticket_service.count_closed_by_fold(session)
        fog_counts = fog_service.count_resolved_by_fold(session)
        order = {row.slug: row.ord for row in room_repository.list_phases(session)}
        folded = sorted(
            {key for key in [*ticket_counts, *fog_counts] if key is not None},
            key=lambda slug: (order.get(slug, -1), slug),
        )
        done = [
            PhaseDone(phase=slug, tickets=ticket_counts.get(slug, 0), fog=fog_counts.get(slug, 0)) for slug in folded
        ]
        if ticket_counts.get(None) or fog_counts.get(None):
            done.append(
                PhaseDone(
                    phase=current_phase,
                    tickets=ticket_counts.get(None, 0),
                    fog=fog_counts.get(None, 0),
                    current=True,
                )
            )
        return done

    def get_room(self: RoomService, session: Session) -> Room:
        """Return the current room metadata model."""
        return self._to_room_model(self._require_room_row(session))

    def backfill_destination_history(self: RoomService, session: Session) -> bool:
        """Seed `destination_history` from the current destination when the table is empty (idempotent)."""
        if room_repository.list_destination_history(session):
            return False
        room_row = room_repository.get_primary_room(session)
        if room_row is None:
            return False
        destination = room_row.destination.strip()
        if not destination:
            return False
        stamp = room_row.created_at or utc_now_iso()
        room_repository.append_destination(session, destination=destination, set_at=stamp)
        return True

    def set_room_destination(self: RoomService, session: Session, *, destination: str) -> Room:
        """Update destination and append prior value to destination history."""
        clean = destination.strip()
        if not clean:
            raise ValidationError(
                "Destination cannot be empty.",
                hint='Pass `wr room destination -r <slug> "New objective"`.',
            )
        room_row = self._require_room_row(session)
        now = utc_now_iso()
        previous = room_row.destination.strip()
        if previous and previous != clean:
            room_repository.append_destination(session, destination=previous, set_at=now)
        room_row.destination = clean
        room_row.updated_at = now
        saved = room_repository.save_row(session, room_row)
        return self._to_room_model(saved)

    def get_room_show(self: RoomService, session: Session) -> RoomShowResult:
        """Return room metadata including destination history and active rules."""
        room_row = self._require_room_row(session)
        history_rows = room_repository.list_destination_history(session)
        active_rules = rule_service.list_rules(session).rules
        return RoomShowResult(
            room=self._to_room_model(room_row),
            destination_history=[
                DestinationEntry(id=int(row.id or 0), destination=row.destination, set_at=row.set_at)
                for row in history_rows
            ],
            rules=active_rules,
        )

    def add_doc(
        self: RoomService,
        session: Session,
        *,
        doc_id: str,
        kind: DocKind,
        title: str,
        body: str,
    ) -> DocWriteResult:
        """Create a document and extract links with full awareness of existing ticket IDs."""
        return doc_service.add_doc(
            session,
            doc_id=doc_id,
            kind=kind,
            title=title,
            body=body,
            known_ticket_ids=ticket_service.list_all_ticket_public_ids(session),
        )

    def update_doc(
        self: RoomService,
        session: Session,
        *,
        doc_id: str,
        body: str | None = None,
        title: str | None = None,
    ) -> DocWriteResult:
        """Update a document and rebuild links with full awareness of existing ticket IDs."""
        return doc_service.update_doc(
            session,
            doc_id=doc_id,
            body=body,
            title=title,
            known_ticket_ids=ticket_service.list_all_ticket_public_ids(session),
        )

    def search_knowledge(
        self: RoomService,
        session: Session,
        *,
        query: str,
        kind: str | None = None,
        history: bool = False,
        limit: int = 5,
    ) -> SearchResult:
        """Unified search across docs, decisions, tickets, fog, and out_of_scope with live hydration."""
        cleaned_query = query.strip()
        if not cleaned_query:
            raise ValidationError(
                "Search query cannot be empty.",
                hint='Pass a keyword or identifier, e.g. `wr search "tokenizer"`.',
            )
        if limit < 1:
            raise ValidationError("Search limit must be at least 1.", hint="Pass `--limit 5`.")

        kind_filter = self._parse_search_kind(kind)
        ranked_hits = self._collect_ranked_search_hits(
            session,
            query=cleaned_query,
            kind_filter=kind_filter,
            include_history=history,
            limit=max(limit, _SEARCH_TOTAL_CAP),
        )
        folded: list[FoldedMatches] = []
        if not history:
            folded = self._folded_matches(session, query=cleaned_query, kind_filter=kind_filter)
        return SearchResult(
            query=cleaned_query,
            kind_filter=kind_filter,
            include_history=history,
            hits=[item.hit for item in ranked_hits[:limit]],
            total_hits=len(ranked_hits),
            folded=folded,
        )

    def _folded_matches(
        self: RoomService,
        session: Session,
        *,
        query: str,
        kind_filter: SearchResultKind | None,
    ) -> list[FoldedMatches]:
        """Count folded tickets / fog matching `query`, one entry per phase in phase order."""
        ticket_counts: dict[str, int] = {}
        fog_counts: dict[str, int] = {}
        if kind_filter in (None, SearchResultKind.TICKET):
            ticket_counts = ticket_service.count_folded_matches(session, query=query)
        if kind_filter in (None, SearchResultKind.FOG):
            fog_counts = fog_service.count_folded_matches(session, query=query)
        order = {row.slug: row.ord for row in room_repository.list_phases(session)}
        phases = sorted({*ticket_counts, *fog_counts}, key=lambda slug: (order.get(slug, -1), slug))
        return [
            FoldedMatches(phase=slug, tickets=ticket_counts.get(slug, 0), fog=fog_counts.get(slug, 0))
            for slug in phases
        ]

    def read_entity(
        self: RoomService,
        session: Session,
        *,
        target: str,
        outline: bool = False,
        section: str | None = None,
        links: bool = False,
        history: bool = False,
        full: bool = False,
    ) -> ReadEntityResult:
        """Read a single doc, decision (with conflicts/supersession), ticket (with rules), or artifact links."""
        clean_target = target.strip()
        if not clean_target:
            raise ValidationError(
                "Target identifier cannot be empty.",
                hint="Pass a doc ID, ticket public_id, or decision ID (e.g. `wr read D1`).",
            )

        doc = doc_service.get_doc(session, clean_target)
        if doc is not None:
            if section is not None:
                res = doc_service.read_doc_section(session, doc.doc_id, section)
            elif outline:
                res = doc_service.read_doc_outline(session, doc.doc_id)
            else:
                res = doc_service.read_doc_smart(session, doc.doc_id, full=full)
            if links:
                res.links = self.get_entity_links(session, target=doc.doc_id)
            return res

        if outline or section is not None:
            raise NotFoundError(
                f"Document '{clean_target}' not found.",
                hint="Run `wr search <query>` to locate the document ID.",
            )

        dec_result = decision_service.get_decision_read_result(session, clean_target, include_history=history)
        if dec_result is not None:
            if links:
                dec_result.links = self.get_entity_links(session, target=dec_result.decision.id)
            return dec_result

        ticket_result = ticket_service.get_ticket_read_result(session, clean_target, include_history=history)
        if ticket_result is not None:
            if links:
                ticket_result.links = self.get_entity_links(session, target=ticket_result.ticket.public_id)
            return ticket_result

        if links:
            artifact = artifact_service.get_artifact(session, clean_target)
            if artifact is not None:
                return self.get_entity_links(session, target=artifact.artifact_id)

        raise NotFoundError(
            f"Entity '{clean_target}' not found (checked docs, decisions, and tickets).",
            hint="Run `wr search <query>` or `wr resume` to inspect available IDs.",
        )

    def read_entities(
        self: RoomService,
        session: Session,
        *,
        targets: list[str],
        outline: bool = False,
        section: str | None = None,
        links: bool = False,
        history: bool = False,
        full: bool = False,
    ) -> ReadEntityResult | BatchReadResult:
        """Read one or more targets, expanding inclusive `D#..D#` decision ranges and skipping missing range IDs."""
        if not targets:
            raise ValidationError(
                "At least one target is required.",
                hint="Example: `wr read D1 -r alpha` or `wr read D10..D20 -r alpha`.",
            )

        if len(targets) == 1 and not _DECISION_RANGE_RE.match(targets[0].strip()):
            return self.read_entity(
                session,
                target=targets[0],
                outline=outline,
                section=section,
                links=links,
                history=history,
                full=full,
            )

        items: list[ReadEntityResult] = []
        seen_keys: set[tuple[str, str]] = set()
        for raw in targets:
            cleaned = raw.strip()
            range_match = _DECISION_RANGE_RE.match(cleaned)
            if range_match:
                start_num = int(range_match.group(1))
                end_num = int(range_match.group(2))
                if start_num > end_num:
                    raise ValidationError(
                        f"Invalid decision range '{cleaned}': start exceeds end.",
                        hint=f"Try `D{end_num}..D{start_num}`.",
                    )
                for num in range(start_num, end_num + 1):
                    dec_id = f"D{num}"
                    if ("decision", dec_id) in seen_keys:
                        continue
                    dec_res = decision_service.get_decision_read_result(session, dec_id, include_history=history)
                    if dec_res is None:
                        continue
                    if links:
                        dec_res.links = self.get_entity_links(session, target=dec_id)
                    seen_keys.add(("decision", dec_id))
                    items.append(dec_res)
            else:
                res = self.read_entity(
                    session,
                    target=cleaned,
                    outline=outline,
                    section=section,
                    links=links,
                    history=history,
                    full=full,
                )
                items.append(res)

        return BatchReadResult(targets=targets, items=items)

    def get_entity_links(self: RoomService, session: Session, *, target: str) -> LinksResult:
        """Return outbound and inbound cross-entity links for a doc, decision, ticket, or artifact."""
        clean_target = target.strip()
        resolved_kind, resolved_id, extra_aliases = self._resolve_link_target(session, clean_target)

        outbound, outbound_seen, inbound, inbound_seen = self._collect_table_links(
            session,
            lookup_keys=[(resolved_kind, resolved_id), *extra_aliases],
        )
        if resolved_kind == EntityKind.TICKET:
            self._append_ticket_edge_links(
                session,
                ticket_public_id=resolved_id,
                outbound=outbound,
                outbound_seen=outbound_seen,
                inbound=inbound,
                inbound_seen=inbound_seen,
            )

        capped_outbound = outbound[:_MAX_LINKS_RETURNED]
        remaining = _MAX_LINKS_RETURNED - len(capped_outbound)
        capped_inbound = inbound[:remaining]
        return LinksResult(
            target_kind=resolved_kind,
            target_id=resolved_id,
            outbound=capped_outbound,
            inbound=capped_inbound,
            total_count=len(capped_outbound) + len(capped_inbound),
        )

    def backup_room(
        self: RoomService,
        target: RoomTarget,
        *,
        destination_path: Path | None = None,
    ) -> BackupResult:
        """Checkpoint WAL and write an integrity-safe backup copy of `warroom.db`."""
        backup_dest = destination_path if destination_path is not None else (target.room_dir / "warroom.db.bak")
        written_path = checkpoint_and_copy_database(target.db_path, backup_dest)
        return BackupResult(
            slug=target.slug,
            source_db=str(target.db_path),
            backup_path=str(written_path),
            size_bytes=written_path.stat().st_size,
        )

    def export_room_summary(
        self: RoomService,
        session: Session,
        *,
        out_path: Path | None = None,
    ) -> RoomExportPayload:
        """Build the JSON room export containing metadata, active decisions, and open ticket index."""
        room_row = self._require_room_row(session)
        payload = RoomExportPayload(
            room=self._to_room_model(room_row),
            active_decisions=decision_service.list_active_decisions(session),
            open_tickets=ticket_service.list_active_ticket_stubs(session),
        )
        if out_path is not None:
            resolved = out_path.expanduser().resolve()
            resolved.parent.mkdir(parents=True, exist_ok=True)
            with resolved.open("w", encoding="utf-8") as handle:
                handle.write(payload.model_dump_json(indent=2) + "\n")
        return payload

    def export_design_markdown(
        self: RoomService,
        session: Session,
        *,
        out_path: Path | None = None,
    ) -> DesignExportResult:
        """Render all active `kind='design'` docs into one clean Markdown document."""
        room_row = self._require_room_row(session)
        design_docs = doc_service.list_active_design_docs(session)
        if not design_docs:
            raise NotFoundError(
                f"No active design documents found in room '{room_row.slug}'.",
                hint='Add one with `wr doc add design/v1 --kind design --title "Design" --file ...`.',
            )

        blocks: list[str] = []
        for doc in design_docs:
            body_trimmed = doc.body.strip()
            if body_trimmed.startswith("# "):
                blocks.append(body_trimmed)
            else:
                blocks.append(f"# {doc.title}\n\n{body_trimmed}" if body_trimmed else f"# {doc.title}")
        rendered = "\n\n---\n\n".join(blocks).rstrip() + "\n"

        written_out: str | None = None
        if out_path is not None:
            resolved = out_path.expanduser().resolve()
            resolved.parent.mkdir(parents=True, exist_ok=True)
            with resolved.open("w", encoding="utf-8") as handle:
                handle.write(rendered)
            written_out = str(resolved)

        return DesignExportResult(
            slug=room_row.slug,
            doc_count=len(design_docs),
            out_path=written_out,
            markdown=rendered,
        )

    def _collect_ranked_search_hits(
        self: RoomService,
        session: Session,
        *,
        query: str,
        kind_filter: SearchResultKind | None,
        include_history: bool,
        limit: int,
    ) -> list[RankedSearchHit]:
        """Dispatch search across requested modules with live hydration and merge by rank."""
        if kind_filter == SearchResultKind.DOC:
            return doc_service.search_sections(
                session, query=query, kind=None, limit=limit, include_history=include_history
            )
        if kind_filter in (SearchResultKind.RESEARCH, SearchResultKind.NOTE, SearchResultKind.DESIGN):
            return doc_service.search_sections(
                session,
                query=query,
                kind=DocKind(kind_filter.value),
                limit=limit,
                include_history=include_history,
            )
        if kind_filter == SearchResultKind.DECISION:
            return decision_service.search_decisions(session, query=query, limit=limit, include_history=include_history)
        if kind_filter == SearchResultKind.TICKET:
            return ticket_service.search_tickets(session, query=query, limit=limit, include_history=include_history)
        if kind_filter == SearchResultKind.FOG:
            return fog_service.search_fog(session, query=query, limit=limit, include_history=include_history)
        if kind_filter == SearchResultKind.OUT:
            return list(out_service.search_out(session, query=query, limit=limit))

        channel_results: list[tuple[float, list[RankedSearchHit]]] = [
            (
                0.004,
                decision_service.search_decisions(session, query=query, limit=limit, include_history=include_history),
            ),
            (0.003, list(out_service.search_out(session, query=query, limit=limit))),
            (
                0.002,
                fog_service.search_fog(session, query=query, limit=limit, include_history=include_history),
            ),
            (
                0.001,
                ticket_service.search_tickets(session, query=query, limit=limit, include_history=include_history),
            ),
            (
                0.0,
                doc_service.search_sections(
                    session, query=query, kind=None, limit=limit, include_history=include_history
                ),
            ),
        ]
        # Fuse per-channel ranks via Reciprocal Rank Fusion so large doc tables do not drown
        # smaller authority tables (decisions, out, fog, tickets) due to BM25 IDF scaling.
        fused: list[RankedSearchHit] = []
        for channel_bonus, hits in channel_results:
            for idx, item in enumerate(hits):
                fused_rank = item.rank if item.rank <= -1000.0 else -(1.0 / (10.0 + idx)) - channel_bonus
                fused.append(RankedSearchHit(hit=item.hit, rank=fused_rank))
        fused.sort(key=lambda item: (item.rank, item.hit.id, item.hit.section_id or 0))
        return fused[:limit]

    def _collect_table_links(
        self: RoomService,
        session: Session,
        *,
        lookup_keys: list[tuple[EntityKind, str]],
    ) -> tuple[list[LinkEntry], set[LinkKey], list[LinkEntry], set[LinkKey]]:
        """Gather deduplicated outbound and inbound links across canonical and alias entity keys."""
        outbound: list[LinkEntry] = []
        inbound: list[LinkEntry] = []
        outbound_seen: set[LinkKey] = set()
        inbound_seen: set[LinkKey] = set()

        for lookup_kind, lookup_id in lookup_keys:
            out_batch, in_batch = doc_service.list_links_for_entity(
                session,
                entity_kind=lookup_kind,
                entity_id=lookup_id,
                cap=_MAX_LINKS_RETURNED,
            )
            self._extend_unique_links(outbound, outbound_seen, out_batch)
            self._extend_unique_links(inbound, inbound_seen, in_batch)

        return outbound, outbound_seen, inbound, inbound_seen

    def _append_ticket_edge_links(
        self: RoomService,
        session: Session,
        *,
        ticket_public_id: str,
        outbound: list[LinkEntry],
        outbound_seen: set[LinkKey],
        inbound: list[LinkEntry],
        inbound_seen: set[LinkKey],
    ) -> None:
        """Append directed `ticket_edges` touching `ticket_public_id` into outbound/inbound lists."""
        for edge in ticket_service.list_all_ticket_edges(session):
            link_type = LinkType.BLOCKS if edge.edge_type == TicketEdgeType.BLOCKS else LinkType.REF
            entry = LinkEntry(
                src_kind=EntityKind.TICKET,
                src_id=edge.from_public_id,
                dst_kind=EntityKind.TICKET,
                dst_id=edge.to_public_id,
                link_type=link_type,
            )
            if edge.from_public_id == ticket_public_id:
                self._extend_unique_links(outbound, outbound_seen, [entry])
            elif edge.to_public_id == ticket_public_id:
                self._extend_unique_links(inbound, inbound_seen, [entry])

    def _resolve_link_target(
        self: RoomService,
        session: Session,
        clean_target: str,
    ) -> tuple[EntityKind, str, list[tuple[EntityKind, str]]]:
        """Identify which entity a `--links` target refers to, plus any path/ID aliases."""
        doc = doc_service.get_doc(session, clean_target)
        if doc is not None:
            return EntityKind.DOC, doc.doc_id, []

        decision = decision_service.get_decision_by_id(session, clean_target)
        if decision is not None:
            return EntityKind.DECISION, decision.id, []

        ticket = ticket_service.get_ticket_by_public_id(session, clean_target)
        if ticket is not None:
            return EntityKind.TICKET, ticket.public_id, [(EntityKind.DOC, ticket.public_id)]

        artifact = artifact_service.get_artifact(session, clean_target)
        if artifact is not None:
            aliases = [(EntityKind.ARTIFACT, artifact.rel_path)] if artifact.rel_path != artifact.artifact_id else []
            return EntityKind.ARTIFACT, artifact.artifact_id, aliases

        raise NotFoundError(
            f"Entity '{clean_target}' not found (checked docs, decisions, tickets, and artifacts).",
            hint="Run `wr search <query>` or `wr resume` to see valid identifiers.",
        )

    def _require_room_row(self: RoomService, session: Session) -> RoomRow:
        """Fetch the single room metadata row or raise `NotFoundError`."""
        row = room_repository.get_primary_room(session)
        if row is None:
            raise NotFoundError(
                "Room metadata row is missing from this database.",
                hint="Initialize the room with `wr room init <slug> --destination ...`.",
            )
        return row

    @staticmethod
    def _parse_search_kind(kind: str | None) -> SearchResultKind | None:
        """Validate an optional `--kind` filter string into `SearchResultKind`."""
        if kind is None:
            return None
        cleaned = kind.strip().lower()
        if not cleaned:
            return None
        try:
            return SearchResultKind(cleaned)
        except ValueError as exc:
            raise ValidationError(
                f"Unknown search kind '{cleaned}'.",
                hint="Use one of: doc, decision, fog, ticket, out.",
            ) from exc

    @staticmethod
    def _extend_unique_links(target: list[LinkEntry], seen: set[LinkKey], items: list[LinkEntry]) -> None:
        """Append link entries not yet in `seen` to `target` in order."""
        for item in items:
            key = (item.src_kind, item.src_id, item.dst_kind, item.dst_id, item.link_type)
            if key in seen:
                continue
            seen.add(key)
            target.append(item)

    @staticmethod
    def _extract_frontier_bullets(frontier_text: str) -> list[str]:
        """Parse non-empty bullet lines from `room.frontier` (empty when unset)."""
        bullets: list[str] = []
        for raw_line in frontier_text.splitlines():
            cleaned = raw_line.strip().lstrip("-* ").strip()
            if cleaned:
                bullets.append(cleaned)
        return bullets

    @staticmethod
    def _to_room_model(row: RoomRow) -> Room:
        """Convert a `RoomRow` persistence record into a Pydantic `Room` model."""
        return Room(
            slug=row.slug,
            destination=row.destination,
            frontier=row.frontier,
            phase=row.phase,
            goal=row.goal,
            notes=row.notes,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    @staticmethod
    def _to_phase_transition(row: PhaseHistoryRow) -> PhaseTransition:
        """Convert a `PhaseHistoryRow` persistence record into a Pydantic `PhaseTransition`."""
        return PhaseTransition(
            id=int(row.id or 0),
            phase=row.phase,
            goal=row.goal,
            note=row.note,
            set_at=row.set_at,
        )


room_service = RoomService()
