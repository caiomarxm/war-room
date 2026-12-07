"""Hard length limits on short fields; long detail belongs in a doc."""

from __future__ import annotations

from wr.commons.errors import ValidationError

MAX_TICKET_QUESTION_CHARS = 800
MAX_DECISION_SUMMARY_CHARS = 300


def enforce_max_length(text: str, *, limit: int, field: str) -> None:
    """Reject `text` longer than `limit`; never truncate it."""
    if len(text) <= limit:
        return
    raise ValidationError(
        f"{field} is {len(text)} chars; the limit is {limit}. Nothing was saved.",
        hint="Move the detail into a doc (`wr doc add <id> --stdin`) and point to it here.",
    )
