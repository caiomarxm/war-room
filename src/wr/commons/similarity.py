"""Near-duplicate detection for short texts (ticket titles, fog questions)."""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from wr.commons.errors import ConflictError

_WORD_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    [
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
        "the",
        "to",
        "what",
        "when",
        "which",
        "why",
        "with",
    ]
)
NEAR_DUPLICATE_THRESHOLD = 0.7
_MIN_TOKENS_FOR_OVERLAP = 3


def _tokens(text: str) -> set[str]:
    """Return significant lowercase words with a light plural strip."""
    words = (word.removesuffix("s") if len(word) > 3 else word for word in _WORD_RE.findall(text.lower()))
    return {word for word in words if word not in _STOPWORDS}


def similarity(left: str, right: str) -> float:
    """Score 0..1: the higher of character similarity and word overlap (share of the shorter text's words)."""
    char_ratio = SequenceMatcher(None, " ".join(left.lower().split()), " ".join(right.lower().split())).ratio()
    left_tokens, right_tokens = _tokens(left), _tokens(right)
    shorter = min(len(left_tokens), len(right_tokens))
    if shorter < _MIN_TOKENS_FOR_OVERLAP:
        return char_ratio
    overlap = len(left_tokens & right_tokens) / shorter
    return max(char_ratio, overlap)


def find_near_duplicates(text: str, candidates: list[tuple[str, str]], *, limit: int = 3) -> list[tuple[str, str]]:
    """Return up to `limit` `(id, text)` candidates at or above the near-duplicate threshold, closest first."""
    scored = [(similarity(text, cand_text), cand_id, cand_text) for cand_id, cand_text in candidates]
    close = sorted((item for item in scored if item[0] >= NEAR_DUPLICATE_THRESHOLD), key=lambda item: -item[0])
    return [(cand_id, cand_text) for _score, cand_id, cand_text in close[:limit]]


def reject_near_duplicate(text: str, candidates: list[tuple[str, str]], *, noun: str, show_cmd: str) -> None:
    """Raise `ConflictError` naming close matches so the caller can reuse one or rerun with `--force`."""
    matches = find_near_duplicates(text, candidates)
    if not matches:
        return
    listed = "; ".join(f"{cand_id}: {cand_text}" for cand_id, cand_text in matches)
    raise ConflictError(
        f"Possible duplicate {noun}; nothing was created. Close match: {listed}",
        hint=f"Check it with `{show_cmd} <id>`. If yours is different, rerun with --force.",
    )
