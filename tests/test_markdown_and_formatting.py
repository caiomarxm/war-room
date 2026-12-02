"""Pure unit tests for Markdown parsing, link extraction, query escaping, and token budgets."""

from __future__ import annotations

import json

from pydantic import BaseModel

from wr.commons.formatting import format_byte_size, get_command_token_cap, render_json_payload
from wr.commons.markdown import (
    build_fts_match_expression,
    classify_link_target,
    estimate_tokens,
    extract_first_gist,
    extract_markdown_links,
    extract_query_keywords,
    normalize_slug,
    slugify_identifier,
    split_markdown_sections,
)
from wr.commons.types import EntityKind


class _HeavyPayload(BaseModel):
    slug: str
    body: str
    open_tickets: list[dict[str, str]]


def test_split_markdown_sections_ignores_h1_and_code_fences() -> None:
    """H1 is ignored as a section, fenced code headings are ignored, and H2/H3 are ordered."""
    long_para = "A" * 220
    md = (
        "# Ignored Title\n\n"
        "Intro text.\n\n"
        "## Methodology\n"
        "```bash\n"
        "## not a heading inside code\n"
        "echo ok\n"
        "```\n"
        "Measured latency across 100 sections.\n\n"
        "### Latency results\n"
        f"{long_para}\n"
    )
    sections = split_markdown_sections(md)
    assert len(sections) == 2
    assert sections[0].heading == "Methodology"
    assert sections[0].level == 2
    assert sections[0].ord == 0
    assert sections[0].gist == "Measured latency across 100 sections."
    assert sections[0].token_est == max(1, len(sections[0].body) // 4)

    assert sections[1].heading == "Latency results"
    assert sections[1].level == 3
    assert sections[1].ord == 1
    assert len(sections[1].gist) == 160
    assert sections[1].gist.endswith("…")
    assert sections[1].token_est == estimate_tokens(sections[1].body)


def test_split_markdown_sections_headingless_fallback() -> None:
    """Docs without H2/H3 headings produce one `(document)` section with level 0."""
    sections = split_markdown_sections("# BLUF\n\nWorks cleanly.")
    assert len(sections) == 1
    assert sections[0].heading == "(document)"
    assert sections[0].level == 0
    assert sections[0].ord == 0
    assert "Works cleanly." in sections[0].body


def test_link_extraction_and_classification() -> None:
    """Markdown links, wikilinks, and bare D#/ticket/doc citations are normalized and deduplicated."""
    md = (
        "See [Design](design/v1.md#top), [[D3]], [[research/07-fts|alias]], [[impl-01]], "
        "[external](https://example.com), [proto](prototypes/bench), D4, and ticket 07."
    )
    links = extract_markdown_links(md, self_id="research/current", known_ticket_ids={"impl-01", "07"})
    pairs = {(link.dst_kind, link.dst_id) for link in links}
    assert (EntityKind.DOC, "design/v1") in pairs
    assert (EntityKind.DECISION, "D3") in pairs
    assert (EntityKind.DECISION, "D4") in pairs
    assert (EntityKind.DOC, "research/07-fts") in pairs
    assert (EntityKind.TICKET, "impl-01") in pairs
    assert (EntityKind.TICKET, "07") in pairs
    assert (EntityKind.ARTIFACT, "prototypes/bench") in pairs
    assert classify_link_target("mailto:a@b.com") is None
    assert classify_link_target("#anchor-only") is None
    assert classify_link_target("ticket:impl-02") == (EntityKind.TICKET, "impl-02")


def test_fts_expression_keywords_slugs_and_sizes() -> None:
    """FTS5 escaping quotes hyphenated slugs; helpers handle edge cases cleanly."""
    assert build_fts_match_expression("07-fts5-bench tokenizer") == '"07-fts5-bench" OR tokenizer'
    assert build_fts_match_expression("porter") == "porter"
    assert build_fts_match_expression("   ") == ""
    assert "tokenizer" in extract_query_keywords("Which SQLite tokenizer should wr use?")
    assert slugify_identifier("  Hello, World! 2026  ") == "hello-world-2026"
    assert normalize_slug("  API / Auth_Flow & v2  ") == "api-auth-flow-v2"
    assert normalize_slug("Architecture") == "architecture"
    assert normalize_slug("  ---  ") == ""
    assert extract_first_gist("\n---\n- Bullet summary\n") == "Bullet summary"
    assert format_byte_size(512) == "512 B"
    assert format_byte_size(2048).endswith("KB")
    assert format_byte_size(5 * 1024 * 1024).endswith("MB")


def test_render_json_payload_enforces_token_caps_and_full_override() -> None:
    """Oversized payloads truncate cleanly under the command token cap and set next_cmd."""
    payload = _HeavyPayload(
        slug="heavy",
        body="word " * 800,
        open_tickets=[{"public_id": f"t-{i}", "title": f"Long ticket description number {i} " * 5} for i in range(40)],
    )
    for cmd_key in ("resume", "grill", "search", "ready", "claim", "default"):
        cap = get_command_token_cap(cmd_key)
        rendered = render_json_payload(payload, command_key=cmd_key, full=False, next_cmd="wr resume --full")
        assert len(rendered) // 4 <= cap
        parsed = json.loads(rendered)
        assert parsed["truncated"] is True
        assert parsed["next_cmd"] == "wr resume --full"

    full_rendered = render_json_payload(payload, command_key="resume", full=True)
    full_parsed = json.loads(full_rendered)
    assert "truncated" not in full_parsed
    assert len(full_parsed["open_tickets"]) == 40


def test_render_json_payload_trims_phase_history_transitions_incrementally() -> None:
    """Oversized `wr phase history --json` trims `transitions` items instead of dropping the key."""
    payload = {
        "slug": "alpha",
        "transitions": [
            {"id": i, "phase": f"phase-{i}", "goal": f"Long goal description number {i} " * 4, "note": "Note"}
            for i in range(40)
        ],
    }
    rendered = render_json_payload(payload, command_key="default", full=False, next_cmd="wr phase history --full")
    assert len(rendered) // 4 <= get_command_token_cap("default")
    parsed = json.loads(rendered)
    assert parsed["truncated"] is True
    assert "transitions" in parsed
    assert 0 < len(parsed["transitions"]) < 40
