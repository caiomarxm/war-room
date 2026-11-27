"""SQLModel persistence table for tracked artifacts and prototype paths."""

from __future__ import annotations

from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, String, text
from sqlmodel import Field, SQLModel


class ArtifactRow(SQLModel, table=True):
    """SQLModel persistence row for registered disk artifacts and prototypes (`artifacts`)."""

    __tablename__ = "artifacts"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('artifact','prototype')",
            name="ck_artifacts_kind",
        ),
        CheckConstraint(
            "status IN ('active','frozen','archived')",
            name="ck_artifacts_status",
        ),
        Index("artifacts_status", "status"),
    )

    artifact_id: str = Field(primary_key=True)
    rel_path: str = Field(nullable=False)
    kind: str = Field(default="artifact", nullable=False)
    mime: str = Field(default="application/octet-stream", nullable=False)
    status: str = Field(default="active", nullable=False)
    description: str = Field(default="", nullable=False)
    linked_doc_id: str | None = Field(
        default=None,
        sa_column=Column(String, ForeignKey("docs.doc_id"), nullable=True),
    )
    created_at: str = Field(
        default="",
        nullable=False,
        sa_column_kwargs={"server_default": text("(datetime('now'))")},
    )
    updated_at: str = Field(
        default="",
        nullable=False,
        sa_column_kwargs={"server_default": text("(datetime('now'))")},
    )
