"""Token-bounded JSON serialization and compact human text formatting for CLI output."""

from __future__ import annotations

import copy
import json
from typing import Any

from pydantic import BaseModel

COMMAND_TOKEN_CAPS: dict[str, int] = {
    "resume": 600,
    "grill": 600,
    "search": 500,
    "ready": 500,
    "claim": 400,
    "read": 1500,
    "default": 400,
}

# Order in which list fields are trimmed when enforcing output token budgets.
_TRIMMABLE_LIST_KEYS: tuple[str, ...] = (
    "sections",
    "hits",
    "search_hits",
    "linked_sections",
    "linked_decisions",
    "transitions",
    "phase_history",
    "open_grilling_tickets",
    "active_decisions",
    "open_tickets",
    "in_progress_tickets",
    "tickets",
    "docs",
    "outbound",
    "inbound",
    "db_candidates",
    "reclaimable_prototypes",
    "disk_orphans",
    "archived_rows",
    "pruned_paths",
    "frontier",
    "rooms",
    "open_fog",
    "entries",
    "items",
    "destination_history",
    "rules",
    "topics",
    "phases",
    "decisions",
    "conflicts",
)

# Order in which verbose string fields are shortened if list trimming alone is not enough.
_TRIMMABLE_STRING_KEYS: tuple[str, ...] = (
    "body",
    "detail",
    "answer",
    "question",
    "description",
    "gist",
    "summary",
    "note",
    "destination",
    "goal",
)


def more_footer(hidden: int, command: str) -> str:
    """Footer for cut text output: how many items are hidden and the command that shows them."""
    return f"... {hidden} more hidden: `{command}`"


CUT_MARKER = " […]"


def cut_text(text: str, limit: int) -> str:
    """Shorten `text` to at most `limit` chars, ending on a word boundary with a visible `[…]` marker."""
    if len(text) <= limit:
        return text
    head = text[: max(1, limit - len(CUT_MARKER))]
    boundary = head.rfind(" ")
    if boundary >= len(head) // 2:
        head = head[:boundary]
    return head.rstrip(" ,;:-") + CUT_MARKER


def get_command_token_cap(command_key: str) -> int:
    """Return the configured default token budget for a CLI command."""
    return COMMAND_TOKEN_CAPS.get(command_key, COMMAND_TOKEN_CAPS["default"])


def render_json_payload(
    payload: BaseModel | dict[str, Any],
    *,
    command_key: str = "default",
    full: bool = False,
    next_cmd: str | None = None,
) -> str:
    """Serialize a Pydantic model or dictionary to JSON, enforcing the command token cap.

    When `full` is False and the serialized JSON exceeds `cap * 4` characters, list and long
    string fields are trimmed until the output fits under the cap, setting `"truncated": true`,
    `"hidden"` (items dropped per list) and `"next_cmd"` so callers know how to retrieve the full data.
    """
    raw_data = payload.model_dump(mode="json", exclude_none=True) if isinstance(payload, BaseModel) else dict(payload)
    if full:
        return json.dumps(raw_data, ensure_ascii=False, indent=2)

    token_cap = get_command_token_cap(command_key)
    max_chars = token_cap * 4 - 1  # Leave room for trailing newline so len(stdout) // 4 <= token_cap.

    pretty = json.dumps(raw_data, ensure_ascii=False, indent=2)
    if len(pretty) <= max_chars:
        return pretty

    compact = json.dumps(raw_data, ensure_ascii=False, separators=(",", ":"))
    if len(compact) <= max_chars:
        return compact

    trimmed = _trim_payload_to_budget(
        raw_data,
        max_chars=max_chars,
        next_cmd=next_cmd or "wr --full",
    )
    return json.dumps(trimmed, ensure_ascii=False, separators=(",", ":"))


_PROTECTED_STRING_KEYS: frozenset[str] = frozenset({"next_cmd", "slug", "public_id", "id"})
_ESSENTIAL_TOP_LEVEL_KEYS: frozenset[str] = frozenset(
    {"truncated", "hidden", "next_cmd", "slug", "room", "id", "public_id", "doc_id", "artifact_id", "status"}
)


def format_byte_size(num_bytes: int) -> str:
    """Format a byte count into a compact human-readable string (B, KB, MB, GB)."""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    size = float(num_bytes)
    for unit in ("KB", "MB", "GB", "TB"):
        size /= 1024.0
        if size < 1024.0 or unit == "TB":
            return f"{size:.2f} {unit}"
    return f"{num_bytes} B"


def _compact_json_length(data: dict[str, Any]) -> int:
    """Return the serialized compact JSON character length of `data`."""
    return len(json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def _trim_payload_to_budget(data: dict[str, Any], *, max_chars: int, next_cmd: str) -> dict[str, Any]:
    """Iteratively shrink list items and verbose strings until compact JSON fits `max_chars`."""
    working = copy.deepcopy(data)
    working["truncated"] = True
    working["hidden"] = dict(working.get("hidden") or {})
    working["next_cmd"] = next_cmd

    if _shorten_long_top_level_strings(working, max_chars=max_chars):
        return working
    if _trim_longest_list_fields(working, max_chars=max_chars):
        return working
    if _shorten_nested_strings(working, max_chars=max_chars):
        return working
    _drop_non_essential_keys(working, max_chars=max_chars)
    return working


def _shorten_long_top_level_strings(working: dict[str, Any], *, max_chars: int) -> bool:
    """Shorten overly verbose top-level string fields first, returning True once under budget."""
    for key in _TRIMMABLE_STRING_KEYS:
        if _compact_json_length(working) <= max_chars:
            return True
        value = working.get(key)
        if isinstance(value, str) and len(value) > 240:
            working[key] = cut_text(value, 240)
    return _compact_json_length(working) <= max_chars


def _find_longest_trimmable_list(working: dict[str, Any]) -> str | None:
    """Return the key of the longest non-empty trimmable list in `working`, or None."""
    best_key: str | None = None
    best_len = 0
    for key in _TRIMMABLE_LIST_KEYS:
        value = working.get(key)
        if isinstance(value, list) and len(value) > best_len:
            best_key = key
            best_len = len(value)
    return best_key


def _trim_longest_list_fields(working: dict[str, Any], *, max_chars: int) -> bool:
    """Pop items from the longest trimmable list until under budget or all lists are empty."""
    while _compact_json_length(working) > max_chars:
        best_key = _find_longest_trimmable_list(working)
        if best_key is None:
            return False
        working[best_key].pop()
        _count_hidden(working, best_key, 1)
    return True


def _count_hidden(working: dict[str, Any], key: str, count: int) -> None:
    """Record `count` more items dropped from list field `key`."""
    hidden = working["hidden"]
    hidden[key] = hidden.get(key, 0) + count


def _shorten_nested_strings(working: dict[str, Any], *, max_chars: int) -> bool:
    """Progressively tighten nested string lengths until compact JSON fits `max_chars`."""
    for limit in (120, 60, 32):
        if _compact_json_length(working) <= max_chars:
            return True
        _truncate_strings_recursive(working, max_str_len=limit, protected_keys=_PROTECTED_STRING_KEYS)
    return _compact_json_length(working) <= max_chars


def _drop_non_essential_keys(working: dict[str, Any], *, max_chars: int) -> None:
    """Drop non-essential top-level keys as a last resort to stay under `max_chars`."""
    for key in list(working.keys()):
        if _compact_json_length(working) <= max_chars:
            return
        if key in _ESSENTIAL_TOP_LEVEL_KEYS:
            continue
        dropped = working.pop(key, None)
        if isinstance(dropped, list) and dropped:
            _count_hidden(working, key, len(dropped))


def _truncate_strings_recursive(
    node: Any,
    *,
    max_str_len: int,
    protected_keys: frozenset[str],
) -> None:
    """Shorten string values in place across nested dicts and lists."""
    if isinstance(node, dict):
        _truncate_dict_strings(node, max_str_len=max_str_len, protected_keys=protected_keys)
    elif isinstance(node, list):
        _truncate_list_strings(node, max_str_len=max_str_len, protected_keys=protected_keys)


def _truncate_dict_strings(
    mapping: dict[str, Any],
    *,
    max_str_len: int,
    protected_keys: frozenset[str],
) -> None:
    """Truncate string values in a dictionary while respecting `protected_keys`."""
    for key, value in list(mapping.items()):
        if key in protected_keys:
            continue
        if isinstance(value, str) and len(value) > max_str_len:
            mapping[key] = cut_text(value, max_str_len)
        else:
            _truncate_strings_recursive(value, max_str_len=max_str_len, protected_keys=protected_keys)


def _truncate_list_strings(
    items: list[Any],
    *,
    max_str_len: int,
    protected_keys: frozenset[str],
) -> None:
    """Truncate string elements in a list and recurse into nested containers."""
    for idx, item in enumerate(items):
        if isinstance(item, str) and len(item) > max_str_len:
            items[idx] = cut_text(item, max_str_len)
        else:
            _truncate_strings_recursive(item, max_str_len=max_str_len, protected_keys=protected_keys)
