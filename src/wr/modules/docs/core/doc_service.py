"""Stateless domain service for documents, Markdown sectioning, links, and section FTS5 retrieval."""

from __future__ import annotations

from sqlmodel import Session

from wr.commons.errors import ConflictError, NotFoundError, ValidationError
from wr.commons.markdown import estimate_tokens, extract_markdown_links, split_markdown_sections
from wr.commons.types import DocKind, DocStatus, EntityKind, LinkType, utc_now_iso
from wr.modules.docs.core.models import (
    Doc,
    DocArchiveResult,
    DocFullResult,
    DocListResult,
    DocOutlineResult,
    DocSectionResult,
    DocStub,
    DocWriteResult,
    LinkedSectionGist,
    LinkEntry,
    RankedSearchHit,
    SearchHit,
    Section,
    SectionOutline,
)
from wr.modules.docs.database.doc_repository import doc_repository
from wr.modules.docs.database.fts_repository import fts_repository
from wr.modules.docs.database.tables import DocRow, LinkRow, SectionRow

MAX_LINKS_RETURNED = 30
AUTO_OUTLINE_TOKEN_THRESHOLD = 400


class DocService:
    """Stateless service managing document storage, section indexing, links, and section search."""

    def add_doc(
        self: DocService,
        session: Session,
        *,
        doc_id: str,
        kind: DocKind,
        title: str,
        body: str,
        known_ticket_ids: set[str] | None = None,
    ) -> DocWriteResult:
        """Create a new Markdown document, split its sections, and extract outbound links."""
        clean_id = doc_id.strip().strip("/")
        if not clean_id:
            raise ValidationError(
                "Document ID cannot be empty.",
                hint="Pass `--doc-id research/my-topic` (or `note/...`, `design/...`).",
            )
        if not title.strip():
            raise ValidationError(
                "Document title cannot be empty.",
                hint='Pass `--title "Readable title"`.',
            )

        existing = doc_repository.get_by_doc_id(session, clean_id)
        if existing is not None:
            raise ConflictError(
                f"Document '{clean_id}' already exists.",
                hint=f"Use `wr doc update --doc-id {clean_id}` to replace its contents.",
            )

        now = utc_now_iso()
        doc_row = DocRow(
            doc_id=clean_id,
            kind=kind.value,
            title=title.strip(),
            status=DocStatus.ACTIVE.value,
            body=body,
            created_at=now,
            updated_at=now,
        )
        doc_repository.save_row(session, doc_row)

        sections = self._rebuild_sections(session, clean_id, body)
        links = self._rebuild_doc_links(session, clean_id, body, known_ticket_ids=known_ticket_ids)
        return DocWriteResult(
            doc_id=clean_id,
            kind=kind,
            title=doc_row.title,
            status=DocStatus.ACTIVE,
            section_count=len(sections),
            link_count=len(links),
            token_est=sum(sec.token_est for sec in sections),
        )

    def update_doc(
        self: DocService,
        session: Session,
        *,
        doc_id: str,
        body: str | None = None,
        title: str | None = None,
        known_ticket_ids: set[str] | None = None,
    ) -> DocWriteResult:
        """Replace a document's body and/or title, cleanly rebuilding its sections, FTS5, and links."""
        clean_id = doc_id.strip().strip("/")
        existing = doc_repository.get_by_doc_id(session, clean_id)
        if existing is None:
            raise NotFoundError(
                f"Document '{clean_id}' does not exist.",
                hint=f'Run `wr doc add --doc-id {clean_id} --kind research --title "..." --stdin` first.',
            )
        if body is None and title is None:
            raise ValidationError(
                "Nothing to update on document.",
                hint="Pass `--stdin`, `--file <path>`, or `--title <text>`.",
            )

        if title is not None:
            if not title.strip():
                raise ValidationError("Document title cannot be blank.", hint="Pass a non-empty `--title`.")
            existing.title = title.strip()
        if body is not None:
            existing.body = body
        existing.updated_at = utc_now_iso()
        doc_repository.save_row(session, existing)

        sections = self._rebuild_sections(session, clean_id, existing.body)
        links = self._rebuild_doc_links(session, clean_id, existing.body, known_ticket_ids=known_ticket_ids)
        return DocWriteResult(
            doc_id=clean_id,
            kind=DocKind(existing.kind),
            title=existing.title,
            status=DocStatus(existing.status),
            section_count=len(sections),
            link_count=len(links),
            token_est=sum(sec.token_est for sec in sections),
        )

    def get_doc(self: DocService, session: Session, doc_id: str) -> Doc | None:
        """Fetch a single document as a Pydantic domain model, or None if not found."""
        row = doc_repository.get_by_doc_id(session, doc_id.strip().strip("/"))
        return self._to_doc_model(row) if row is not None else None

    def read_doc_full(self: DocService, session: Session, doc_id: str) -> DocFullResult:
        """Return a document's full body alongside its ordered section outline."""
        row = self._require_doc_row(session, doc_id)
        section_rows = doc_repository.list_sections_for_doc(session, row.doc_id)
        return DocFullResult(
            doc_id=row.doc_id,
            kind=DocKind(row.kind),
            title=row.title,
            status=DocStatus(row.status),
            body=row.body,
            sections=[self._to_section_outline(sec) for sec in section_rows],
        )

    def read_doc_outline(
        self: DocService,
        session: Session,
        doc_id: str,
        *,
        auto_outlined: bool = False,
    ) -> DocOutlineResult:
        """Return only the ordered headings, gists, and token estimates for a document."""
        row = self._require_doc_row(session, doc_id)
        section_rows = doc_repository.list_sections_for_doc(session, row.doc_id)
        total_tokens = sum(sec.token_est for sec in section_rows) or estimate_tokens(row.body)
        return DocOutlineResult(
            doc_id=row.doc_id,
            kind=DocKind(row.kind),
            title=row.title,
            status=DocStatus(row.status),
            sections=[self._to_section_outline(sec) for sec in section_rows],
            total_token_est=total_tokens,
            auto_outlined=auto_outlined,
        )

    def read_doc_smart(
        self: DocService,
        session: Session,
        doc_id: str,
        *,
        full: bool = False,
    ) -> DocFullResult | DocOutlineResult:
        """Return full doc when short or `full=True`; auto-outline long docs to protect context."""
        row = self._require_doc_row(session, doc_id)
        section_rows = doc_repository.list_sections_for_doc(session, row.doc_id)
        total_tokens = sum(sec.token_est for sec in section_rows) or estimate_tokens(row.body)
        if not full and total_tokens > AUTO_OUTLINE_TOKEN_THRESHOLD:
            return DocOutlineResult(
                doc_id=row.doc_id,
                kind=DocKind(row.kind),
                title=row.title,
                status=DocStatus(row.status),
                sections=[self._to_section_outline(sec) for sec in section_rows],
                total_token_est=total_tokens,
                auto_outlined=True,
            )
        return DocFullResult(
            doc_id=row.doc_id,
            kind=DocKind(row.kind),
            title=row.title,
            status=DocStatus(row.status),
            body=row.body,
            sections=[self._to_section_outline(sec) for sec in section_rows],
        )

    def read_doc_section(self: DocService, session: Session, doc_id: str, section_query: str) -> DocSectionResult:
        """Return one section from `doc_id` matching by exact heading, substring, or numeric ID."""
        row = self._require_doc_row(session, doc_id)
        section_rows = doc_repository.list_sections_for_doc(session, row.doc_id)
        matched = self._match_section(section_rows, section_query)
        if matched is None:
            available = ", ".join(f'"{sec.heading}"' for sec in section_rows) or "(none)"
            raise NotFoundError(
                f"Section '{section_query}' not found in '{row.doc_id}'.",
                hint=f"Available sections: {available}. Try `wr read {row.doc_id} --outline`.",
            )
        return DocSectionResult(
            doc_id=row.doc_id,
            title=row.title,
            section=self._to_section_model(matched),
        )

    def search_sections(
        self: DocService,
        session: Session,
        *,
        query: str,
        kind: DocKind | None = None,
        limit: int = 5,
        include_history: bool = False,
    ) -> list[RankedSearchHit]:
        """Search document sections using Porter FTS5 BM25 + path boost with live authority hydration."""
        matches = fts_repository.search_sections(
            session,
            raw_query=query,
            kind=kind,
            limit=limit,
            include_history=include_history,
        )
        return [
            RankedSearchHit(
                hit=SearchHit(
                    entity_kind=match.entity_kind,
                    id=match.entity_id,
                    kind=match.kind,
                    doc_kind=match.doc_kind,
                    status=match.status,
                    heading=match.heading,
                    gist=match.gist,
                    section_id=match.section_id,
                    token_est=match.token_est,
                ),
                rank=match.rank,
            )
            for match in matches
        ]

    def record_link(
        self: DocService,
        session: Session,
        *,
        src_kind: EntityKind,
        src_id: str,
        dst_kind: EntityKind,
        dst_id: str,
        link_type: LinkType = LinkType.REF,
    ) -> LinkEntry:
        """Insert a single cross-entity link if not already present."""
        row = doc_repository.add_single_link(
            session,
            src_kind=src_kind,
            src_id=src_id,
            dst_kind=dst_kind,
            dst_id=dst_id,
            link_type=link_type,
        )
        return self._to_link_entry(row)

    def record_citations_from_prose(
        self: DocService,
        session: Session,
        *,
        src_kind: EntityKind,
        src_id: str,
        content: str,
        known_ticket_ids: set[str] | None = None,
    ) -> list[LinkEntry]:
        """Parse `D#`, ticket IDs, doc IDs, and links from prose and store them in `links`."""
        extracted = extract_markdown_links(content, self_id=src_id, known_ticket_ids=known_ticket_ids)
        if not extracted:
            return []
        link_rows = [
            LinkRow(
                src_kind=src_kind.value,
                src_id=src_id,
                dst_kind=item.dst_kind.value,
                dst_id=item.dst_id,
                link_type=item.link_type.value,
            )
            for item in extracted
        ]
        saved = doc_repository.add_links(session, link_rows)
        return [self._to_link_entry(row) for row in saved]

    def list_links_for_entity(
        self: DocService,
        session: Session,
        *,
        entity_kind: EntityKind,
        entity_id: str,
        cap: int = MAX_LINKS_RETURNED,
    ) -> tuple[list[LinkEntry], list[LinkEntry]]:
        """Return `(outbound, inbound)` links for `(entity_kind, entity_id)`, capped to `cap` total."""
        outbound_rows = doc_repository.list_outbound_links(session, src_kind=entity_kind, src_id=entity_id)
        inbound_rows = doc_repository.list_inbound_links(session, dst_kind=entity_kind, dst_id=entity_id)

        outbound = [self._to_link_entry(row) for row in outbound_rows[:cap]]
        remaining = max(0, cap - len(outbound))
        inbound = [self._to_link_entry(row) for row in inbound_rows[:remaining]]
        return outbound, inbound

    def list_linked_doc_section_gists(
        self: DocService,
        session: Session,
        *,
        entity_kind: EntityKind,
        entity_id: str,
        limit: int = 8,
    ) -> list[LinkedSectionGist]:
        """Collect section gists from documents linked to `(entity_kind, entity_id)`."""
        outbound, inbound = self.list_links_for_entity(session, entity_kind=entity_kind, entity_id=entity_id)
        if entity_kind == EntityKind.TICKET:
            alias_out, alias_in = self.list_links_for_entity(
                session,
                entity_kind=EntityKind.DOC,
                entity_id=entity_id,
            )
            outbound = outbound + alias_out
            inbound = inbound + alias_in

        doc_ids = self._extract_linked_doc_ids(outbound, inbound)
        return self._collect_section_gists(session, doc_ids, limit=limit)

    def list_all_docs(self: DocService, session: Session) -> list[Doc]:
        """Return every document stored in the war room."""
        return [self._to_doc_model(row) for row in doc_repository.list_all_docs(session)]

    def list_docs(
        self: DocService,
        session: Session,
        *,
        kind: DocKind | None = None,
        include_archived: bool = False,
    ) -> DocListResult:
        """List compact document stubs filtered by optional kind and archived visibility."""
        rows = doc_repository.list_all_docs(session)
        sections = doc_repository.list_all_sections(session)
        counts: dict[str, int] = {}
        tokens: dict[str, int] = {}
        for sec in sections:
            counts[sec.doc_id] = counts.get(sec.doc_id, 0) + 1
            tokens[sec.doc_id] = tokens.get(sec.doc_id, 0) + sec.token_est

        stubs: list[DocStub] = []
        for row in rows:
            status = DocStatus(row.status)
            doc_kind = DocKind(row.kind)
            if not include_archived and status != DocStatus.ACTIVE:
                continue
            if kind is not None and doc_kind != kind:
                continue
            stubs.append(
                DocStub(
                    doc_id=row.doc_id,
                    kind=doc_kind,
                    title=row.title,
                    status=status,
                    section_count=counts.get(row.doc_id, 0),
                    token_est=tokens.get(row.doc_id, 0) or estimate_tokens(row.body),
                )
            )
        return DocListResult(docs=stubs)

    def list_active_design_docs(self: DocService, session: Session) -> list[Doc]:
        """Return all active `kind='design'` documents ordered by `doc_id`."""
        rows = doc_repository.list_docs_by_kind_and_status(session, kind=DocKind.DESIGN, status=DocStatus.ACTIVE)
        return [self._to_doc_model(row) for row in rows]

    def list_all_links(self: DocService, session: Session) -> list[LinkEntry]:
        """Return all cross-entity links stored in the war room (used for reachability analysis)."""
        return [self._to_link_entry(row) for row in doc_repository.list_all_links(session)]

    def list_all_section_doc_pairs(self: DocService, session: Session) -> list[tuple[int, str]]:
        """Return `(section_id, doc_id)` pairs so section links connect cleanly to parent docs."""
        return [
            (section.id, section.doc_id)
            for section in doc_repository.list_all_sections(session)
            if section.id is not None
        ]

    def mark_doc_archived(self: DocService, session: Session, doc_id: str) -> Doc:
        """Mark an existing document as `archived` during cleanse archival."""
        row = self._require_doc_row(session, doc_id)
        row.status = DocStatus.ARCHIVED.value
        row.updated_at = utc_now_iso()
        saved = doc_repository.save_row(session, row)
        return self._to_doc_model(saved)

    def archive_doc(self: DocService, session: Session, doc_id: str) -> DocArchiveResult:
        """Archive a document via `wr doc archive` (idempotent when already archived)."""
        row = self._require_doc_row(session, doc_id)
        if row.status == DocStatus.ARCHIVED.value:
            doc = self._to_doc_model(row)
            return DocArchiveResult(
                doc_id=doc.doc_id,
                kind=doc.kind,
                title=doc.title,
                status=doc.status,
                idempotent=True,
            )
        doc = self.mark_doc_archived(session, doc_id)
        return DocArchiveResult(
            doc_id=doc.doc_id,
            kind=doc.kind,
            title=doc.title,
            status=doc.status,
            idempotent=False,
        )

    def _rebuild_sections(self: DocService, session: Session, doc_id: str, body: str) -> list[SectionRow]:
        """Parse Markdown into sections and persist them, keeping FTS5 triggers in sync."""
        parsed = split_markdown_sections(body)
        section_rows = [
            SectionRow(
                doc_id=doc_id,
                heading=item.heading,
                level=item.level,
                ord=item.ord,
                gist=item.gist,
                body=item.body,
                token_est=item.token_est,
            )
            for item in parsed
        ]
        return doc_repository.replace_sections_for_doc(session, doc_id, section_rows)

    def _rebuild_doc_links(
        self: DocService,
        session: Session,
        doc_id: str,
        body: str,
        *,
        known_ticket_ids: set[str] | None = None,
    ) -> list[LinkRow]:
        """Extract links from Markdown body and replace outbound links for `doc_id`."""
        extracted = extract_markdown_links(body, self_id=doc_id, known_ticket_ids=known_ticket_ids)
        link_rows = [
            LinkRow(
                src_kind=EntityKind.DOC.value,
                src_id=doc_id,
                dst_kind=item.dst_kind.value,
                dst_id=item.dst_id,
                link_type=item.link_type.value,
            )
            for item in extracted
        ]
        return doc_repository.replace_outbound_links(
            session,
            src_kind=EntityKind.DOC,
            src_id=doc_id,
            links=link_rows,
        )

    def _require_doc_row(self: DocService, session: Session, doc_id: str) -> DocRow:
        """Fetch a document row or raise `NotFoundError` with an actionable hint."""
        clean_id = doc_id.strip().strip("/")
        row = doc_repository.get_by_doc_id(session, clean_id)
        if row is None:
            raise NotFoundError(
                f"Document '{clean_id}' not found.",
                hint="Run `wr search <query>` to find available documents.",
            )
        return row

    def _collect_section_gists(
        self: DocService,
        session: Session,
        doc_ids: list[str],
        *,
        limit: int,
    ) -> list[LinkedSectionGist]:
        """Collect up to `limit` section gists across the given ordered document IDs."""
        gists: list[LinkedSectionGist] = []
        for doc_id in doc_ids:
            for section in doc_repository.list_sections_for_doc(session, doc_id):
                gists.append(
                    LinkedSectionGist(
                        doc_id=doc_id,
                        heading=section.heading,
                        gist=section.gist,
                        ord=section.ord,
                        token_est=section.token_est,
                    )
                )
                if len(gists) >= limit:
                    return gists
        return gists

    @staticmethod
    def _extract_linked_doc_ids(outbound: list[LinkEntry], inbound: list[LinkEntry]) -> list[str]:
        """Return unique document IDs referenced by either outbound or inbound link edges."""
        doc_ids: list[str] = []
        seen: set[str] = set()
        for link in outbound:
            if link.dst_kind == EntityKind.DOC and link.dst_id not in seen:
                seen.add(link.dst_id)
                doc_ids.append(link.dst_id)
        for link in inbound:
            if link.src_kind == EntityKind.DOC and link.src_id not in seen:
                seen.add(link.src_id)
                doc_ids.append(link.src_id)
        return doc_ids

    @staticmethod
    def _match_section(section_rows: list[SectionRow], query: str) -> SectionRow | None:
        """Match a section by numeric ID, exact heading (case-insensitive), or substring."""
        cleaned = query.strip()
        if cleaned.isdigit():
            numeric = int(cleaned)
            for section in section_rows:
                if section.id == numeric or section.ord == numeric:
                    return section

        lowered = cleaned.lower()
        for section in section_rows:
            if section.heading.lower() == lowered:
                return section
        for section in section_rows:
            if lowered in section.heading.lower():
                return section
        return None

    @staticmethod
    def _to_doc_model(row: DocRow) -> Doc:
        """Convert a `DocRow` persistence record into a Pydantic `Doc` model."""
        return Doc(
            doc_id=row.doc_id,
            kind=DocKind(row.kind),
            title=row.title,
            status=DocStatus(row.status),
            body=row.body,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    @staticmethod
    def _to_section_model(row: SectionRow) -> Section:
        """Convert a `SectionRow` persistence record into a Pydantic `Section` model."""
        return Section(
            id=int(row.id or 0),
            doc_id=row.doc_id,
            heading=row.heading,
            level=row.level,
            ord=row.ord,
            gist=row.gist,
            body=row.body,
            token_est=row.token_est,
        )

    @staticmethod
    def _to_section_outline(row: SectionRow) -> SectionOutline:
        """Convert a `SectionRow` persistence record into a lightweight `SectionOutline`."""
        return SectionOutline(
            id=int(row.id or 0),
            heading=row.heading,
            level=row.level,
            ord=row.ord,
            gist=row.gist,
            token_est=row.token_est,
        )

    @staticmethod
    def _to_link_entry(row: LinkRow) -> LinkEntry:
        """Convert a `LinkRow` persistence record into a Pydantic `LinkEntry`."""
        return LinkEntry(
            src_kind=EntityKind(row.src_kind),
            src_id=row.src_id,
            dst_kind=EntityKind(row.dst_kind),
            dst_id=row.dst_id,
            link_type=LinkType(row.link_type),
        )


doc_service = DocService()
