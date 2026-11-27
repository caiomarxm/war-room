"""Pydantic domain models for registered artifacts and prototypes."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from wr.commons.types import ArtifactKind, ArtifactStatus


class Artifact(BaseModel):
    """Domain model representing a tracked file or directory under `artifacts/` or `prototypes/`."""

    artifact_id: str = Field(description="Unique identifier for this registered artifact or prototype.")
    rel_path: str = Field(description="Path relative to the war-room directory (under `artifacts/` or `prototypes/`).")
    kind: ArtifactKind = Field(description="Storage category ('artifact' or 'prototype').")
    mime: str = Field(default="application/octet-stream", description="Detected MIME type.")
    status: ArtifactStatus = Field(description="Lifecycle state ('active', 'frozen', or 'archived').")
    description: str = Field(default="", description="Optional operator note describing the artifact.")
    linked_doc_id: str | None = Field(default=None, description="Optional linked document slug.")
    created_at: str = Field(description="UTC creation timestamp.")
    updated_at: str = Field(description="UTC last update timestamp.")


class ArtifactCreateInput(BaseModel):
    """Validated input for registering an artifact or prototype path."""

    rel_path: str = Field(description="Relative path under `prototypes/` or `artifacts/`.")
    kind: ArtifactKind = Field(default=ArtifactKind.ARTIFACT, description="Category ('artifact' or 'prototype').")
    artifact_id: str | None = Field(default=None, description="Optional explicit artifact_id override.")
    ticket_public_id: str | None = Field(default=None, description="Optional ticket to link via `artifact` edge.")
    linked_doc_id: str | None = Field(default=None, description="Optional document to link to this artifact.")
    note: str = Field(default="", description="Optional short description.")
    source_file: Path | None = Field(default=None, description="Optional local file to copy into the room.")
