"""Pydantic domain models for documents, sections, FTS5 search results, and graph links."""

from __future__ import annotations

from pydantic import BaseModel, Field

from wr.commons.types import DocKind, DocStatus, EntityKind, LinkType, SearchEntityKind, SearchResultKind


class Section(BaseModel):
    """A single parsed Markdown section belonging to a document."""

    id: int = Field(description="Internal section row identifier.")
    doc_id: str = Field(description="Parent document slug.")
    heading: str = Field(description="Section heading text.")
    level: int = Field(description="Markdown heading level (2, 3, or 0 for heading-less docs).")
    ord: int = Field(description="Zero-based section order within the document.")
    gist: str = Field(description="Short summary line of at most 160 characters.")
    body: str = Field(description="Section Markdown body text.")
    token_est: int = Field(description="Estimated token count for this section.")


class SectionOutline(BaseModel):
    """Lightweight section header and gist without the full body."""

    id: int = Field(description="Internal section row identifier.")
    heading: str = Field(description="Section heading text.")
    level: int = Field(description="Markdown heading level.")
    ord: int = Field(description="Zero-based section order.")
    gist: str = Field(description="Short summary line.")
    token_est: int = Field(description="Estimated token count.")


class Doc(BaseModel):
    """A stored Markdown document with metadata and optional full body."""

    doc_id: str = Field(description="Unique document slug (e.g. 'research/07-fts5-bench').")
    kind: DocKind = Field(description="Document category ('research', 'note', or 'design').")
    title: str = Field(description="Human-readable document title.")
    status: DocStatus = Field(description="Document lifecycle status ('active' or 'archived').")
    body: str = Field(default="", description="Full Markdown body text.")
    created_at: str = Field(description="UTC creation timestamp.")
    updated_at: str = Field(description="UTC last update timestamp.")


class DocWriteResult(BaseModel):
    """Compact confirmation returned after adding or updating a document."""

    doc_id: str = Field(description="Document slug.")
    kind: DocKind = Field(description="Document category.")
    title: str = Field(description="Document title.")
    status: DocStatus = Field(description="Document status.")
    section_count: int = Field(description="Number of parsed sections stored for this document.")
    link_count: int = Field(description="Number of outbound links extracted from this document.")
    token_est: int = Field(description="Total estimated token size across sections.")


class DocArchiveResult(BaseModel):
    """Confirmation returned after archiving a document via `wr doc archive`."""

    doc_id: str = Field(description="Document slug.")
    kind: DocKind = Field(description="Document category.")
    title: str = Field(description="Document title.")
    status: DocStatus = Field(description="Document status ('archived').")
    idempotent: bool = Field(default=False, description="True when the document was already archived.")


class DocStub(BaseModel):
    """Compact document entry returned by `wr doc list`."""

    doc_id: str = Field(description="Unique document slug.")
    kind: DocKind = Field(description="Document category ('research', 'note', or 'design').")
    title: str = Field(description="Human-readable document title.")
    status: DocStatus = Field(description="Document lifecycle status ('active' or 'archived').")
    section_count: int = Field(default=0, description="Number of parsed sections.")
    token_est: int = Field(default=0, description="Estimated total tokens across sections.")


class DocListResult(BaseModel):
    """Ordered list of documents returned by `wr doc list`."""

    docs: list[DocStub] = Field(default_factory=list, description="Matching documents ordered by doc_id.")


class DocOutlineResult(BaseModel):
    """Document metadata paired with its ordered section outline."""

    entity_kind: EntityKind = Field(default=EntityKind.DOC, description="Entity kind ('doc').")
    doc_id: str = Field(description="Document slug.")
    kind: DocKind = Field(description="Document category.")
    title: str = Field(description="Document title.")
    status: DocStatus = Field(description="Document status.")
    sections: list[SectionOutline] = Field(default_factory=list, description="Ordered section outlines.")
    total_token_est: int = Field(default=0, description="Estimated total tokens across all sections.")
    auto_outlined: bool = Field(
        default=False,
        description="True when `wr read` returned an outline automatically because the doc exceeded the default cap.",
    )
    links: LinksResult | None = Field(default=None, description="Optional graph links when `--links` is requested.")


class DocSectionResult(BaseModel):
    """Single section payload returned by `wr read <doc-id> --section <heading>`."""

    entity_kind: EntityKind = Field(default=EntityKind.SECTION, description="Entity kind ('section').")
    doc_id: str = Field(description="Parent document slug.")
    title: str = Field(description="Parent document title.")
    section: Section = Field(description="Matched section content.")
    links: LinksResult | None = Field(default=None, description="Optional graph links when `--links` is requested.")


class DocFullResult(BaseModel):
    """Full document payload returned by `wr read <doc-id>`."""

    entity_kind: EntityKind = Field(default=EntityKind.DOC, description="Entity kind ('doc').")
    doc_id: str = Field(description="Document slug.")
    kind: DocKind = Field(description="Document category.")
    title: str = Field(description="Document title.")
    status: DocStatus = Field(description="Document status.")
    body: str = Field(description="Full Markdown body text.")
    sections: list[SectionOutline] = Field(default_factory=list, description="Section outline summary.")
    links: LinksResult | None = Field(default=None, description="Optional graph links when `--links` is requested.")


class SearchHit(BaseModel):
    """A single ranked retrieval match from FTS5 or ID/path boost search, hydrated from live rows."""

    entity_kind: SearchEntityKind = Field(description="'section', 'decision', 'ticket', 'fog', or 'out'.")
    id: str = Field(description="Entity identifier (doc_id, D#, ticket public_id, F#, or O#).")
    kind: SearchResultKind = Field(description="Category label ('doc'|'decision'|'ticket'|'fog'|'out').")
    doc_kind: DocKind | None = Field(default=None, description="Specific doc kind when entity_kind is 'section'.")
    status: str = Field(default="", description="Live authority status of the entity.")
    superseded_by: str | None = Field(default=None, description="Replacement decision ID if superseded.")
    until_target: str | None = Field(default=None, description="Gate target when status is 'deferred'.")
    heading: str = Field(description="Section heading, decision topic, or entity header.")
    gist: str = Field(description="Short summary snippet.")
    section_id: int | None = Field(default=None, description="Section ID when entity_kind is 'section'.")
    token_est: int = Field(default=0, description="Estimated tokens to read this hit.")


class RankedSearchHit(BaseModel):
    """A `SearchHit` paired with its internal BM25/boost rank for cross-module merging."""

    hit: SearchHit = Field(description="User-facing search hit payload.")
    rank: float = Field(description="Internal relevance score where lower values rank higher.")


class FoldedMatches(BaseModel):
    """Folded closed tickets / resolved fog matching a search, for one past phase."""

    phase: str = Field(description="Phase the items were folded into.")
    tickets: int = Field(default=0, description="Matching closed tickets.")
    fog: int = Field(default=0, description="Matching resolved fog.")


class SearchResult(BaseModel):
    """Ranked list of hits returned by `wr search`."""

    query: str = Field(description="Original search query string.")
    kind_filter: SearchResultKind | None = Field(default=None, description="Optional kind filter applied.")
    include_history: bool = Field(default=False, description="True when archived/closed/superseded hits are included.")
    hits: list[SearchHit] = Field(default_factory=list, description="Ordered search results.")
    total_hits: int = Field(default=0, description="Matches before the limit was applied.")
    folded: list[FoldedMatches] = Field(
        default_factory=list, description="Matches folded away at a phase change; shown with --history."
    )


class LinkEntry(BaseModel):
    """A single directed link in the cross-entity graph."""

    src_kind: EntityKind = Field(description="Source entity kind.")
    src_id: str = Field(description="Source entity identifier.")
    dst_kind: EntityKind = Field(description="Destination entity kind.")
    dst_id: str = Field(description="Destination entity identifier.")
    link_type: LinkType = Field(description="Relationship label.")


class LinksResult(BaseModel):
    """Outbound and inbound cross-entity links for a target node."""

    target_kind: EntityKind = Field(description="Resolved kind of the queried entity.")
    target_id: str = Field(description="Resolved identifier of the queried entity.")
    outbound: list[LinkEntry] = Field(default_factory=list, description="Links leaving this entity.")
    inbound: list[LinkEntry] = Field(default_factory=list, description="Links pointing to this entity.")
    total_count: int = Field(description="Total number of links returned (capped at 30).")


class LinkedSectionGist(BaseModel):
    """Compact reference to a section inside a linked document (used by `wr grill`)."""

    doc_id: str = Field(description="Linked document slug.")
    heading: str = Field(description="Section heading.")
    gist: str = Field(description="Short section gist.")
    ord: int = Field(default=0, description="Zero-based section order for `--section` lookup.")
    token_est: int = Field(default=0, description="Estimated token count for this section.")
