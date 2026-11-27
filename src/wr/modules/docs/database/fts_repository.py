"""Repository isolating document section FTS5 Porter full-text and ID/path boost queries."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session

from wr.commons.markdown import build_fts_match_expression
from wr.commons.types import DocKind, SearchEntityKind, SearchResultKind

_DOC_KIND_PREFIXES: frozenset[str] = frozenset(kind.value for kind in DocKind)
_PATH_TOKEN_RE = re.compile(r"[A-Za-z0-9._/-]{3,}")
_IDENTIFIER_CHAR_RE = re.compile(r"[/_\-\d]")


class RawSearchMatch(BaseModel):
    """Persistence-layer section search hit returned by FTS5 and ID/path boost queries."""

    entity_kind: SearchEntityKind = Field(description="Entity category ('section').")
    entity_id: str = Field(description="Document ID for the matched section.")
    kind: SearchResultKind = Field(description="Doc kind ('research', 'note', or 'design').")
    heading: str = Field(description="Section heading text.")
    gist: str = Field(description="Short section summary line.")
    section_id: int | None = Field(default=None, description="Section primary key.")
    token_est: int = Field(default=0, description="Estimated token cost of reading this hit.")
    rank: float = Field(description="Combined BM25 / path-boost rank (lower is better).")


class FtsRepository:
    """Stateless repository encapsulating document section FTS5 BM25 and ID/path boost queries."""

    def search_sections(
        self: FtsRepository,
        session: Session,
        *,
        raw_query: str,
        kind: DocKind | None = None,
        limit: int = 5,
    ) -> list[RawSearchMatch]:
        """Search active document sections combining ID/path boosts with Porter FTS5 BM25."""
        cleaned = raw_query.strip()
        if not cleaned:
            return []

        boosted = self._find_path_boosted_sections(session, cleaned, kind=kind, limit=limit)
        fts_hits = self._find_fts_sections(session, cleaned, kind=kind, limit=limit * 5)

        merged: dict[int, RawSearchMatch] = {}
        for hit in boosted + fts_hits:
            if hit.section_id is None:
                continue
            existing = merged.get(hit.section_id)
            if existing is None or hit.rank < existing.rank:
                merged[hit.section_id] = hit

        ordered = sorted(merged.values(), key=lambda item: (item.rank, item.entity_id, item.section_id or 0))
        return ordered[:limit]

    def _find_path_boosted_sections(
        self: FtsRepository,
        session: Session,
        raw_query: str,
        *,
        kind: DocKind | None,
        limit: int,
    ) -> list[RawSearchMatch]:
        """Rank sections whose `doc_id` matches query identifiers or path fragments first."""
        tokens = self._extract_path_boost_tokens(raw_query)
        if not tokens:
            return []

        results: list[RawSearchMatch] = []
        kind_clause = "AND d.kind = :kind" if kind is not None else ""

        for token in tokens:
            is_identifier_like = bool(_IDENTIFIER_CHAR_RE.search(token))
            match_clause = (
                "(d.doc_id = :exact OR d.doc_id LIKE :suffix OR d.doc_id LIKE :contains)"
                if is_identifier_like
                else "(d.doc_id = :exact OR d.doc_id LIKE :suffix)"
            )
            params: dict[str, object] = {
                "exact": token,
                "suffix": f"%/{token}",
                "contains": f"%{token}%",
                "limit": limit,
            }
            if kind is not None:
                params["kind"] = kind.value

            rows = (
                session.execute(
                    text(f"""
                    SELECT s.id, s.doc_id, d.kind, s.heading, s.gist, s.token_est,
                           CASE
                             WHEN d.doc_id = :exact THEN -5000.0
                             WHEN d.doc_id LIKE :suffix THEN -3000.0
                             ELSE -2000.0
                           END AS rank
                    FROM sections s
                    JOIN docs d ON d.doc_id = s.doc_id
                    WHERE d.status = 'active'
                      {kind_clause}
                      AND {match_clause}
                    ORDER BY rank, s.ord
                    LIMIT :limit
                    """),
                    params,
                )
                .mappings()
                .all()
            )
            results.extend(self._map_section_rows(rows))
        return results

    def _find_fts_sections(
        self: FtsRepository,
        session: Session,
        raw_query: str,
        *,
        kind: DocKind | None,
        limit: int,
    ) -> list[RawSearchMatch]:
        """Run a Porter-stemmed FTS5 BM25 query against `sections_fts`."""
        match_expr = build_fts_match_expression(raw_query)
        if not match_expr:
            return []

        kind_clause = "AND d.kind = :kind" if kind is not None else ""
        params: dict[str, object] = {"match_expr": match_expr, "limit": limit}
        if kind is not None:
            params["kind"] = kind.value

        try:
            rows = (
                session.execute(
                    text(f"""
                    SELECT s.id, s.doc_id, d.kind, s.heading, s.gist, s.token_est,
                           bm25(sections_fts) AS rank
                    FROM sections_fts
                    JOIN sections s ON s.id = sections_fts.rowid
                    JOIN docs d ON d.doc_id = s.doc_id
                    WHERE sections_fts MATCH :match_expr
                      AND d.status = 'active'
                      {kind_clause}
                    ORDER BY rank, s.ord
                    LIMIT :limit
                    """),
                    params,
                )
                .mappings()
                .all()
            )
        except OperationalError:
            return []

        return self._map_section_rows(rows)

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

    @staticmethod
    def _map_section_rows(rows: list[object]) -> list[RawSearchMatch]:
        """Convert raw SQL mapping rows into typed `RawSearchMatch` models."""
        return [
            RawSearchMatch(
                entity_kind=SearchEntityKind.SECTION,
                entity_id=row["doc_id"],
                kind=SearchResultKind(row["kind"]),
                heading=row["heading"],
                gist=row["gist"],
                section_id=int(row["id"]),
                token_est=int(row["token_est"]),
                rank=float(row["rank"]),
            )
            for row in rows
        ]


fts_repository = FtsRepository()
