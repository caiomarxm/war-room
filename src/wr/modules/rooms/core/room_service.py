"""Stateless domain service for rooms, phases, resume, search, read, links, backup, and export."""

from __future__ import annotations

import re
from pathlib import Path

from sqlmodel import Session

from wr.commons.errors import NotFoundError, ValidationError
from wr.commons.types import (
    DocKind,
    EntityKind,
    LinkType,
    SearchResultKind,
    TicketEdgeType,
    TicketStatus,
    utc_now_iso,
)
from wr.database.engine import checkpoint_and_copy_database, create_war_room_engine, ensure_database_ready
from wr.database.session import open_session
from wr.modules.artifacts.public import artifact_service
from wr.modules.decisions.public import DecisionReadResult, decision_service
from wr.modules.docs.public import (
    DocFullResult,
    DocOutlineResult,
    DocSectionResult,
    DocWriteResult,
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
    DesignExportResult,
    InitRoomResult,
    PhaseHistoryResult,
    PhaseSetResult,
    PhaseTransition,
    ResumePayload,
    Room,
    RoomExportPayload,
    RoomListResult,
    RoomShowResult,
    RoomSummary,
    RoomTarget,
)
from wr.modules.rooms.database.room_repository import room_repository
from wr.modules.rooms.database.tables import PhaseHistoryRow, RoomRow
from wr.modules.tickets.public import TicketReadResult, ticket_service
from wr.settings import WarRoomSettings

_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_MAX_RESUME_FRONTIER_BULLETS = 8
_MAX_RESUME_OPEN_FOG = 8
_MAX_RESUME_DECISIONS = 15
_MAX_RESUME_PHASE_HISTORY = 3
_MAX_LINKS_RETURNED = 30
LinkKey = tuple[EntityKind, str, EntityKind, str, LinkType]


class RoomService:
    """Stateless orchestrator for room lifecycle, targeting, resume packs, search/read/links, backup, and export."""

    def ensure_room_in_session(
        self: RoomService,
        session: Session,
        *,
        slug: str,
        destination: str = "",
        goal: str = "",
        notes: str = "",
    ) -> Room:
        """Return the existing primary room row in `session`, or insert a fresh one for `slug`."""
        existing_row = room_repository.get_by_slug(session, slug) or room_repository.get_primary_room(session)
        if existing_row is not None:
            if notes.strip() and not existing_row.notes:
                existing_row.notes = notes.strip()
                room_repository.save_row(session, existing_row)
            return self._to_room_model(existing_row)

        now = utc_now_iso()
        clean_destination = destination.strip()
        created_row = room_repository.save_row(
            session,
            RoomRow(
                slug=slug,
                destination=clean_destination,
                frontier="",
                phase="explore",
                goal=goal.strip(),
                notes=notes.strip(),
                created_at=now,
                updated_at=now,
            ),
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
        notes: str = "",
    ) -> InitRoomResult:
        """Create `.war-rooms/<slug>/`, `prototypes/`, `artifacts/`, and `warroom.db` idempotently."""
        clean_slug = slug.strip()
        if not _SLUG_RE.match(clean_slug):
            raise ValidationError(
                f"Invalid room slug '{slug}'.",
                hint="Use letters, digits, dashes, underscores, or dots (e.g. `wr init my-project`).",
            )

        room_dir = settings.room_dir(clean_slug)
        prototypes_dir = room_dir / "prototypes"
        artifacts_dir = room_dir / "artifacts"
        db_path = settings.room_db_path(clean_slug)

        already_existed = db_path.is_file()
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
                    notes=notes,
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
                    hint="Run `wr init <slug>` to create your first war room.",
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
                hint = f"Available rooms: {slug_list}. Or create it with `wr init {chosen_slug}`."
            else:
                hint = f"Create it with `wr init {chosen_slug}`."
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

    def set_phase(
        self: RoomService,
        session: Session,
        *,
        phase: str,
        goal: str | None = None,
        note: str = "",
        frontier: str | None = None,
    ) -> PhaseSetResult:
        """Update the room's active phase/goal and append an audit row to `phase_history`."""
        clean_phase = phase.strip()
        if not clean_phase:
            raise ValidationError(
                "Phase name cannot be empty.",
                hint='Pass `--phase explore|design|build|validate` (e.g. `wr phase set --phase build --goal "Ship"`).',
            )

        room_row = self._require_room_row(session)
        now = utc_now_iso()
        room_row.phase = clean_phase
        if goal is not None:
            room_row.goal = goal.strip()
        if frontier is not None:
            room_row.frontier = frontier.strip()
        room_row.updated_at = now
        room_repository.save_row(session, room_row)

        transition = room_repository.append_phase_transition(
            session,
            PhaseHistoryRow(
                phase=clean_phase,
                goal=room_row.goal,
                note=note.strip(),
                set_at=now,
            ),
        )
        return PhaseSetResult(
            slug=room_row.slug,
            phase=room_row.phase,
            goal=room_row.goal,
            note=transition.note,
            transition_id=int(transition.id or 0),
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
        """Build the cold-start `wr resume` orientation pack from room, tickets, decisions, and history."""
        room_row = self._require_room_row(session)
        active_stubs = ticket_service.list_active_ticket_stubs(session)
        open_tickets = [stub for stub in active_stubs if stub.status == TicketStatus.OPEN]
        in_progress_tickets = [stub for stub in active_stubs if stub.status == TicketStatus.IN_PROGRESS]
        decision_limit = None if full else _MAX_RESUME_DECISIONS
        history_limit = None if full else _MAX_RESUME_PHASE_HISTORY
        active_decisions = decision_service.list_active_decision_stubs(session, limit=decision_limit)
        history_rows = room_repository.list_recent_phase_history(session, limit=history_limit)
        ready_result = ticket_service.find_unblocked_ready_tickets(session)
        suggested_next = ready_result.tickets[0] if ready_result.tickets else None

        frontier_bullets = self._extract_frontier_bullets(
            room_row.frontier,
            goal=room_row.goal,
            destination=room_row.destination,
            open_count=len(open_tickets),
            in_progress_count=len(in_progress_tickets),
        )

        fog_limit = None if full else _MAX_RESUME_OPEN_FOG
        open_fog = fog_service.list_open_fog(session).items
        if fog_limit is not None:
            open_fog = open_fog[:fog_limit]
        out_count = out_service.count_out(session)

        return ResumePayload(
            slug=room_row.slug,
            destination=room_row.destination,
            notes=room_row.notes,
            phase=room_row.phase,
            goal=room_row.goal,
            frontier=frontier_bullets[:_MAX_RESUME_FRONTIER_BULLETS],
            open_tickets=open_tickets,
            in_progress_tickets=in_progress_tickets,
            active_decisions=active_decisions,
            phase_history=[self._to_phase_transition(row) for row in history_rows],
            suggested_next_ticket=suggested_next,
            open_fog=open_fog,
            out_of_scope_count=out_count,
        )

    def set_room_notes(self: RoomService, session: Session, *, notes: str) -> Room:
        """Replace the room notes field (not stored as a doc)."""
        room_row = self._require_room_row(session)
        room_row.notes = notes.strip()
        room_row.updated_at = utc_now_iso()
        saved = room_repository.save_row(session, room_row)
        return self._to_room_model(saved)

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
        """Return room metadata including destination history."""
        from wr.modules.rooms.core.models import DestinationEntry

        room_row = self._require_room_row(session)
        history_rows = room_repository.list_destination_history(session)
        return RoomShowResult(
            room=self._to_room_model(room_row),
            destination_history=[
                DestinationEntry(id=int(row.id or 0), destination=row.destination, set_at=row.set_at)
                for row in history_rows
            ],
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
        limit: int = 5,
    ) -> SearchResult:
        """Search active document sections and active decisions across modules via Porter FTS5 + boost."""
        cleaned_query = query.strip()
        if not cleaned_query:
            raise ValidationError(
                "Search query cannot be empty.",
                hint='Pass a keyword or doc slug, e.g. `wr search "tokenizer"`.',
            )
        if limit < 1:
            raise ValidationError("Search limit must be at least 1.", hint="Pass `--limit 5`.")

        kind_filter = self._parse_search_kind(kind)
        ranked_hits = self._collect_ranked_search_hits(
            session,
            query=cleaned_query,
            kind_filter=kind_filter,
            limit=limit,
        )
        return SearchResult(
            query=cleaned_query,
            kind_filter=kind_filter,
            hits=[item.hit for item in ranked_hits],
        )

    def read_entity(
        self: RoomService,
        session: Session,
        *,
        target: str,
        outline: bool = False,
        section: str | None = None,
    ) -> DocFullResult | DocOutlineResult | DocSectionResult | DecisionReadResult | TicketReadResult:
        """Read a document (full, outline, or single section), decision (`D#`), or ticket (`public_id`)."""
        clean_target = target.strip()
        if not clean_target:
            raise ValidationError(
                "Target identifier cannot be empty.",
                hint="Pass a doc ID, ticket public_id, or decision ID (e.g. `wr read D1`).",
            )

        doc = doc_service.get_doc(session, clean_target)
        if doc is not None:
            if section is not None:
                return doc_service.read_doc_section(session, doc.doc_id, section)
            if outline:
                return doc_service.read_doc_outline(session, doc.doc_id)
            return doc_service.read_doc_full(session, doc.doc_id)

        if outline or section is not None:
            raise NotFoundError(
                f"Document '{clean_target}' not found.",
                hint="Run `wr search <query>` to locate the document ID.",
            )

        decision = decision_service.get_decision_by_id(session, clean_target)
        if decision is not None:
            return DecisionReadResult(decision=decision)

        ticket = ticket_service.get_ticket_by_public_id(session, clean_target)
        if ticket is not None:
            return TicketReadResult(ticket=ticket)

        raise NotFoundError(
            f"Entity '{clean_target}' not found (checked docs, decisions, and tickets).",
            hint="Run `wr search <query>` or `wr resume` to inspect available IDs.",
        )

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
                hint='Add one with `wr doc add --doc-id design/v1 --kind design --title "Design" --file ...`.',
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
        limit: int,
    ) -> list[RankedSearchHit]:
        """Dispatch search across docs and/or decisions modules and merge by rank."""
        if kind_filter == SearchResultKind.DECISION:
            return decision_service.search_decisions(session, query=query, limit=limit)
        if kind_filter is not None:
            return doc_service.search_sections(session, query=query, kind=DocKind(kind_filter.value), limit=limit)

        combined = doc_service.search_sections(session, query=query, kind=None, limit=limit) + (
            decision_service.search_decisions(session, query=query, limit=limit)
        )
        combined.sort(key=lambda item: (item.rank, item.hit.id, item.hit.section_id or 0))
        return combined[:limit]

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
        """Identify which entity a `wr links` argument refers to, plus any path/ID aliases."""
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
                hint="Initialize the room with `wr init <slug>`.",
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
                hint="Use one of: research, note, design, decision.",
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
    def _detect_slug_from_cwd(settings: WarRoomSettings, *, cwd: Path | None) -> str | None:
        """If `cwd` lies inside `<wr_home>/.war-rooms/<slug>/...`, return `<slug>`."""
        current = (cwd or Path.cwd()).resolve()
        war_rooms_root = settings.war_rooms_dir.resolve()
        try:
            rel = current.relative_to(war_rooms_root)
        except ValueError:
            return None
        if not rel.parts:
            return None
        return rel.parts[0]

    @staticmethod
    def _extract_frontier_bullets(
        frontier_text: str,
        *,
        goal: str,
        destination: str,
        open_count: int,
        in_progress_count: int,
    ) -> list[str]:
        """Parse up to 8 bullet lines from `room.frontier`, or synthesize concise fallback bullets."""
        bullets: list[str] = []
        for raw_line in frontier_text.splitlines():
            cleaned = raw_line.strip().lstrip("-* ").strip()
            if cleaned:
                bullets.append(cleaned)
        if bullets:
            return bullets[:_MAX_RESUME_FRONTIER_BULLETS]

        fallback: list[str] = []
        if goal:
            fallback.append(f"Goal: {goal}")
        if destination:
            fallback.append(f"Destination: {destination}")
        fallback.append(f"Work: {open_count} open, {in_progress_count} in progress")
        return fallback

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
