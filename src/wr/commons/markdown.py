"""Pure Markdown parsing, sectioning, gist extraction, link extraction, and query escaping."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Callable

from pydantic import BaseModel, Field

from wr.commons.types import EntityKind, LinkType

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\(([^)]+)\)")
_WIKILINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
_DECISION_ID_RE = re.compile(r"\b(D\d+)\b")
_DOC_ID_CITATION_RE = re.compile(r"\b((?:research|note|design)/[A-Za-z0-9._-]+)\b")
_NON_SLUG_RE = re.compile(r"[^a-z0-9]+")
_FTS_TOKEN_RE = re.compile(r"[\w./-]+")


class ParsedSection(BaseModel):
    """A single section extracted from a Markdown document."""

    heading: str = Field(description="Section heading text, or '(document)' when no H2/H3 headings exist.")
    level: int = Field(description="Heading level (2 or 3, or 0 for heading-less documents).")
    ord: int = Field(description="Zero-based position of the section within the document.")
    gist: str = Field(description="Short summary line of up to 160 characters.")
    body: str = Field(description="Raw Markdown body text of the section.")
    token_est: int = Field(description="Estimated token count computed as max(1, len(body) // 4).")


class ExtractedLink(BaseModel):
    """A cross-entity reference discovered inside Markdown or text content."""

    dst_kind: EntityKind = Field(description="Target entity category inferred from the reference.")
    dst_id: str = Field(description="Normalized target identifier.")
    link_type: LinkType = Field(default=LinkType.REF, description="Relationship type for the link.")


def estimate_tokens(text: str) -> int:
    """Estimate token count using the 4-characters-per-token rule with a minimum of 1."""
    return max(1, len(text) // 4)


def compute_text_hash(text: str) -> str:
    """Return a stable SHA-256 hex digest for normalized text comparisons."""
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def normalize_slug(raw: str) -> str:
    """Normalize a topic or phase slug: strip, NFC, lowercase, dash-separated, collapsed."""
    cleaned = unicodedata.normalize("NFC", raw.strip()).lower()
    cleaned = re.sub(r"[^a-z0-9-]+", "-", cleaned)
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    return cleaned.strip("-")


def slugify_identifier(raw_text: str, *, max_length: int = 48) -> str:
    """Turn free text into a clean lowercase dash-separated identifier."""
    collapsed = _NON_SLUG_RE.sub("-", raw_text.lower()).strip("-")
    if len(collapsed) > max_length:
        collapsed = collapsed[:max_length].rstrip("-")
    return collapsed


def allocate_unique_slug(
    raw_text: str,
    *,
    is_taken: Callable[[str], bool],
    max_length: int = 48,
    fallback: str = "item",
) -> str:
    """Generate a unique slug from `raw_text`, appending `-2`, `-3`, ... on collision."""
    base_slug = slugify_identifier(raw_text, max_length=max_length) or fallback
    if not is_taken(base_slug):
        return base_slug

    suffix = 2
    while True:
        candidate = f"{base_slug}-{suffix}"
        if not is_taken(candidate):
            return candidate
        suffix += 1


def extract_first_gist(body: str, *, max_length: int = 160) -> str:
    """Extract the first meaningful non-empty line from a section body, capped at `max_length`."""
    in_fence = False
    for raw_line in body.splitlines():
        stripped = raw_line.strip()
        if _FENCE_RE.match(stripped):
            in_fence = not in_fence
            continue
        if in_fence or not stripped:
            continue
        cleaned = re.sub(r"^[-*+\d.]+\s+", "", stripped)
        cleaned = re.sub(r"^#+\s+", "", cleaned).strip()
        if not cleaned or cleaned in ("---", "***", "___"):
            continue
        if len(cleaned) > max_length:
            return cleaned[: max_length - 1] + "…"
        return cleaned
    return ""


def split_markdown_sections(markdown_body: str) -> list[ParsedSection]:
    """Split Markdown content into ordered sections on H2 (`##`) and H3 (`###`) headings.

    Level-1 (`#`) headings are treated as document titles rather than section rows.
    If no H2 or H3 headings exist, the entire document becomes one `(document)` section with level 0.
    """
    lines = markdown_body.splitlines()
    heading_positions: list[tuple[int, int, str]] = []
    in_fence = False

    for index, line in enumerate(lines):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = _HEADING_RE.match(line)
        if not match:
            continue
        level = len(match.group(1))
        if level in (2, 3):
            heading_positions.append((index, level, match.group(2).strip()))

    if not heading_positions:
        trimmed = markdown_body.strip()
        return [
            ParsedSection(
                heading="(document)",
                level=0,
                ord=0,
                gist=extract_first_gist(trimmed),
                body=trimmed,
                token_est=estimate_tokens(trimmed),
            )
        ]

    sections: list[ParsedSection] = []
    for order, (line_index, level, heading_text) in enumerate(heading_positions):
        next_start = heading_positions[order + 1][0] if order + 1 < len(heading_positions) else len(lines)
        section_body = "\n".join(lines[line_index + 1 : next_start]).strip()
        sections.append(
            ParsedSection(
                heading=heading_text,
                level=level,
                ord=order,
                gist=extract_first_gist(section_body),
                body=section_body,
                token_est=estimate_tokens(section_body),
            )
        )
    return sections


def classify_link_target(
    raw_target: str,
    *,
    known_ticket_ids: set[str] | None = None,
) -> tuple[EntityKind, str] | None:
    """Normalize a Markdown or wikilink target and infer its entity kind."""
    cleaned = raw_target.strip()
    if not cleaned or cleaned.startswith("#"):
        return None
    if "://" in cleaned or cleaned.startswith("mailto:"):
        return None

    cleaned = cleaned.split("#", maxsplit=1)[0].split("?", maxsplit=1)[0].strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.removesuffix(".md").strip("/")
    if not cleaned:
        return None

    if cleaned.lower().startswith("ticket:"):
        ticket_id = cleaned.split(":", maxsplit=1)[1].strip()
        return (EntityKind.TICKET, ticket_id) if ticket_id else None
    if re.fullmatch(r"D\d+", cleaned, flags=re.IGNORECASE):
        return EntityKind.DECISION, cleaned.upper()
    if cleaned.startswith(("artifacts/", "prototypes/")):
        return EntityKind.ARTIFACT, cleaned
    if known_ticket_ids and cleaned in known_ticket_ids:
        return EntityKind.TICKET, cleaned
    return EntityKind.DOC, cleaned


def extract_markdown_links(
    markdown_body: str,
    *,
    self_id: str | None = None,
    known_ticket_ids: set[str] | None = None,
) -> list[ExtractedLink]:
    """Extract deduplicated `[text](target)`, `[[wikilink]]`, and explicit citations from Markdown or prose."""
    if not markdown_body.strip():
        return []

    discovered: list[ExtractedLink] = []
    seen: set[tuple[EntityKind, str, LinkType]] = set()

    def record(kind: EntityKind, dst_id: str, link_type: LinkType = LinkType.REF) -> None:
        if self_id and dst_id == self_id:
            return
        key = (kind, dst_id, link_type)
        if key in seen:
            return
        seen.add(key)
        discovered.append(ExtractedLink(dst_kind=kind, dst_id=dst_id, link_type=link_type))

    for match in _MD_LINK_RE.finditer(markdown_body):
        classified = classify_link_target(match.group(2), known_ticket_ids=known_ticket_ids)
        if classified:
            record(classified[0], classified[1])

    for match in _WIKILINK_RE.finditer(markdown_body):
        raw_inner = match.group(1).split("|", maxsplit=1)[0]
        classified = classify_link_target(raw_inner, known_ticket_ids=known_ticket_ids)
        if classified:
            record(classified[0], classified[1])

    for match in _DECISION_ID_RE.finditer(markdown_body):
        record(EntityKind.DECISION, match.group(1).upper())

    for match in _DOC_ID_CITATION_RE.finditer(markdown_body):
        record(EntityKind.DOC, match.group(1))

    if known_ticket_ids:
        for ticket_id in _find_bare_ticket_citations(markdown_body, known_ticket_ids):
            record(EntityKind.TICKET, ticket_id)

    return discovered


def _find_bare_ticket_citations(text_content: str, known_ticket_ids: set[str]) -> list[str]:
    """Find known ticket public IDs cited directly in prose without matching path segments."""
    non_empty = [ticket_id for ticket_id in known_ticket_ids if ticket_id]
    if not non_empty:
        return []
    ordered_ids = sorted(non_empty, key=len, reverse=True)
    pattern = re.compile(
        r"(?<![A-Za-z0-9._/-])("
        + "|".join(re.escape(tid) for tid in ordered_ids)
        + r")(?![A-Za-z0-9_/-]|\.[A-Za-z0-9_-])"
    )
    return [match.group(1) for match in pattern.finditer(text_content)]


def build_fts_match_expression(raw_query: str) -> str:
    """Convert a natural-language search query into a safe FTS5 MATCH expression."""
    raw_tokens = _FTS_TOKEN_RE.findall(raw_query)
    if not raw_tokens:
        return ""

    escaped_tokens: list[str] = []
    for token in raw_tokens:
        safe = token.replace('"', "")
        if not safe:
            continue
        if "-" in safe or "/" in safe or "." in safe:
            escaped_tokens.append(f'"{safe}"')
        else:
            escaped_tokens.append(safe)

    if not escaped_tokens:
        return ""
    if len(escaped_tokens) == 1:
        return escaped_tokens[0]
    return " OR ".join(escaped_tokens)


def extract_query_keywords(question_text: str, *, max_keywords: int = 8) -> str:
    """Extract meaningful search keywords from a ticket question for grilling context."""
    stop_words = {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "do",
        "does",
        "for",
        "from",
        "how",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "should",
        "that",
        "the",
        "this",
        "to",
        "use",
        "we",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
    }
    tokens = re.findall(r"[A-Za-z0-9_-]{3,}", question_text)
    keywords: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        lowered = token.lower()
        if lowered in stop_words or lowered in seen:
            continue
        seen.add(lowered)
        keywords.append(token)
        if len(keywords) >= max_keywords:
            break
    return " ".join(keywords)
