"""Comprehensive tests for `wr` v2 (`D22`–`D30`): schema v3 migration, strict registries,
deferred `--until` gates + auto-wake, scoped rules, live-hydrated unified search,
conflict/supersession surfacing, batch/range reads, and clean-break 13-verb CLI.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from sqlmodel import Session

from tests.conftest import CliResult, invoke_wr
from wr.database.engine import create_war_room_engine, ensure_database_ready
from wr.database.meta_repository import meta_repository


def _invoke(root: Path, args: list[str], *, input_text: str | None = None) -> CliResult:
    return invoke_wr(args, wr_home=root, input_text=input_text)


def _json(root: Path, args: list[str], *, input_text: str | None = None) -> dict:
    res = _invoke(root, args + ["--json"], input_text=input_text)
    assert res.exit_code == 0, f"cmd={args} failed: stdout={res.stdout!r} stderr={res.stderr!r}"
    return json.loads(res.stdout)


def _text(root: Path, args: list[str], *, input_text: str | None = None) -> str:
    res = _invoke(root, args, input_text=input_text)
    assert res.exit_code == 0, f"cmd={args} failed: stdout={res.stdout!r} stderr={res.stderr!r}"
    return res.stdout


def _create_v2_database(db_path: Path) -> None:
    """Create a realistic v2 `warroom.db` fixture matching the real v2 schema."""
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript("""
            PRAGMA foreign_keys = ON;
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO meta(key, value) VALUES
                ('schema_version', '2'),
                ('last_decision_id', '3'),
                ('last_fog_id', '1'),
                ('last_out_id', '1');

            CREATE TABLE room (
                slug TEXT PRIMARY KEY,
                destination TEXT NOT NULL DEFAULT '',
                frontier TEXT NOT NULL DEFAULT '',
                phase TEXT NOT NULL DEFAULT 'Explore',
                goal TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            INSERT INTO room(slug, destination, frontier, phase, goal, notes, created_at, updated_at) VALUES (
                'legacy-v2', 'Migrate cleanly', '', 'Design / Plan', 'Lock v3',
                '- Never touch live DBs\n* Keep stdout small\nPlain rule line\n\n',
                '2026-01-01 00:00:00', '2026-01-02 00:00:00'
            );

            CREATE TABLE phase_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phase TEXT NOT NULL,
                goal TEXT NOT NULL DEFAULT '',
                note TEXT NOT NULL DEFAULT '',
                set_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            INSERT INTO phase_history(phase, goal, note, set_at) VALUES
                ('Explore', 'Initial discovery', 'init', '2026-01-01 00:00:00'),
                ('Design / Plan', 'Lock v3', 'moving on', '2026-01-02 00:00:00');

            CREATE TABLE destination_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                destination TEXT NOT NULL,
                set_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE docs (
                doc_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL CHECK (kind IN ('research','note','design')),
                title TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                body TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            INSERT INTO docs(doc_id, kind, title, status, body) VALUES (
                'research/legacy', 'research', 'Legacy Notes', 'active',
                '## Findings\nMigrated doc contains unique token phoenix_v2.'
            );

            CREATE TABLE sections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id TEXT NOT NULL REFERENCES docs(doc_id) ON DELETE CASCADE,
                heading TEXT NOT NULL,
                level INTEGER NOT NULL,
                ord INTEGER NOT NULL,
                gist TEXT NOT NULL DEFAULT '',
                body TEXT NOT NULL,
                token_est INTEGER NOT NULL DEFAULT 0
            );
            INSERT INTO sections(doc_id, heading, level, ord, gist, body, token_est) VALUES (
                'research/legacy', 'Findings', 2, 0, 'Migrated doc contains unique token phoenix_v2.',
                'Migrated doc contains unique token phoenix_v2.', 12
            );

            CREATE TABLE tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                public_id TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                ticket_type TEXT NOT NULL CHECK (ticket_type IN ('research','grilling','prototype','impl','task')),
                status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','in_progress','closed','archived')),
                question TEXT NOT NULL DEFAULT '',
                answer TEXT NOT NULL DEFAULT '',
                assignee TEXT,
                claimed_at TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                closed_at TEXT,
                token_budget_hint INTEGER,
                execution_mode TEXT,
                source_fog_id TEXT
            );
            INSERT INTO tickets(id, public_id, title, ticket_type, status, question, answer) VALUES (
                1, '01', 'Audit v2 migration', 'research', 'open',
                'Does FTS5 backfill legacy_ticket_token?', ''
            );

            CREATE TABLE ticket_edges (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                from_ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
                to_ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
                edge_type TEXT NOT NULL CHECK (edge_type IN ('blocks','discovered_from')),
                UNIQUE(from_ticket_id, to_ticket_id, edge_type)
            );

            CREATE TABLE decisions (
                id TEXT PRIMARY KEY,
                summary TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','superseded','archived')),
                superseded_by TEXT REFERENCES decisions(id),
                topic TEXT NOT NULL DEFAULT '',
                source_ticket_id INTEGER REFERENCES tickets(id),
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            INSERT INTO decisions(id, summary, detail, status, topic) VALUES
                ('D1', 'Use SQLite WAL', 'Fast local writes', 'active', 'Architecture'),
                ('D2', 'Keep CLI thin', 'Services own rules', 'active', 'architecture'),
                ('D3', 'Use OAuth2 PKCE', 'Public client auth', 'active', 'API / Auth');

            CREATE TABLE fog_items (
                id TEXT PRIMARY KEY,
                text TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','resolved')),
                resolution_kind TEXT,
                resolution_detail TEXT NOT NULL DEFAULT '',
                resolved_at TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            INSERT INTO fog_items(id, text, status) VALUES
                ('F1', 'Investigate legacy_fog_token edge case', 'open');

            CREATE TABLE fog_ticket_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fog_id TEXT NOT NULL REFERENCES fog_items(id) ON DELETE CASCADE,
                ticket_public_id TEXT NOT NULL
            );

            CREATE TABLE out_of_scope (
                id TEXT PRIMARY KEY,
                what TEXT NOT NULL,
                why TEXT NOT NULL,
                source_kind TEXT NOT NULL DEFAULT 'manual' CHECK (source_kind IN ('manual','fog','ticket')),
                source_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            INSERT INTO out_of_scope(id, what, why) VALUES
                ('O1', 'legacy_out_token clustering', 'Single node only');

            CREATE TABLE artifacts (
                artifact_id TEXT PRIMARY KEY,
                rel_path TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'artifact' CHECK (kind IN ('artifact','prototype')),
                mime TEXT NOT NULL DEFAULT 'application/octet-stream',
                status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','frozen','archived')),
                description TEXT NOT NULL DEFAULT '',
                linked_doc_id TEXT REFERENCES docs(doc_id),
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                src_kind TEXT NOT NULL,
                src_id TEXT NOT NULL,
                dst_kind TEXT NOT NULL,
                dst_id TEXT NOT NULL,
                link_type TEXT NOT NULL DEFAULT 'ref'
                    CHECK (link_type IN ('ref','blocks','evidence','supersedes','artifact')),
                UNIQUE(src_kind, src_id, dst_kind, dst_id, link_type)
            );
            """)
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 1. v2 -> v3 lossless schema migration
# ---------------------------------------------------------------------------


def test_v2_to_v3_lossless_migration_and_idempotency(tmp_path: Path) -> None:
    """Opening a v2 DB upgrades cleanly to v3: normalizes topics & phases, migrates notes->rules, backfills FTS5."""
    root = tmp_path / "home"
    room_dir = root / ".war-rooms" / "legacy-v2"
    room_dir.mkdir(parents=True)
    db_path = room_dir / "warroom.db"
    _create_v2_database(db_path)

    engine = create_war_room_engine(db_path)
    try:
        ensure_database_ready(engine)
        # Second call must be completely idempotent (no duplicate rules/phases/topics)
        ensure_database_ready(engine)
        with Session(engine) as session:
            assert meta_repository.get_value(session, "schema_version") == "4"
    finally:
        engine.dispose()

    # Room phase normalized + room_phases seeded
    show = _json(root, ["room", "show", "-r", "legacy-v2"])
    assert show["room"]["phase"] == "design-plan"
    assert show["room"]["notes"].startswith("- Never touch live DBs")  # legacy column preserved

    phases = _json(root, ["phase", "list", "-r", "legacy-v2"])
    phase_slugs = [p["slug"] for p in phases["phases"]]
    assert "explore" in phase_slugs
    assert "design-plan" in phase_slugs

    # Drifted topics (`Architecture` + `architecture`) merged into `architecture`, `API / Auth` -> `api-auth`
    topics = _json(root, ["decision", "topics", "-r", "legacy-v2"])
    topic_counts = {t["slug"]: t["active_count"] for t in topics["topics"]}
    assert topic_counts == {"api-auth": 1, "architecture": 2}

    # room.notes bullet lines migrated into active `all` rules
    rules = _json(root, ["rule", "list", "-r", "legacy-v2"])
    assert [r["id"] for r in rules["rules"]] == ["R1", "R2", "R3"]
    assert [r["text"] for r in rules["rules"]] == [
        "Never touch live DBs",
        "Keep stdout small",
        "Plain rule line",
    ]
    assert all(r["scope"] == "all" and r["status"] == "active" for r in rules["rules"])

    # Unified FTS5 backfilled for docs, decisions, tickets, fog, out
    for query, expected_kind in [
        ("phoenix_v2", "doc"),
        ("PKCE", "decision"),
        ("legacy_ticket_token", "ticket"),
        ("legacy_fog_token", "fog"),
        ("legacy_out_token", "out"),
    ]:
        res = _json(root, ["search", query, "-r", "legacy-v2"])
        assert any(h["kind"] == expected_kind for h in res["hits"]), f"missing {expected_kind} for {query}"

    # Rebuilt tables accept v3 values ('deferred', 'contradicts')
    _text(root, ["ticket", "defer", "01", "--until", "explore", "-r", "legacy-v2"])
    _text(root, ["fog", "defer", "F1", "--until", "explore", "-r", "legacy-v2"])
    _text(
        root,
        ["decision", "add", "Switch to Postgres", "--topic", "architecture", "--contradicts", "D1", "-r", "legacy-v2"],
    )


# ---------------------------------------------------------------------------
# 2. Strict decision topics, topics merge, decision list filters
# ---------------------------------------------------------------------------


def test_strict_decision_topics_merge_and_list_filters(tmp_path: Path) -> None:
    """Topics reject typos with suggestions, register via `--new-topic`/`topics add`, and merge cleanly."""
    root = tmp_path / "home"
    root.mkdir()
    room = "topics-room"
    _text(root, ["room", "init", room, "--destination", "Test strict topics"])

    # Register topic explicitly
    _text(root, ["decision", "topics", "add", "Storage Engine", "--desc", "Persistence layer", "-r", room])
    _text(root, ["decision", "add", "Use WAL", "--topic", "storage-engine", "-r", room])

    # Typo rejected with closest match + hint
    bad = _invoke(root, ["decision", "add", "Use mmap", "--topic", "storage-engin", "-r", room])
    assert bad.exit_code != 0
    assert "storage-engine" in bad.stderr
    assert "--new-topic" in bad.stderr

    # Register new topic inline with --new-topic
    _text(root, ["decision", "add", "Cache queries", "--topic", "Caching", "--new-topic", "-r", room])

    # Ticket close --decide enforces strict topics too
    _text(
        root, ["ticket", "add", "01", "--phase", "explore", "--type", "research", "--title", "Check cache", "-r", room]
    )
    bad_close = _invoke(
        root,
        ["ticket", "close", "01", "--decide", "TTL 60s", "--topic", "cachng", "-r", room],
    )
    assert bad_close.exit_code != 0
    assert "caching" in bad_close.stderr

    _text(
        root,
        [
            "ticket",
            "close",
            "01",
            "--reason",
            "Benchmarked cleanly",
            "--decide",
            "TTL 60s",
            "--detail",
            "Balances freshness",
            "--topic",
            "caching",
            "-r",
            room,
        ],
    )

    # Merge `caching` into `storage-engine`
    merged = _json(root, ["decision", "topics", "merge", "caching", "storage-engine", "-r", room])
    assert merged["decisions_moved"] == 2
    topics_after = _json(root, ["decision", "topics", "-r", room])
    assert [t["slug"] for t in topics_after["topics"]] == ["storage-engine"]
    assert topics_after["topics"][0]["active_count"] == 3

    # Supersede D1 -> D4 and test decision list --topic / --recent / --q / --history
    _text(
        root,
        [
            "decision",
            "supersede",
            "D1",
            "--summary",
            "Use SQLite WAL + NORMAL sync",
            "--topic",
            "storage-engine",
            "-r",
            room,
        ],
    )
    active_list = _text(root, ["decision", "list", "--topic", "storage-engine", "-r", room])
    assert "D4 [storage-engine]: Use SQLite WAL + NORMAL sync" in active_list
    assert "D1 [" not in active_list

    recent_list = _json(root, ["decision", "list", "--recent", "2", "-r", room])
    assert [d["id"] for d in recent_list["decisions"]] == ["D4", "D3"]

    q_list = _json(root, ["decision", "list", "--q", "TTL", "-r", room])
    assert [d["id"] for d in q_list["decisions"]] == ["D3"]

    hist_list = _text(root, ["decision", "list", "--history", "-r", room])
    assert "D1 [storage-engine] [SUPERSEDED -> D4]: Use WAL" in hist_list


# ---------------------------------------------------------------------------
# 3. Strict phases, `--until <phase|ticket>`, auto-wake, manual thaw
# ---------------------------------------------------------------------------


def test_strict_phases_deferred_gates_and_autowake(tmp_path: Path) -> None:
    """Deferred tickets & fog hide from active views, roll up on resume, and wake on phase set/close/thaw."""
    root = tmp_path / "home"
    root.mkdir()
    room = "phase-room"
    _text(root, ["room", "init", room, "--destination", "Test phases & deferrals"])
    _text(root, ["phase", "plan", "hardening", "--desc", "Pre-launch hardening", "-r", room])

    # Unknown phase set fails with suggestion
    bad_phase = _invoke(root, ["phase", "set", "hardenng", "-r", room])
    assert bad_phase.exit_code != 0
    assert "hardening" in bad_phase.stderr
    assert "--new-phase" in bad_phase.stderr

    # Unknown --until target rejected unless --new-phase
    bad_until = _invoke(
        root,
        [
            "ticket",
            "add",
            "01",
            "--type",
            "task",
            "--mode",
            "afk",
            "--title",
            "Later",
            "--until",
            "hardenng",
            "-r",
            room,
        ],
    )
    assert bad_until.exit_code != 0
    assert "hardening" in bad_until.stderr

    # Active anchor ticket 01
    _text(
        root,
        ["ticket", "add", "01", "--phase", "explore", "--type", "research", "--title", "Anchor research", "-r", room],
    )

    # Defer ticket 02 & fog F1 until phase `hardening`
    _text(
        root,
        ["ticket", "add", "02", "--type", "impl", "--title", "Load test", "--until", "hardening", "-r", room],
    )
    _text(root, ["fog", "add", "Check p99 latency under spike", "--until", "hardening", "-r", room])

    # Defer ticket 03 & fog F2 until ticket `01`
    _text(root, ["ticket", "add", "03", "--type", "grilling", "--title", "Pick rollout", "--until", "01", "-r", room])
    _text(root, ["fog", "add", "Revisit cache TTL after 01", "--until", "01", "-r", room])

    # Also test deferring an existing open ticket and fog with --new-phase
    _text(
        root,
        [
            "ticket",
            "add",
            "04",
            "--phase",
            "explore",
            "--type",
            "task",
            "--mode",
            "afk",
            "--title",
            "Release notes",
            "-r",
            room,
        ],
    )
    _text(root, ["ticket", "defer", "04", "--until", "launch", "--new-phase", "-r", room])
    _text(root, ["fog", "add", "Should we blog post?", "-r", room])
    _text(root, ["fog", "defer", "F3", "--until", "launch", "-r", room])

    # Active views hide deferred tickets and deferred fog
    ready_ids = [t["public_id"] for t in _json(root, ["ready", "-r", room])["tickets"]]
    assert ready_ids == ["01"]

    grill_text = _text(root, ["grill", "-r", room])
    assert "Target ticket: none" in grill_text  # ticket 03 is deferred, so no active grilling ticket!
    assert "Open grilling tickets: 0" in grill_text

    fog_open = _json(root, ["fog", "list", "-r", room])
    assert fog_open["items"] == []
    fog_deferred = _json(root, ["fog", "list", "--deferred", "-r", room])
    assert [f["id"] for f in fog_deferred["items"]] == ["F1", "F2", "F3"]

    t_deferred = _json(root, ["ticket", "list", "--deferred", "-r", room])
    assert [t["public_id"] for t in t_deferred["tickets"]] == ["02", "03", "04"]

    # `phase list` shows deferred counts per phase
    phase_list_text = _text(root, ["phase", "list", "-r", room])
    assert "* explore" in phase_list_text
    assert "hardening" in phase_list_text
    assert "1 ticket(s), 1 fog" in phase_list_text

    # `resume` shows 1-line `Deferred: 6 (...)` rollup and hides deferred fog from `Fog open`
    resume_text = _text(root, ["resume", "-r", room])
    assert "Deferred: 6 (" in resume_text
    assert "hardening: 2" in resume_text
    assert "01: 2" in resume_text
    assert "launch: 2" in resume_text
    assert "Fog open" not in resume_text

    # Auto-wake on `ticket close 01` wakes ticket 03 and fog F2!
    close_out = _text(root, ["ticket", "close", "01", "--note", "Done", "-r", room])
    assert "Woken:" in close_out
    assert "03" in close_out and "F2" in close_out

    # Now ticket 03 is open & grillable, and F2 is open!
    assert [t["public_id"] for t in _json(root, ["ready", "-r", room])["tickets"]] == ["03"]
    assert [f["id"] for f in _json(root, ["fog", "list", "-r", room])["items"]] == ["F2"]

    # Auto-wake on `phase set hardening` wakes ticket 02 and fog F1!
    phase_out = _text(root, ["phase", "set", "hardening", "--goal", "Stress test", "-r", room])
    assert "Woken:" in phase_out
    assert "02" in phase_out and "F1" in phase_out

    # Manual `phase thaw launch` wakes ticket 04 and fog F3!
    thaw_out = _text(root, ["phase", "thaw", "launch", "-r", room])
    assert "woken:" in thaw_out.lower()
    assert "04" in thaw_out and "F3" in thaw_out

    # Nothing left deferred
    assert _json(root, ["ticket", "list", "--deferred", "-r", room])["tickets"] == []
    assert _json(root, ["fog", "list", "--deferred", "-r", room])["items"] == []


# ---------------------------------------------------------------------------
# 4. Scoped rules (`wr rule`) + auto-injection
# ---------------------------------------------------------------------------


def test_scoped_rules_auto_injection_and_drop(tmp_path: Path) -> None:
    """Scoped rules inject into `resume` (`all`), `ticket claim`/`read` (ticket type), and `grill` (`grilling`)."""
    root = tmp_path / "home"
    root.mkdir()
    room = "rules-room"
    _text(root, ["room", "init", room, "--destination", "Test scoped rules"])

    _text(root, ["rule", "add", "Global rule for all work", "--for", "all", "-r", room])
    _text(root, ["rule", "add", "Run black and ruff before finish", "--for", "impl", "-r", room])
    _text(root, ["rule", "add", "Keep grilling options under 3", "--for", "grilling", "-r", room])

    # `all` rule appears on `wr resume` (impl/grilling rules do not clutter resume)
    resume_text = _text(root, ["resume", "-r", room])
    assert "Global rule for all work" in resume_text
    assert "Run black and ruff before finish" not in resume_text

    # `impl` rule auto-injects on `ticket claim` and `read <ticket>`
    _text(
        root, ["ticket", "add", "01", "--phase", "explore", "--type", "impl", "--title", "Build endpoint", "-r", room]
    )
    claim_text = _text(root, ["ticket", "claim", "01", "--assignee", "dev", "-r", room])
    assert "Rules (impl):" in claim_text
    assert "Run black and ruff before finish" in claim_text

    _text(root, ["ticket", "unclaim", "01", "-r", room])
    claim_json = _json(root, ["ticket", "claim", "01", "--assignee", "dev", "-r", room])
    assert len(claim_json["rules"]) == 1
    assert claim_json["rules"][0]["id"] == "R2"

    read_ticket_text = _text(root, ["read", "01", "-r", room])
    assert "Rules (impl):" in read_ticket_text
    assert "Run black and ruff before finish" in read_ticket_text

    # `grilling` rule auto-injects on `wr grill`
    _text(root, ["ticket", "add", "02", "--phase", "explore", "--type", "grilling", "--title", "Pick auth", "-r", room])
    grill_text = _text(root, ["grill", "02", "-r", room])
    assert "Rules (grilling):" in grill_text
    assert "Keep grilling options under 3" in grill_text

    grill_json = _json(root, ["grill", "02", "-r", room])
    assert [r["id"] for r in grill_json["rules"]] == ["R3"]

    # Dropping R2 removes it from list and stops auto-injection
    _text(root, ["rule", "drop", "R2", "-r", room])
    assert "R2" not in _text(root, ["rule", "list", "--for", "impl", "-r", room])
    assert "Run black and ruff" not in _text(root, ["read", "01", "-r", room])


# ---------------------------------------------------------------------------
# 5. Unified live-hydrated `wr search` (active vs `--history`)
# ---------------------------------------------------------------------------


def test_unified_search_live_hydration_and_history_flag(tmp_path: Path) -> None:
    """`wr search` spans all 5 kinds, re-hydrates live status, and filters history unless `--history`."""
    root = tmp_path / "home"
    root.mkdir()
    room = "search-room"
    _text(root, ["room", "init", room, "--destination", "Test unified search"])
    _text(root, ["phase", "plan", "later", "-r", room])

    token = "zephyr99"
    _text(
        root,
        ["doc", "add", "research/z", "--kind", "research", "--title", "Zephyr doc", "--stdin", "-r", room],
        input_text=f"## Overview\nDoc mentions {token}.\n",
    )
    _text(root, ["decision", "add", f"Adopt {token} protocol", "--topic", "net", "--new-topic", "-r", room])
    _text(
        root,
        [
            "ticket",
            "add",
            "01",
            "--phase",
            "explore",
            "--type",
            "research",
            "--title",
            f"Investigate {token}",
            "-r",
            room,
        ],
    )
    _text(
        root,
        ["ticket", "add", "02", "--type", "impl", "--title", f"Ship {token}", "--until", "later", "-r", room],
    )
    _text(root, ["fog", "add", f"Open question about {token}", "-r", room])
    _text(root, ["out", "add", f"Legacy {token} bridge", "--why", "Not needed", "-r", room])

    # Default search finds all 6 live items with typed tags
    search_text = _text(root, ["search", token, "--limit", "10", "-r", room])
    assert "[doc]" in search_text
    assert "[decision]" in search_text
    assert "[ticket]" in search_text
    assert "[deferred: later]" in search_text
    assert "[fog]" in search_text
    assert "[out]" in search_text

    # --kind filters work for each kind
    for kind in ("doc", "decision", "ticket", "fog", "out"):
        filtered = _json(root, ["search", token, "--kind", kind, "-r", room])
        assert len(filtered["hits"]) >= 1
        assert all(h["kind"] == kind for h in filtered["hits"])

    # Mutate statuses: archive doc, supersede decision, close ticket 01, resolve fog F1
    _text(root, ["doc", "archive", "research/z", "-r", room])
    _text(
        root,
        ["decision", "supersede", "D1", "--summary", "Adopt newer protocol", "--topic", "net", "-r", room],
    )
    _text(root, ["ticket", "close", "01", "--answer", "Done", "-r", room])
    _text(root, ["fog", "resolve", "F1", "--drop", "Answered", "-r", room])

    # Live hydration hides archived/superseded; closed/resolved stay visible until the phase changes (D10)
    live_hits = _json(root, ["search", token, "--limit", "10", "-r", room])["hits"]
    live_ids = {(h["kind"], h["id"]) for h in live_hits}
    assert ("doc", "research/z") not in live_ids
    assert ("decision", "D1") not in live_ids
    assert ("ticket", "01") in live_ids
    assert ("fog", "F1") in live_ids
    assert ("ticket", "02") in live_ids  # deferred stays searchable!
    assert ("out", "O1") in live_ids

    # A phase change folds closed tickets and resolved fog out of default search
    _text(root, ["phase", "set", "later", "-r", room])
    folded = _json(root, ["search", token, "--limit", "10", "-r", room])
    folded_ids = {(h["kind"], h["id"]) for h in folded["hits"]}
    assert ("ticket", "01") not in folded_ids
    assert ("fog", "F1") not in folded_ids
    assert folded["folded"] == [{"phase": "explore", "tickets": 1, "fog": 1}]

    # `--history` brings them all back with clear status tags
    hist_text = _text(root, ["search", token, "--history", "--limit", "10", "-r", room])
    assert "[archived]" in hist_text
    assert "[superseded -> D2]" in hist_text
    assert "[closed]" in hist_text
    assert "[resolved]" in hist_text


# ---------------------------------------------------------------------------
# 6. Conflict & supersession surfacing + batch/range `wr read`
# ---------------------------------------------------------------------------


def test_read_supersession_conflicts_ranges_links_and_history(tmp_path: Path) -> None:
    """`wr read` inlines current truth for superseded decisions, surfaces conflicts both ways, and supports ranges."""
    root = tmp_path / "home"
    root.mkdir()
    room = "read-room"
    _text(root, ["room", "init", room, "--destination", "Test read surfacing"])

    _text(root, ["decision", "add", "Use REST v1", "--detail", "Initial", "--topic", "api", "--new-topic", "-r", room])
    _text(
        root,
        [
            "decision",
            "supersede",
            "D1",
            "--summary",
            "Use REST v2",
            "--detail",
            "Better pagination",
            "--topic",
            "api",
            "-r",
            room,
        ],
    )
    _text(
        root,
        [
            "decision",
            "supersede",
            "D2",
            "--summary",
            "Use gRPC streaming",
            "--detail",
            "Low latency",
            "--topic",
            "api",
            "-r",
            room,
        ],
    )
    # D4 contradicts D3
    _text(
        root,
        [
            "decision",
            "add",
            "Keep JSON-over-HTTP for browser clients",
            "--topic",
            "api",
            "--contradicts",
            "D3",
            "-r",
            room,
        ],
    )

    # Reading superseded D1 follows chain D1 -> D2 -> D3 and inlines D3 as current truth!
    d1_text = _text(root, ["read", "D1", "-r", room])
    assert "[SUPERSEDED by D2]" in d1_text
    assert "Current truth (D3): Use gRPC streaming" in d1_text

    # Reading with --history shows lineage and timestamps
    d1_hist = _text(root, ["read", "D1", "--history", "-r", room])
    assert "Lineage: D1 -> D2 -> D3" in d1_hist
    assert "valid_until=" in d1_hist
    assert "invalidated_at=" in d1_hist

    # Reading D3 OR D4 surfaces conflict partner inline
    assert "[CONFLICTS with D4]: Keep JSON-over-HTTP for browser clients" in _text(root, ["read", "D3", "-r", room])
    assert "[CONFLICTS with D3]: Use gRPC streaming" in _text(root, ["read", "D4", "-r", room])

    # Batch read & inclusive range silently skip missing IDs (e.g., D5, D6)
    range_text = _text(root, ["read", "D1..D6", "-r", room])
    assert "D1 [" in range_text
    assert "D3 [" in range_text
    assert "D4 [" in range_text

    multi_json = _json(root, ["read", "D1", "D4", "-r", room])
    assert [item["decision"]["id"] for item in multi_json["items"]] == ["D1", "D4"]

    # `--links` works on decisions
    d4_links = _text(root, ["read", "D4", "--links", "-r", room])
    assert "contradicts" in d4_links
    assert "D3" in d4_links


# ---------------------------------------------------------------------------
# 7. Clean-break 13-verb grammar, room rename, artifact dedupe, bounded doc list
# ---------------------------------------------------------------------------


def test_clean_break_13_verbs_room_rename_artifact_dedupe_and_doc_cap(tmp_path: Path) -> None:
    """Old verbs are removed; room rename moves cleanly; artifact add deduplicates; doc list caps at 20."""
    root = tmp_path / "home"
    root.mkdir()
    room = "old-slug"

    # Legacy top-level commands must NOT exist
    for legacy_cmd in (
        ["init", "x", "--destination", "y"],
        ["list"],
        ["decide", "foo"],
        ["supersede", "D1"],
        ["links", "D1"],
        ["artifact", "add", "a.txt", "--kind", "artifact"],
        ["cleanse"],
        ["backup"],
        ["export"],
    ):
        res = _invoke(root, legacy_cmd)
        assert res.exit_code != 0, f"legacy command {legacy_cmd} should be removed!"

    _text(root, ["room", "init", room, "--destination", "Clean break test"])

    # Legacy `room notes` removed
    assert _invoke(root, ["room", "notes", "hello", "-r", room]).exit_code != 0

    # Artifact add deduplicates by rel_path (updates instead of inserting duplicate)
    src1 = tmp_path / "a.txt"
    src1.write_text("v1", encoding="utf-8")
    a1 = _json(
        root,
        [
            "room",
            "artifact",
            "add",
            "artifacts/a.txt",
            "--kind",
            "artifact",
            "--note",
            "first",
            "--file",
            str(src1),
            "-r",
            room,
        ],
    )
    src2 = tmp_path / "a2.txt"
    src2.write_text("v2", encoding="utf-8")
    a2 = _json(
        root,
        [
            "room",
            "artifact",
            "add",
            "artifacts/a.txt",
            "--kind",
            "artifact",
            "--note",
            "updated",
            "--file",
            str(src2),
            "-r",
            room,
        ],
    )
    assert a1["artifact_id"] == a2["artifact_id"]
    assert a2["description"] == "updated"
    assert (root / ".war-rooms" / room / "artifacts" / "a.txt").read_text(encoding="utf-8") == "v2"

    # Doc list caps at 20 unless --full
    for i in range(23):
        _text(
            root,
            ["doc", "add", f"notes/n-{i:02d}", "--kind", "note", "--title", f"Note {i}", "--stdin", "-r", room],
            input_text=f"## Body\nNote {i}\n",
        )
    capped = _text(root, ["doc", "list", "-r", room])
    assert "... 3 more hidden: `wr doc list -r old-slug --full`" in capped
    full_list = _text(root, ["doc", "list", "--full", "-r", room])
    assert "(+3 more" not in full_list
    assert "notes/n-22" in full_list

    # `room rename` moves directory cleanly after WAL checkpoint & updates room.slug
    renamed = _json(root, ["room", "rename", "new-slug", "-r", room])
    assert renamed["old_slug"] == "old-slug"
    assert renamed["new_slug"] == "new-slug"
    assert not (root / ".war-rooms" / "old-slug").exists()
    assert (root / ".war-rooms" / "new-slug" / "warroom.db").exists()
    assert _json(root, ["room", "show", "-r", "new-slug"])["room"]["slug"] == "new-slug"
    assert "notes/n-22" in _text(root, ["doc", "list", "--full", "-r", "new-slug"])
