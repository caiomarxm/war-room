"""Stateless domain service implementing `wr cleanse` reachability and safe prototype pruning."""

from __future__ import annotations

import shutil
from collections import defaultdict, deque
from datetime import UTC, datetime
from pathlib import Path

from sqlmodel import Session

from wr.commons.errors import StorageError
from wr.commons.formatting import format_byte_size
from wr.commons.types import (
    ArtifactKind,
    ArtifactStatus,
    CleanseMode,
    DecisionStatus,
    DocKind,
    DocStatus,
    EntityKind,
    TicketStatus,
)
from wr.modules.artifacts.public import Artifact, artifact_service
from wr.modules.decisions.public import Decision, decision_service
from wr.modules.docs.public import Doc, LinkEntry, doc_service
from wr.modules.rooms.core.models import CleanseCandidate, CleanseReport, PrototypeDiskItem
from wr.modules.tickets.public import Ticket, TicketEdge, ticket_service

NodeKey = tuple[EntityKind, str]


class CleanseService:
    """Stateless service enforcing the protection invariant and safe prototype disk cleanup."""

    def compute_protected_entity_keys(self: CleanseService, session: Session) -> set[NodeKey]:
        """Run bidirectional BFS from all protected roots across `links`, `ticket_edges`, and FKs.

        Protected roots:
        1. Tickets with status `open` or `in_progress`.
        2. Decisions with status `active`.
        3. Artifacts with status `frozen`.
        4. Documents with kind `design` and status `active`.
        """
        tickets = ticket_service.list_all_tickets(session)
        decisions = decision_service.list_all_decisions(session)
        docs = doc_service.list_all_docs(session)
        artifacts = artifact_service.list_all_artifacts(session)
        links = doc_service.list_all_links(session)
        ticket_edges = ticket_service.list_all_ticket_edges(session)
        section_doc_pairs = doc_service.list_all_section_doc_pairs(session)

        adjacency = self._build_protection_graph(
            tickets=tickets,
            decisions=decisions,
            artifacts=artifacts,
            links=links,
            ticket_edges=ticket_edges,
            section_doc_pairs=section_doc_pairs,
        )
        seeds = self._collect_protected_seeds(
            tickets=tickets,
            decisions=decisions,
            docs=docs,
            artifacts=artifacts,
        )
        return self._traverse_reachable_nodes(adjacency, seeds)

    def compute_protected_artifact_ids(self: CleanseService, session: Session) -> set[str]:
        """Return the set of `artifact_id` values currently protected from archival or removal."""
        protected = self.compute_protected_entity_keys(session)
        return {entity_id for entity_kind, entity_id in protected if entity_kind == EntityKind.ARTIFACT}

    def archive_artifact_if_unprotected(
        self: CleanseService,
        session: Session,
        identifier: str,
    ) -> Artifact:
        """Archive an artifact only if cleanse reachability confirms it is neither frozen nor protected."""
        protected_ids = self.compute_protected_artifact_ids(session)
        return artifact_service.archive_artifact(
            session,
            identifier,
            protected_artifact_ids=protected_ids,
        )

    def run_cleanse(
        self: CleanseService,
        session: Session,
        *,
        slug: str,
        room_dir: Path | None,
        apply: bool = False,
        prune_prototypes: bool = False,
        trash: bool = False,
    ) -> CleanseReport:
        """Analyze protection reachability, optionally archive safe DB rows, and optionally prune prototypes."""
        protected = self.compute_protected_entity_keys(session)
        candidates = self._find_unprotected_db_candidates(session, protected)
        all_artifacts = artifact_service.list_all_artifacts(session)

        reclaimable_prototypes, disk_orphans = self._scan_prototype_disk(
            room_dir=room_dir,
            artifacts=all_artifacts,
            protected=protected,
        )

        archived_rows: list[CleanseCandidate] = []
        pruned_paths: list[PrototypeDiskItem] = []
        trash_dir_str: str | None = None

        if apply:
            archived_rows = self._archive_db_candidates(session, candidates)

        if prune_prototypes and room_dir is not None:
            pruned_paths, trash_dir_str = self._prune_reclaimable_prototypes(
                slug=slug,
                room_dir=room_dir,
                items=reclaimable_prototypes + disk_orphans,
                use_trash=trash,
            )

        if prune_prototypes:
            mode = CleanseMode.PRUNE_PROTOTYPES
        elif apply:
            mode = CleanseMode.APPLY
        else:
            mode = CleanseMode.DRY_RUN

        return CleanseReport(
            slug=slug,
            mode=mode,
            protected_count=len(protected),
            db_candidates=[] if apply else candidates,
            archived_rows=archived_rows,
            reclaimable_prototypes=[] if prune_prototypes else reclaimable_prototypes,
            disk_orphans=[] if prune_prototypes else disk_orphans,
            pruned_paths=pruned_paths,
            trash_dir=trash_dir_str,
        )

    def _build_protection_graph(
        self: CleanseService,
        *,
        tickets: list[Ticket],
        decisions: list[Decision],
        artifacts: list[Artifact],
        links: list[LinkEntry],
        ticket_edges: list[TicketEdge],
        section_doc_pairs: list[tuple[int, str]],
    ) -> dict[NodeKey, set[NodeKey]]:
        """Build an undirected adjacency map across `links`, `ticket_edges`, sections, and foreign keys."""
        adjacency: dict[NodeKey, set[NodeKey]] = defaultdict(set)
        known_ticket_public_ids = {ticket.public_id for ticket in tickets}
        ticket_by_internal_id = {ticket.id: ticket.public_id for ticket in tickets}
        artifact_id_by_rel_path = {artifact.rel_path: artifact.artifact_id for artifact in artifacts}

        self._add_link_edges(
            adjacency,
            links=links,
            known_ticket_public_ids=known_ticket_public_ids,
            artifact_id_by_rel_path=artifact_id_by_rel_path,
        )
        self._add_structural_edges(
            adjacency,
            ticket_edges=ticket_edges,
            section_doc_pairs=section_doc_pairs,
            decisions=decisions,
            artifacts=artifacts,
            ticket_by_internal_id=ticket_by_internal_id,
        )
        return adjacency

    def _add_link_edges(
        self: CleanseService,
        adjacency: dict[NodeKey, set[NodeKey]],
        *,
        links: list[LinkEntry],
        known_ticket_public_ids: set[str],
        artifact_id_by_rel_path: dict[str, str],
    ) -> None:
        """Connect cross-entity link rows and bridge path/ticket aliases into `adjacency`."""
        for link in links:
            src_node = (link.src_kind, link.src_id)
            dst_node = (link.dst_kind, link.dst_id)
            self._connect_nodes(adjacency, src_node, dst_node)
            self._bridge_node_aliases(
                adjacency,
                src_node,
                known_ticket_public_ids=known_ticket_public_ids,
                artifact_id_by_rel_path=artifact_id_by_rel_path,
            )
            self._bridge_node_aliases(
                adjacency,
                dst_node,
                known_ticket_public_ids=known_ticket_public_ids,
                artifact_id_by_rel_path=artifact_id_by_rel_path,
            )

    def _bridge_node_aliases(
        self: CleanseService,
        adjacency: dict[NodeKey, set[NodeKey]],
        node: NodeKey,
        *,
        known_ticket_public_ids: set[str],
        artifact_id_by_rel_path: dict[str, str],
    ) -> None:
        """Connect markdown path or ticket aliases to their canonical entity node keys."""
        _, entity_id = node
        if entity_id in artifact_id_by_rel_path:
            self._connect_nodes(adjacency, node, (EntityKind.ARTIFACT, artifact_id_by_rel_path[entity_id]))
        if entity_id in known_ticket_public_ids:
            self._connect_nodes(adjacency, node, (EntityKind.TICKET, entity_id))

    def _add_structural_edges(
        self: CleanseService,
        adjacency: dict[NodeKey, set[NodeKey]],
        *,
        ticket_edges: list[TicketEdge],
        section_doc_pairs: list[tuple[int, str]],
        decisions: list[Decision],
        artifacts: list[Artifact],
        ticket_by_internal_id: dict[int, str],
    ) -> None:
        """Connect ticket edges, section-to-doc links, and foreign-key references."""
        for edge in ticket_edges:
            self._connect_nodes(
                adjacency,
                (EntityKind.TICKET, edge.from_public_id),
                (EntityKind.TICKET, edge.to_public_id),
            )

        for section_id, doc_id in section_doc_pairs:
            self._connect_nodes(adjacency, (EntityKind.SECTION, str(section_id)), (EntityKind.DOC, doc_id))

        for decision in decisions:
            ticket_pub = (
                ticket_by_internal_id.get(decision.source_ticket_id) if decision.source_ticket_id is not None else None
            )
            if ticket_pub:
                self._connect_nodes(adjacency, (EntityKind.DECISION, decision.id), (EntityKind.TICKET, ticket_pub))

        for artifact in artifacts:
            self._connect_nodes(
                adjacency,
                (EntityKind.ARTIFACT, artifact.artifact_id),
                (EntityKind.ARTIFACT, artifact.rel_path),
            )
            if artifact.linked_doc_id:
                self._connect_nodes(
                    adjacency,
                    (EntityKind.ARTIFACT, artifact.artifact_id),
                    (EntityKind.DOC, artifact.linked_doc_id),
                )

    @staticmethod
    def _collect_protected_seeds(
        *,
        tickets: list[Ticket],
        decisions: list[Decision],
        docs: list[Doc],
        artifacts: list[Artifact],
    ) -> set[NodeKey]:
        """Collect all directly protected root nodes before graph traversal."""
        seeds: set[NodeKey] = set()
        seeds.update(
            (EntityKind.TICKET, ticket.public_id)
            for ticket in tickets
            if ticket.status in (TicketStatus.OPEN, TicketStatus.IN_PROGRESS, TicketStatus.DEFERRED)
        )
        seeds.update(
            (EntityKind.DECISION, decision.id) for decision in decisions if decision.status == DecisionStatus.ACTIVE
        )
        seeds.update(
            (EntityKind.ARTIFACT, artifact.artifact_id)
            for artifact in artifacts
            if artifact.status == ArtifactStatus.FROZEN
        )
        seeds.update(
            (EntityKind.DOC, doc.doc_id)
            for doc in docs
            if doc.kind == DocKind.DESIGN and doc.status == DocStatus.ACTIVE
        )
        return seeds

    @staticmethod
    def _traverse_reachable_nodes(adjacency: dict[NodeKey, set[NodeKey]], seeds: set[NodeKey]) -> set[NodeKey]:
        """Run breadth-first search from `seeds` across `adjacency` and return all visited nodes."""
        visited: set[NodeKey] = set(seeds)
        queue: deque[NodeKey] = deque(seeds)
        while queue:
            current = queue.popleft()
            unvisited = adjacency.get(current, set()) - visited
            visited.update(unvisited)
            queue.extend(unvisited)
        return visited

    @staticmethod
    def _connect_nodes(adjacency: dict[NodeKey, set[NodeKey]], node_a: NodeKey, node_b: NodeKey) -> None:
        """Add an undirected edge between `node_a` and `node_b`."""
        adjacency[node_a].add(node_b)
        adjacency[node_b].add(node_a)

    def _find_unprotected_db_candidates(
        self: CleanseService,
        session: Session,
        protected: set[NodeKey],
    ) -> list[CleanseCandidate]:
        """Identify every safe, unprotected DB row eligible for dry-run reporting or archival."""
        candidates: list[CleanseCandidate] = []

        for ticket in ticket_service.list_all_tickets(session):
            if ticket.status == TicketStatus.CLOSED and (EntityKind.TICKET, ticket.public_id) not in protected:
                candidates.append(
                    CleanseCandidate(
                        entity_kind=EntityKind.TICKET,
                        entity_id=ticket.public_id,
                        current_status=ticket.status.value,
                        detail=ticket.title,
                    )
                )

        for decision in decision_service.list_all_decisions(session):
            if (
                decision.status in (DecisionStatus.SUPERSEDED, DecisionStatus.ARCHIVED)
                and (EntityKind.DECISION, decision.id) not in protected
            ):
                candidates.append(
                    CleanseCandidate(
                        entity_kind=EntityKind.DECISION,
                        entity_id=decision.id,
                        current_status=decision.status.value,
                        detail=decision.summary,
                    )
                )

        for doc in doc_service.list_all_docs(session):
            if (
                doc.kind in (DocKind.RESEARCH, DocKind.NOTE)
                and doc.status != DocStatus.ARCHIVED
                and (EntityKind.DOC, doc.doc_id) not in protected
            ):
                candidates.append(
                    CleanseCandidate(
                        entity_kind=EntityKind.DOC,
                        entity_id=doc.doc_id,
                        current_status=doc.status.value,
                        detail=doc.title,
                    )
                )

        for artifact in artifact_service.list_all_artifacts(session):
            if (
                artifact.status == ArtifactStatus.ACTIVE
                and (EntityKind.ARTIFACT, artifact.artifact_id) not in protected
            ):
                candidates.append(
                    CleanseCandidate(
                        entity_kind=EntityKind.ARTIFACT,
                        entity_id=artifact.artifact_id,
                        current_status=artifact.status.value,
                        detail=artifact.rel_path,
                    )
                )

        return candidates

    def _archive_db_candidates(
        self: CleanseService,
        session: Session,
        candidates: list[CleanseCandidate],
    ) -> list[CleanseCandidate]:
        """Archive every verified unprotected DB candidate row that is not already archived."""
        archived: list[CleanseCandidate] = []
        for candidate in candidates:
            if candidate.current_status == DecisionStatus.ARCHIVED.value:
                continue
            if candidate.entity_kind == EntityKind.TICKET:
                ticket_service.mark_ticket_archived(session, candidate.entity_id)
            elif candidate.entity_kind == EntityKind.DECISION:
                decision_service.mark_decision_archived(session, candidate.entity_id)
            elif candidate.entity_kind == EntityKind.DOC:
                doc_service.mark_doc_archived(session, candidate.entity_id)
            elif candidate.entity_kind == EntityKind.ARTIFACT:
                artifact_service.mark_artifact_archived_for_cleanse(session, candidate.entity_id)
            archived.append(candidate)
        return archived

    def _scan_prototype_disk(
        self: CleanseService,
        *,
        room_dir: Path | None,
        artifacts: list[Artifact],
        protected: set[NodeKey],
    ) -> tuple[list[PrototypeDiskItem], list[PrototypeDiskItem]]:
        """Scan `.war-rooms/<slug>/prototypes/` recursively for reclaimable prototypes and untracked orphans."""
        if room_dir is None:
            return [], []

        prototypes_root = (room_dir / "prototypes").resolve()
        if not prototypes_root.is_dir():
            return [], []

        protected_paths, registered_paths, reclaimable = self._classify_registered_prototype_paths(
            room_dir=room_dir,
            prototypes_root=prototypes_root,
            artifacts=artifacts,
            protected=protected,
        )
        orphans = self._collect_untracked_prototype_orphans(
            directory=prototypes_root,
            prototypes_root=prototypes_root,
            protected_paths=protected_paths,
            registered_paths=registered_paths,
        )
        return reclaimable, orphans

    def _classify_registered_prototype_paths(
        self: CleanseService,
        *,
        room_dir: Path,
        prototypes_root: Path,
        artifacts: list[Artifact],
        protected: set[NodeKey],
    ) -> tuple[set[Path], set[Path], list[PrototypeDiskItem]]:
        """Partition all DB-registered paths under `prototypes/` into protected, registered, and reclaimable."""
        protected_paths: set[Path] = set()
        registered_paths: set[Path] = set()
        reclaimable: list[PrototypeDiskItem] = []

        for artifact in artifacts:
            target = (room_dir / artifact.rel_path).resolve()
            if not self._is_strictly_inside(target, prototypes_root):
                continue

            registered_paths.add(target)
            if (EntityKind.ARTIFACT, artifact.artifact_id) in protected:
                protected_paths.add(target)
                continue
            if artifact.kind != ArtifactKind.PROTOTYPE or not target.exists():
                continue

            size_bytes = self._measure_path_bytes(target)
            reclaimable.append(
                PrototypeDiskItem(
                    rel_path=artifact.rel_path,
                    tracked=True,
                    artifact_id=artifact.artifact_id,
                    size_bytes=size_bytes,
                    size_human=format_byte_size(size_bytes),
                )
            )
        return protected_paths, registered_paths, reclaimable

    def _collect_untracked_prototype_orphans(
        self: CleanseService,
        *,
        directory: Path,
        prototypes_root: Path,
        protected_paths: set[Path],
        registered_paths: set[Path],
    ) -> list[PrototypeDiskItem]:
        """Recursively find untracked files/folders inside `prototypes/`, even beside tracked siblings."""
        orphans: list[PrototypeDiskItem] = []
        known_paths = protected_paths | registered_paths

        for entry in sorted(directory.iterdir(), key=lambda p: p.name):
            if entry.name == ".DS_Store":
                continue
            resolved_entry = entry.resolve()
            if self._is_covered_by_any(resolved_entry, known_paths):
                continue
            if entry.is_dir() and not entry.is_symlink() and self._is_ancestor_of_any(resolved_entry, known_paths):
                orphans.extend(
                    self._collect_untracked_prototype_orphans(
                        directory=entry,
                        prototypes_root=prototypes_root,
                        protected_paths=protected_paths,
                        registered_paths=registered_paths,
                    )
                )
                continue

            size_bytes = self._measure_path_bytes(resolved_entry)
            rel_inside = resolved_entry.relative_to(prototypes_root).as_posix()
            orphans.append(
                PrototypeDiskItem(
                    rel_path=f"prototypes/{rel_inside}",
                    tracked=False,
                    artifact_id=None,
                    size_bytes=size_bytes,
                    size_human=format_byte_size(size_bytes),
                )
            )
        return orphans

    def _prune_reclaimable_prototypes(
        self: CleanseService,
        *,
        slug: str,
        room_dir: Path,
        items: list[PrototypeDiskItem],
        use_trash: bool,
    ) -> tuple[list[PrototypeDiskItem], str | None]:
        """Delete or move to `/tmp/wr-trash-<slug>-<ts>/` only verified paths inside `prototypes/`."""
        prototypes_root = (room_dir / "prototypes").resolve()
        pruned: list[PrototypeDiskItem] = []
        trash_dir = self._create_trash_dir(slug) if (use_trash and items) else None

        seen_paths: set[Path] = set()
        for item in items:
            target = (room_dir / item.rel_path).resolve()
            if target in seen_paths or not target.exists():
                continue
            if not self._is_strictly_inside(target, prototypes_root):
                raise StorageError(
                    f"Refusing to prune path outside prototypes/: {item.rel_path}",
                    hint="Only paths strictly inside `.war-rooms/<slug>/prototypes/` may be pruned.",
                )
            seen_paths.add(target)
            self._remove_or_trash_path(target, prototypes_root=prototypes_root, trash_dir=trash_dir)
            pruned.append(item)

        return pruned, (str(trash_dir) if trash_dir is not None and pruned else None)

    @staticmethod
    def _create_trash_dir(slug: str) -> Path:
        """Create a timestamped audit directory under `/tmp/` for `--trash` removals."""
        timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        trash_dir = Path(f"/tmp/wr-trash-{slug}-{timestamp}")
        trash_dir.mkdir(parents=True, exist_ok=True)
        return trash_dir

    @staticmethod
    def _remove_or_trash_path(target: Path, *, prototypes_root: Path, trash_dir: Path | None) -> None:
        """Move `target` into `trash_dir` when set, otherwise remove it from disk."""
        if trash_dir is not None:
            rel_inside_proto = target.relative_to(prototypes_root)
            destination = trash_dir / rel_inside_proto
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(target), str(destination))
            return
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        else:
            target.unlink()

    @staticmethod
    def _is_strictly_inside(candidate: Path, root: Path) -> bool:
        """Return True iff `candidate` is strictly a descendant of `root`."""
        if candidate == root:
            return False
        try:
            candidate.relative_to(root)
            return True
        except ValueError:
            return False

    @staticmethod
    def _is_covered_by_any(candidate: Path, targets: set[Path]) -> bool:
        """Return True if `candidate` equals or lies inside any path in `targets`."""
        return any(candidate == target or target in candidate.parents for target in targets)

    @staticmethod
    def _is_ancestor_of_any(candidate: Path, targets: set[Path]) -> bool:
        """Return True if `candidate` is a parent directory containing any path in `targets`."""
        return any(candidate in target.parents for target in targets)

    @staticmethod
    def _measure_path_bytes(target: Path) -> int:
        """Compute total recursive size in bytes for a file or directory."""
        if target.is_file() or target.is_symlink():
            return target.stat().st_size if target.exists() else 0
        total = 0
        for child in target.rglob("*"):
            if child.is_file():
                total += child.stat().st_size
        return total


cleanse_service = CleanseService()
