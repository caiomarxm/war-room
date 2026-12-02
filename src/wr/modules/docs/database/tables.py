"""SQLModel persistence tables for documents, Markdown sections, and cross-entity links."""

from __future__ import annotations

from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, String, UniqueConstraint, text
from sqlmodel import Field, SQLModel


class DocRow(SQLModel, table=True):
    """SQLModel persistence row for stored Markdown documents (`docs`)."""

    __tablename__ = "docs"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('research','note','design')",
            name="ck_docs_kind",
        ),
        Index("docs_kind", "kind"),
    )

    doc_id: str = Field(primary_key=True)
    kind: str = Field(nullable=False)
    title: str = Field(nullable=False)
    status: str = Field(default="active", nullable=False)
    body: str = Field(default="", nullable=False)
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


class SectionRow(SQLModel, table=True):
    """SQLModel persistence row for parsed Markdown sections (`sections`)."""

    __tablename__ = "sections"
    __table_args__ = (Index("sections_doc", "doc_id"),)

    id: int | None = Field(default=None, primary_key=True)
    doc_id: str = Field(
        sa_column=Column(String, ForeignKey("docs.doc_id", ondelete="CASCADE"), nullable=False),
    )
    heading: str = Field(nullable=False)
    level: int = Field(nullable=False)
    ord: int = Field(nullable=False)
    gist: str = Field(default="", nullable=False)
    body: str = Field(nullable=False)
    token_est: int = Field(default=0, nullable=False)


class LinkRow(SQLModel, table=True):
    """SQLModel persistence row for cross-entity graph links (`links`)."""

    __tablename__ = "links"
    __table_args__ = (
        CheckConstraint(
            "link_type IN ('ref','blocks','evidence','supersedes','artifact','contradicts')",
            name="ck_links_type",
        ),
        UniqueConstraint("src_kind", "src_id", "dst_kind", "dst_id", "link_type", name="uq_links_edge"),
        Index("links_src", "src_kind", "src_id"),
        Index("links_dst", "dst_kind", "dst_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    src_kind: str = Field(nullable=False)
    src_id: str = Field(nullable=False)
    dst_kind: str = Field(nullable=False)
    dst_id: str = Field(nullable=False)
    link_type: str = Field(default="ref", nullable=False)
