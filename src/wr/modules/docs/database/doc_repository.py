"""Repository encapsulating all SQLModel queries for docs, sections, and links."""

from __future__ import annotations

from sqlalchemy import delete
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import Session, asc, select

from wr.commons.types import DocKind, DocStatus, EntityKind, LinkType
from wr.database.repository import BaseRepository
from wr.modules.docs.database.tables import DocRow, LinkRow, SectionRow


class DocRepository(BaseRepository[DocRow]):
    """Stateless repository managing documents, their parsed sections, and graph links."""

    model_class = DocRow

    def get_by_doc_id(self: DocRepository, session: Session, doc_id: str) -> DocRow | None:
        """Fetch a document row by its `doc_id` slug."""
        return self.get_by_pk(session, doc_id)

    def list_all_docs(self: DocRepository, session: Session) -> list[DocRow]:
        """Return every document in the war room ordered by `doc_id`."""
        statement = select(DocRow).order_by(asc(DocRow.doc_id))
        return list(session.exec(statement).all())

    def list_docs_by_kind_and_status(
        self: DocRepository,
        session: Session,
        *,
        kind: DocKind,
        status: DocStatus = DocStatus.ACTIVE,
    ) -> list[DocRow]:
        """Return all documents of a specific kind and lifecycle status ordered by `doc_id`."""
        statement = (
            select(DocRow).where(DocRow.kind == kind.value, DocRow.status == status.value).order_by(asc(DocRow.doc_id))
        )
        return list(session.exec(statement).all())

    def replace_sections_for_doc(
        self: DocRepository,
        session: Session,
        doc_id: str,
        sections: list[SectionRow],
    ) -> list[SectionRow]:
        """Delete existing sections for `doc_id` (clearing FTS5 via triggers) and insert fresh rows."""
        session.execute(delete(SectionRow).where(SectionRow.doc_id == doc_id))
        session.flush()
        inserted: list[SectionRow] = []
        for section in sections:
            session.add(section)
            inserted.append(section)
        session.flush()
        for section in inserted:
            session.refresh(section)
        return inserted

    def list_sections_for_doc(self: DocRepository, session: Session, doc_id: str) -> list[SectionRow]:
        """Return all sections belonging to `doc_id` in document order."""
        statement = select(SectionRow).where(SectionRow.doc_id == doc_id).order_by(asc(SectionRow.ord))
        return list(session.exec(statement).all())

    def list_all_sections(self: DocRepository, session: Session) -> list[SectionRow]:
        """Return every section row stored in the war room."""
        statement = select(SectionRow).order_by(asc(SectionRow.doc_id), asc(SectionRow.ord))
        return list(session.exec(statement).all())

    def replace_outbound_links(
        self: DocRepository,
        session: Session,
        *,
        src_kind: EntityKind,
        src_id: str,
        links: list[LinkRow],
    ) -> list[LinkRow]:
        """Replace all outbound `links` rows originating from `(src_kind, src_id)`."""
        session.execute(
            delete(LinkRow).where(
                LinkRow.src_kind == src_kind.value,
                LinkRow.src_id == src_id,
            )
        )
        session.flush()
        return self.add_links(session, links)

    def add_links(self: DocRepository, session: Session, links: list[LinkRow]) -> list[LinkRow]:
        """Batch-insert deduplicated link rows using the database uniqueness constraint."""
        unique_rows: list[LinkRow] = []
        seen_keys: set[tuple[str, str, str, str, str]] = set()
        for link in links:
            key = (link.src_kind, link.src_id, link.dst_kind, link.dst_id, link.link_type)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            unique_rows.append(link)

        if not unique_rows:
            return []

        payload = [
            {
                "src_kind": row.src_kind,
                "src_id": row.src_id,
                "dst_kind": row.dst_kind,
                "dst_id": row.dst_id,
                "link_type": row.link_type,
            }
            for row in unique_rows
        ]
        statement = sqlite_insert(LinkRow).values(payload).on_conflict_do_nothing()
        session.execute(statement)
        session.flush()
        return unique_rows

    def add_single_link(
        self: DocRepository,
        session: Session,
        *,
        src_kind: EntityKind,
        src_id: str,
        dst_kind: EntityKind,
        dst_id: str,
        link_type: LinkType,
    ) -> LinkRow:
        """Insert one cross-entity link if it does not already exist."""
        row = LinkRow(
            src_kind=src_kind.value,
            src_id=src_id,
            dst_kind=dst_kind.value,
            dst_id=dst_id,
            link_type=link_type.value,
        )
        return self.add_links(session, [row])[0]

    def list_outbound_links(
        self: DocRepository,
        session: Session,
        *,
        src_kind: EntityKind,
        src_id: str,
    ) -> list[LinkRow]:
        """Return all outbound links originating from `(src_kind, src_id)`."""
        statement = (
            select(LinkRow)
            .where(LinkRow.src_kind == src_kind.value, LinkRow.src_id == src_id)
            .order_by(asc(LinkRow.id))
        )
        return list(session.exec(statement).all())

    def list_inbound_links(
        self: DocRepository,
        session: Session,
        *,
        dst_kind: EntityKind,
        dst_id: str,
    ) -> list[LinkRow]:
        """Return all inbound links pointing to `(dst_kind, dst_id)`."""
        statement = (
            select(LinkRow)
            .where(LinkRow.dst_kind == dst_kind.value, LinkRow.dst_id == dst_id)
            .order_by(asc(LinkRow.id))
        )
        return list(session.exec(statement).all())

    def list_all_links(self: DocRepository, session: Session) -> list[LinkRow]:
        """Return every row in the `links` table for full graph traversal."""
        statement = select(LinkRow).order_by(asc(LinkRow.id))
        return list(session.exec(statement).all())


doc_repository = DocRepository()
