"""Public cross-module boundary for the docs module."""

from wr.modules.docs.core.doc_service import DocService, doc_service
from wr.modules.docs.core.models import (
    Doc,
    DocArchiveResult,
    DocFullResult,
    DocOutlineResult,
    DocSectionResult,
    DocWriteResult,
    LinkedSectionGist,
    LinkEntry,
    LinksResult,
    RankedSearchHit,
    SearchHit,
    SearchResult,
    Section,
    SectionOutline,
)

__all__ = [
    "Doc",
    "DocArchiveResult",
    "DocFullResult",
    "DocOutlineResult",
    "DocSectionResult",
    "DocService",
    "DocWriteResult",
    "LinkEntry",
    "LinkedSectionGist",
    "LinksResult",
    "RankedSearchHit",
    "SearchHit",
    "SearchResult",
    "Section",
    "SectionOutline",
    "doc_service",
]
