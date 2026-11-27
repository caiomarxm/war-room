"""Public cross-module boundary for the docs module."""

from wr.modules.docs.core.doc_service import AUTO_OUTLINE_TOKEN_THRESHOLD, DocService, doc_service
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
    LinksResult,
    RankedSearchHit,
    SearchHit,
    SearchResult,
    Section,
    SectionOutline,
)

__all__ = [
    "AUTO_OUTLINE_TOKEN_THRESHOLD",
    "Doc",
    "DocArchiveResult",
    "DocFullResult",
    "DocListResult",
    "DocOutlineResult",
    "DocSectionResult",
    "DocService",
    "DocStub",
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
