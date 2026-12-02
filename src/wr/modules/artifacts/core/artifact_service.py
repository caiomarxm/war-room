"""Stateless domain service for registering, freezing, and safely archiving artifacts."""

from __future__ import annotations

import mimetypes
import shutil
from pathlib import Path

from sqlmodel import Session

from wr.commons.errors import ConflictError, NotFoundError, ProtectedEntityError, ValidationError
from wr.commons.markdown import allocate_unique_slug
from wr.commons.types import ArtifactKind, ArtifactStatus, EntityKind, LinkType, utc_now_iso
from wr.modules.artifacts.core.models import Artifact, ArtifactCreateInput
from wr.modules.artifacts.database.artifact_repository import artifact_repository
from wr.modules.artifacts.database.tables import ArtifactRow
from wr.modules.docs.public import doc_service
from wr.modules.tickets.public import ticket_service


class ArtifactService:
    """Stateless service managing artifact and prototype lifecycle and disk copy safety."""

    def add_artifact(
        self: ArtifactService,
        session: Session,
        payload: ArtifactCreateInput,
        *,
        room_dir: Path | None = None,
    ) -> Artifact:
        """Register a path under `prototypes/` or `artifacts/`, optionally copying a source file."""
        normalized_rel = self._normalize_rel_path(payload.rel_path, payload.kind)

        linked_ticket = None
        if payload.ticket_public_id:
            linked_ticket = ticket_service.require_ticket_by_public_id(session, payload.ticket_public_id)

        linked_doc_id: str | None = None
        if payload.linked_doc_id:
            doc = doc_service.get_doc(session, payload.linked_doc_id)
            if doc is None:
                raise NotFoundError(
                    f"Document '{payload.linked_doc_id}' not found.",
                    hint="Add the document with `wr doc add` first or omit `--doc`.",
                )
            linked_doc_id = doc.doc_id

        mime_type = self._detect_mime_type(normalized_rel, payload.source_file)
        if payload.source_file is not None:
            if room_dir is None:
                raise ValidationError(
                    "Room directory is required when copying `--file`.",
                    hint="Run via the CLI against an initialized room.",
                )
            self._copy_source_file_safely(payload.source_file, room_dir=room_dir, rel_path=normalized_rel)

        now = utc_now_iso()
        existing_by_path = artifact_repository.get_by_id_or_path(session, normalized_rel)
        if existing_by_path is not None and existing_by_path.rel_path == normalized_rel:
            existing_by_path.kind = payload.kind.value
            existing_by_path.mime = mime_type
            if existing_by_path.status == ArtifactStatus.ARCHIVED.value:
                existing_by_path.status = ArtifactStatus.ACTIVE.value
            if payload.note.strip():
                existing_by_path.description = payload.note.strip()
            if linked_doc_id is not None:
                existing_by_path.linked_doc_id = linked_doc_id
            existing_by_path.updated_at = now
            saved = artifact_repository.save_row(session, existing_by_path)
        else:
            artifact_id = self._allocate_artifact_id(session, normalized_rel, explicit_id=payload.artifact_id)
            row = ArtifactRow(
                artifact_id=artifact_id,
                rel_path=normalized_rel,
                kind=payload.kind.value,
                mime=mime_type,
                status=ArtifactStatus.ACTIVE.value,
                description=payload.note.strip(),
                linked_doc_id=linked_doc_id,
                created_at=now,
                updated_at=now,
            )
            saved = artifact_repository.save_row(session, row)

        if linked_ticket is not None:
            doc_service.record_link(
                session,
                src_kind=EntityKind.TICKET,
                src_id=linked_ticket.public_id,
                dst_kind=EntityKind.ARTIFACT,
                dst_id=saved.artifact_id,
                link_type=LinkType.ARTIFACT,
            )

        if linked_doc_id is not None:
            doc_service.record_link(
                session,
                src_kind=EntityKind.DOC,
                src_id=linked_doc_id,
                dst_kind=EntityKind.ARTIFACT,
                dst_id=saved.artifact_id,
                link_type=LinkType.ARTIFACT,
            )

        return self._to_model(saved)

    def freeze_artifact(self: ArtifactService, session: Session, identifier: str) -> Artifact:
        """Mark an artifact or prototype as `frozen` so cleanse will never archive or prune it."""
        row = self._require_artifact_row(session, identifier)
        row.status = ArtifactStatus.FROZEN.value
        row.updated_at = utc_now_iso()
        saved = artifact_repository.save_row(session, row)
        return self._to_model(saved)

    def archive_artifact(
        self: ArtifactService,
        session: Session,
        identifier: str,
        *,
        protected_artifact_ids: set[str],
    ) -> Artifact:
        """Mark an unprotected artifact as `archived`; fail closed if frozen or reachable."""
        row = self._require_artifact_row(session, identifier)
        if row.status == ArtifactStatus.FROZEN.value:
            raise ProtectedEntityError(
                f"Artifact '{row.artifact_id}' is frozen and cannot be archived.",
                hint="Frozen artifacts are protected from archival and cleanse.",
            )
        if row.artifact_id in protected_artifact_ids:
            raise ProtectedEntityError(
                f"Artifact '{row.artifact_id}' is still reachable from open work or active decisions.",
                hint=f"Run `wr links {row.artifact_id}` to inspect what keeps it protected.",
            )

        row.status = ArtifactStatus.ARCHIVED.value
        row.updated_at = utc_now_iso()
        saved = artifact_repository.save_row(session, row)
        return self._to_model(saved)

    def mark_artifact_archived_for_cleanse(self: ArtifactService, session: Session, artifact_id: str) -> Artifact:
        """Archive a verified unprotected artifact row during `wr cleanse --apply`."""
        row = self._require_artifact_row(session, artifact_id)
        row.status = ArtifactStatus.ARCHIVED.value
        row.updated_at = utc_now_iso()
        saved = artifact_repository.save_row(session, row)
        return self._to_model(saved)

    def get_artifact(self: ArtifactService, session: Session, identifier: str) -> Artifact | None:
        """Look up an artifact by `artifact_id` or `rel_path`, returning None if absent."""
        row = artifact_repository.get_by_id_or_path(session, identifier.strip())
        return self._to_model(row) if row is not None else None

    def list_all_artifacts(self: ArtifactService, session: Session) -> list[Artifact]:
        """Return every registered artifact and prototype row in the war room."""
        return [self._to_model(row) for row in artifact_repository.list_all(session)]

    def _require_artifact_row(self: ArtifactService, session: Session, identifier: str) -> ArtifactRow:
        """Fetch an artifact row by ID or relative path, or raise `NotFoundError`."""
        clean = identifier.strip()
        row = artifact_repository.get_by_id_or_path(session, clean)
        if row is None:
            raise NotFoundError(
                f"Artifact '{clean}' not found.",
                hint="Register it with `wr artifact add <rel-path> --kind prototype|artifact`.",
            )
        return row

    def _allocate_artifact_id(
        self: ArtifactService,
        session: Session,
        rel_path: str,
        *,
        explicit_id: str | None,
    ) -> str:
        """Validate an explicit `artifact_id` or generate a clean unique slug from `rel_path`."""
        if explicit_id is not None:
            candidate = explicit_id.strip()
            if not candidate:
                raise ValidationError("Artifact ID cannot be blank.", hint="Pass a non-empty artifact ID or omit it.")
            if artifact_repository.get_by_artifact_id(session, candidate) is not None:
                raise ConflictError(f"Artifact ID '{candidate}' already exists.")
            return candidate

        return allocate_unique_slug(
            rel_path,
            is_taken=lambda candidate: artifact_repository.get_by_artifact_id(session, candidate) is not None,
            max_length=48,
            fallback="artifact",
        )

    @staticmethod
    def _normalize_rel_path(raw_path: str, kind: ArtifactKind) -> str:
        """Validate and normalize an artifact path so it lives strictly under its matching root."""
        cleaned = raw_path.strip().replace("\\", "/")
        while cleaned.startswith("./"):
            cleaned = cleaned[2:]
        cleaned = cleaned.strip("/")
        if not cleaned:
            raise ValidationError(
                "Artifact path cannot be empty.",
                hint="Example: `wr artifact add prototypes/bench --kind prototype`.",
            )

        parts = Path(cleaned).parts
        if ".." in parts or cleaned.startswith("/"):
            raise ValidationError(
                f"Invalid artifact path '{raw_path}': path traversal is not allowed.",
                hint="Pass a relative path inside `prototypes/` or `artifacts/`.",
            )

        expected_root = "prototypes" if kind == ArtifactKind.PROTOTYPE else "artifacts"
        disallowed_root = "artifacts" if kind == ArtifactKind.PROTOTYPE else "prototypes"
        if parts[0] == disallowed_root:
            raise ValidationError(
                f"Path '{cleaned}' does not match `--kind {kind.value}`.",
                hint=f"Use a path under `{expected_root}/` or pass `--kind {disallowed_root[:-1]}`.",
            )
        if parts[0] != expected_root:
            cleaned = f"{expected_root}/{cleaned}"
        return cleaned

    @staticmethod
    def _copy_source_file_safely(source_file: Path, *, room_dir: Path, rel_path: str) -> Path:
        """Copy a local file into `room_dir / rel_path`, verifying destination stays inside `room_dir`."""
        resolved_source = source_file.expanduser().resolve()
        if not resolved_source.is_file():
            raise NotFoundError(
                f"Source file not found: {source_file}",
                hint="Pass an existing file path to `--file`.",
            )

        resolved_room = room_dir.resolve()
        destination = (resolved_room / rel_path).resolve()
        try:
            destination.relative_to(resolved_room)
        except ValueError as exc:
            raise ValidationError(
                f"Destination '{rel_path}' escapes war-room directory.",
                hint="Use a relative path under `artifacts/` or `prototypes/`.",
            ) from exc

        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(resolved_source, destination)
        return destination

    @staticmethod
    def _detect_mime_type(rel_path: str, source_file: Path | None) -> str:
        """Guess a MIME type from the source filename or relative path."""
        candidate = str(source_file) if source_file is not None else rel_path
        guessed, _ = mimetypes.guess_type(candidate)
        if guessed:
            return guessed
        return "application/octet-stream"

    @staticmethod
    def _to_model(row: ArtifactRow) -> Artifact:
        """Convert an `ArtifactRow` persistence record into a Pydantic `Artifact` model."""
        return Artifact(
            artifact_id=row.artifact_id,
            rel_path=row.rel_path,
            kind=ArtifactKind(row.kind),
            mime=row.mime,
            status=ArtifactStatus(row.status),
            description=row.description,
            linked_doc_id=row.linked_doc_id,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )


artifact_service = ArtifactService()
