"""Repository isolating document section FTS5 Porter nomination + live authority hydration."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from wr.commons.markdown import build_fts_match_expression
from wr.commons.types import DocKind, DocStatus, SearchEntityKind, SearchResultKind
from wr.modules.docs.database.tables import DocRow, SectionRow

_DOC_KIND_PREFIXES: frozenset[str] = frozenset(kind.value for kind in DocKind)
_PATH_TOKEN_RE = re.compile(r"[A-Za-z0-9._/-]{3,}")
_IDENTIFIER_CHAR_RE = re.compile(r"[/_\-\d]")


class RawSearchMatch(BaseModel):
    """Persistence-layer section search hit hydrated from live `docs` and `sections` rows."""

    entity_kind: SearchEntityKind = Field(description="Entity category ('section').")
    entity_id: str = Field(description="Document ID for the matched section.")
    kind: SearchResultKind = Field(default=SearchResultKind.DOC, description="Category ('doc').")
    doc_kind: DocKind = Field(description="Doc kind ('research', 'note', or 'design').")
    status: str = Field(default="active", description="Live document status.")
    heading: str = Field(description="Section heading text.")
    gist: str = Field(description="Short section summary line.")
    section_id: int | None = Field(default=None, description="Section primary key.")
    token_est: int = Field(default=0, description="Estimated token cost of reading this hit.")
    rank: float = Field(description="Combined BM25 / path-boost rank (lower is better).")


class FtsRepository:
    """Stateless repository nominating document sections via FTS5/boost and hydrating live rows."""

    def search_sections(
        self: FtsRepository,
        session: Session,
        *,
        raw_query: str,
        kind: DocKind | None = None,
        limit: int = 5,
        include_history: bool = False,
    ) -> list[RawSearchMatch]:
        """Nominate sections via path-boost + Porter FTS5 BM25, then hydrate live authority rows."""
        cleaned = raw_query.strip()
        if not cleaned:
            return []

        candidate_ranks: dict[int, float] = {}
        for section_id, rank in self._nominate_path_boosted(session, cleaned, limit=limit * 5):
            if section_id not in candidate_ranks or rank < candidate_ranks[section_id]:
                candidate_ranks[section_id] = rank
        for section_id, rank in self._nominate_fts(session, cleaned, limit=limit * 5):
            if section_id not in candidate_ranks or rank < candidate_ranks[section_id]:
                candidate_ranks[section_id] = rank

        if not candidate_ranks:
            return []

        return self._hydrate_live_sections(
            session,
            candidate_ranks=candidate_ranks,
            kind=kind,
            include_history=include_history,
            limit=limit,
        )

    def _nominate_path_boosted(
        self: FtsRepository,
        session: Session,
        raw_query: str,
        *,
        limit: int,
    ) -> list[tuple[int, float]]:
        """Nominate section IDs whose `doc_id` matches query identifiers or path fragments."""
        tokens = self._extract_path_boost_tokens(raw_query)
        if not tokens:
            return []

        nominated: list[tuple[int, float]] = []
        for token in tokens:
            is_identifier_like = bool(_IDENTIFIER_CHAR_RE.search(token))
            match_clause = (
                "(d.doc_id = :exact OR d.doc_id LIKE :suffix OR d.doc_id LIKE :contains)"
                if is_identifier_like
                else "(d.doc_id = :exact OR d.doc_id LIKE :suffix)"
            )
            rows = (
                session.execute(
                    text(f"""
                    SELECT s.id,
                           CASE
                             WHEN d.doc_id = :exact THEN -5000.0
                             WHEN d.doc_id LIKE :suffix THEN -3000.0
                             ELSE -2000.0
                           END AS rank
                    FROM sections s
                    JOIN docs d ON d.doc_id = s.doc_id
                    WHERE {match_clause}
                    ORDER BY rank, s.ord
                    LIMIT :limit
                    """),
                    {
                        "exact": token,
                        "suffix": f"%/{token}",
                        "contains": f"%{token}%",
                        "limit": limit,
                    },
                )
                .mappings()
                .all()
            )
            for row in rows:
                nominated.append((int(row["id"]), float(row["rank"])))
        return nominated

    def _nominate_fts(
        self: FtsRepository,
        session: Session,
        raw_query: str,
        *,
        limit: int,
    ) -> list[tuple[int, float]]:
        """Nominate section IDs via Porter-stemmed FTS5 BM25 against `sections_fts`."""
        match_expr = build_fts_match_expression(raw_query)
        if not match_expr:
            return []

        try:
            rows = (
                session.execute(
                    text("""
                    SELECT rowid AS section_id, bm25(sections_fts) AS rank
                    FROM sections_fts
                    WHERE sections_fts MATCH :match_expr
                    ORDER BY rank
                    LIMIT :limit
                    """),
                    {"match_expr": match_expr, "limit": limit},
                )
                .mappings()
                .all()
            )
        except OperationalError:
            return []

        return [(int(row["section_id"]), float(row["rank"])) for row in rows]

    def _hydrate_live_sections(
        self: FtsRepository,
        session: Session,
        *,
        candidate_ranks: dict[int, float],
        kind: DocKind | None,
        include_history: bool,
        limit: int,
    ) -> list[RawSearchMatch]:
        """Re-read live `sections` and `docs` rows and apply live visibility/kind filters."""
        section_ids = list(candidate_ranks.keys())
        stmt = (
            select(SectionRow, DocRow)
            .join(DocRow, DocRow.doc_id == SectionRow.doc_id)
            .where(SectionRow.id.in_(section_ids))
        )
        pairs = list(session.exec(stmt).all())

        hydrated: list[RawSearchMatch] = []
        for sec, doc in pairs:
            if sec.id is None:
                continue
            if not include_history and doc.status != DocStatus.ACTIVE.value:
                continue
            if kind is not None and doc.kind != kind.value:
                continue
            hydrated.append(
                RawSearchMatch(
                    entity_kind=SearchEntityKind.SECTION,
                    entity_id=doc.doc_id,
                    kind=SearchResultKind.DOC,
                    doc_kind=DocKind(doc.kind),
                    status=doc.status,
                    heading=sec.heading,
                    gist=sec.gist,
                    section_id=int(sec.id),
                    token_est=int(sec.token_est),
                    rank=candidate_ranks[int(sec.id)],
                )
            )

        hydrated.sort(key=lambda item: (item.rank, item.entity_id, item.section_id or 0))
        return hydrated[:limit]

    @staticmethod
    def _extract_path_boost_tokens(raw_query: str) -> list[str]:
        """Extract normalized doc-ID/path candidate tokens, skipping bare doc-kind prefixes."""
        candidates: list[str] = []
        for raw_token in _PATH_TOKEN_RE.findall(raw_query):
            cleaned = raw_token.strip().removesuffix(".md").strip("/")
            if not cleaned or cleaned.lower() in _DOC_KIND_PREFIXES:
                continue
            candidates.append(cleaned)
        return candidates


fts_repository = FtsRepository()
