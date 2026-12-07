"""Idempotent SQLite schema migrations keyed by `meta.schema_version`."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from sqlmodel import Session

from wr.commons.markdown import normalize_slug
from wr.commons.types import utc_now_iso
from wr.database.engine import SCHEMA_VERSION, ensure_fts5_and_triggers, rebuild_all_fts5
from wr.database.meta_repository import MetaRow, meta_repository

_SCHEMA_VERSION_KEY = "schema_version"
_TARGET_SCHEMA_VERSION = str(SCHEMA_VERSION)
_BULLET_PREFIX_RE = re.compile(r"^[-*]\s+")


def _table_columns(engine: Engine, table_name: str) -> set[str]:
    """Return column names present on `table_name` in the live database."""
    inspector = inspect(engine)
    if table_name not in inspector.get_table_names():
        return set()
    return {col["name"] for col in inspector.get_columns(table_name)}


def _drop_all_fts_triggers(engine: Engine) -> None:
    """Drop FTS5 sync triggers before bulk migration updates; recreated and rebuilt afterward."""
    triggers = (
        "sections_ai",
        "sections_ad",
        "sections_au",
        "decisions_ai",
        "decisions_ad",
        "decisions_au",
        "tickets_ai",
        "tickets_ad",
        "tickets_au",
        "fog_ai",
        "fog_ad",
        "fog_au",
        "out_ai",
        "out_ad",
        "out_au",
    )
    with engine.begin() as connection:
        for trig in triggers:
            connection.execute(text(f"DROP TRIGGER IF EXISTS {trig}"))


def run_pending_migrations(engine: Engine) -> None:
    """Apply pending migrations until `meta.schema_version` reaches `SCHEMA_VERSION`."""
    current = 0
    with Session(engine) as session:
        raw = meta_repository.get_value(session, _SCHEMA_VERSION_KEY)
        if raw:
            current = int(raw)
        if current >= SCHEMA_VERSION:
            return

    _drop_all_fts_triggers(engine)

    with Session(engine) as session:
        if current < 2:
            _migrate_to_v2(engine, session)
            session.commit()

    _rebuild_tickets_table_if_needed(engine)
    _rebuild_fog_table_if_needed(engine)
    _rebuild_links_table_if_needed(engine)

    with Session(engine) as session:
        _migrate_to_v3(engine, session)
        session.commit()

    with Session(engine) as session:
        _migrate_to_v4(engine, session)
        session.commit()

    ensure_fts5_and_triggers(engine)
    rebuild_all_fts5(engine)

    with Session(engine) as session:
        from wr.modules.rooms.public import room_service

        room_service.backfill_destination_history(session)
        schema_row = meta_repository.get_by_pk(session, _SCHEMA_VERSION_KEY)
        if schema_row is None:
            meta_repository.save_row(session, MetaRow(key=_SCHEMA_VERSION_KEY, value=_TARGET_SCHEMA_VERSION))
        else:
            schema_row.value = _TARGET_SCHEMA_VERSION
            meta_repository.save_row(session, schema_row)
        session.commit()


def _migrate_to_v2(engine: Engine, session: Session) -> None:
    """Upgrade legacy v1 databases: room notes, fog/out tables, ticket task mode."""
    existing_tables = set(inspect(engine).get_table_names())
    room_cols = _table_columns(engine, "room")
    if "notes" not in room_cols and "room" in existing_tables:
        session.execute(text("ALTER TABLE room ADD COLUMN notes TEXT NOT NULL DEFAULT ''"))

    ticket_cols = _table_columns(engine, "tickets")
    if "execution_mode" not in ticket_cols and "tickets" in existing_tables:
        session.execute(text("ALTER TABLE tickets ADD COLUMN execution_mode TEXT"))
    if "source_fog_id" not in ticket_cols and "tickets" in existing_tables:
        session.execute(text("ALTER TABLE tickets ADD COLUMN source_fog_id TEXT"))

    session.execute(text("""
            CREATE TABLE IF NOT EXISTS destination_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                destination TEXT NOT NULL,
                set_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """))
    session.execute(text("""
            CREATE TABLE IF NOT EXISTS fog_items (
                id TEXT PRIMARY KEY,
                text TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','deferred','resolved')),
                resolution_kind TEXT,
                resolution_detail TEXT NOT NULL DEFAULT '',
                resolved_at TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                until_kind TEXT,
                until_target TEXT,
                deferred_at TEXT
            )
            """))
    session.execute(text("CREATE INDEX IF NOT EXISTS fog_items_status ON fog_items (status)"))
    session.execute(text("""
            CREATE TABLE IF NOT EXISTS fog_ticket_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fog_id TEXT NOT NULL REFERENCES fog_items(id) ON DELETE CASCADE,
                ticket_public_id TEXT NOT NULL
            )
            """))
    session.execute(text("CREATE INDEX IF NOT EXISTS fog_ticket_links_fog ON fog_ticket_links (fog_id)"))
    session.execute(text("""
            CREATE TABLE IF NOT EXISTS out_of_scope (
                id TEXT PRIMARY KEY,
                what TEXT NOT NULL,
                why TEXT NOT NULL,
                source_kind TEXT NOT NULL DEFAULT 'manual'
                    CHECK(source_kind IN ('manual','fog','ticket')),
                source_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """))
    session.execute(text("CREATE INDEX IF NOT EXISTS out_of_scope_source ON out_of_scope (source_kind, source_id)"))


def _migrate_to_v3(engine: Engine, session: Session) -> None:
    """Upgrade v2 databases to v3: registries, rules, decision validity timestamps, data normalization."""
    existing_tables = set(inspect(engine).get_table_names())
    decision_cols = _table_columns(engine, "decisions")
    if "decisions" in existing_tables:
        if "valid_until" not in decision_cols:
            session.execute(text("ALTER TABLE decisions ADD COLUMN valid_until TEXT"))
        if "invalidated_at" not in decision_cols:
            session.execute(text("ALTER TABLE decisions ADD COLUMN invalidated_at TEXT"))

    session.execute(text("""
            CREATE TABLE IF NOT EXISTS room_phases (
                slug TEXT PRIMARY KEY,
                ord INTEGER NOT NULL DEFAULT 0,
                description TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """))
    session.execute(text("""
            CREATE TABLE IF NOT EXISTS decision_topics (
                slug TEXT PRIMARY KEY,
                description TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """))
    session.execute(text("""
            CREATE TABLE IF NOT EXISTS rules (
                id TEXT PRIMARY KEY,
                text TEXT NOT NULL,
                scope TEXT NOT NULL DEFAULT 'all'
                    CHECK(scope IN ('all','impl','research','grilling')),
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK(status IN ('active','dropped')),
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """))
    session.execute(text("CREATE INDEX IF NOT EXISTS rules_scope_status ON rules (scope, status)"))

    now = utc_now_iso()
    _migrate_room_phases(session, now=now)
    _migrate_decision_topics(session, now=now)
    _migrate_room_notes_to_rules(session, now=now)


def _migrate_to_v4(engine: Engine, session: Session) -> None:
    """Add `folded_phase` to tickets and fog, then fold items closed before the current phase began."""
    for table in ("tickets", "fog_items"):
        if "folded_phase" not in _table_columns(engine, table):
            session.execute(text(f"ALTER TABLE {table} ADD COLUMN folded_phase TEXT"))

    first_phase = session.execute(text("SELECT slug FROM room_phases ORDER BY ord ASC LIMIT 1")).scalar()
    current_start = session.execute(text("SELECT MAX(set_at) FROM phase_history")).scalar()
    if current_start is None:
        return
    # Phase an item was closed in: the last transition at or before its close time (else the first phase).
    phase_at = """COALESCE(
        (SELECT ph.phase FROM phase_history ph WHERE ph.set_at <= {ts} ORDER BY ph.set_at DESC, ph.id DESC LIMIT 1),
        :first_phase)"""
    session.execute(
        text(f"""
            UPDATE tickets SET folded_phase = {phase_at.format(ts="tickets.closed_at")}
            WHERE status = 'closed' AND folded_phase IS NULL
              AND (closed_at IS NULL OR closed_at < :current_start)
            """),
        {"first_phase": first_phase or "earlier", "current_start": current_start},
    )
    session.execute(
        text(f"""
            UPDATE fog_items SET folded_phase = {phase_at.format(ts="fog_items.resolved_at")}
            WHERE status = 'resolved' AND folded_phase IS NULL
              AND (resolved_at IS NULL OR resolved_at < :current_start)
            """),
        {"first_phase": first_phase or "earlier", "current_start": current_start},
    )


def _migrate_room_phases(session: Session, *, now: str) -> None:
    """Normalize existing room & history phase slugs and seed `room_phases`."""
    ordered_slugs: list[str] = []

    room_rows = session.execute(text("SELECT slug, phase FROM room")).mappings().all()
    for row in room_rows:
        norm = normalize_slug(str(row["phase"] or "")) or "explore"
        if norm not in ordered_slugs:
            ordered_slugs.append(norm)
        if row["phase"] != norm:
            session.execute(
                text("UPDATE room SET phase = :phase WHERE slug = :slug"),
                {"phase": norm, "slug": row["slug"]},
            )

    hist_rows = session.execute(text("SELECT id, phase FROM phase_history ORDER BY id ASC")).mappings().all()
    for row in hist_rows:
        norm = normalize_slug(str(row["phase"] or ""))
        if not norm:
            continue
        if norm not in ordered_slugs:
            ordered_slugs.append(norm)
        if row["phase"] != norm:
            session.execute(
                text("UPDATE phase_history SET phase = :phase WHERE id = :id"),
                {"phase": norm, "id": row["id"]},
            )

    existing_count = int(session.execute(text("SELECT COUNT(*) FROM room_phases")).scalar_one())
    next_ord = existing_count
    for slug in ordered_slugs:
        exists = session.execute(
            text("SELECT 1 FROM room_phases WHERE slug = :slug"),
            {"slug": slug},
        ).first()
        if exists is None:
            session.execute(
                text(
                    "INSERT INTO room_phases (slug, ord, description, created_at) "
                    "VALUES (:slug, :ord, '', :created_at)"
                ),
                {"slug": slug, "ord": next_ord, "created_at": now},
            )
            next_ord += 1


def _migrate_decision_topics(session: Session, *, now: str) -> None:
    """Normalize non-empty decision topics in place and seed `decision_topics`."""
    rows = session.execute(text("SELECT id, topic FROM decisions")).mappings().all()
    for row in rows:
        raw_topic = str(row["topic"] or "")
        if not raw_topic.strip():
            if raw_topic != "":
                session.execute(
                    text("UPDATE decisions SET topic = '' WHERE id = :id"),
                    {"id": row["id"]},
                )
            continue
        norm = normalize_slug(raw_topic)
        if not norm:
            session.execute(
                text("UPDATE decisions SET topic = '' WHERE id = :id"),
                {"id": row["id"]},
            )
            continue
        session.execute(
            text(
                "INSERT OR IGNORE INTO decision_topics (slug, description, created_at) "
                "VALUES (:slug, '', :created_at)"
            ),
            {"slug": norm, "created_at": now},
        )
        if raw_topic != norm:
            session.execute(
                text("UPDATE decisions SET topic = :topic WHERE id = :id"),
                {"topic": norm, "id": row["id"]},
            )


def _migrate_room_notes_to_rules(session: Session, *, now: str) -> None:
    """Convert non-empty lines from `room.notes` into active `all` rules (idempotent)."""
    existing_rules = int(session.execute(text("SELECT COUNT(*) FROM rules")).scalar_one())
    if existing_rules > 0:
        return
    room_row = session.execute(text("SELECT notes FROM room LIMIT 1")).mappings().first()
    if room_row is None:
        return
    raw_notes = str(room_row["notes"] or "")
    if not raw_notes.strip():
        return

    for raw_line in raw_notes.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        cleaned = _BULLET_PREFIX_RE.sub("", stripped).strip()
        if not cleaned or cleaned in ("-", "*"):
            continue
        next_num = meta_repository.allocate_next_counter(session, "last_rule_id")
        rule_id = f"R{next_num}"
        session.execute(
            text(
                "INSERT INTO rules (id, text, scope, status, created_at) "
                "VALUES (:id, :text, 'all', 'active', :created_at)"
            ),
            {"id": rule_id, "text": cleaned, "created_at": now},
        )


def _rebuild_tickets_table_if_needed(engine: Engine) -> None:
    """Recreate `tickets` when DDL still has `chart` or lacks `deferred` / `until_*` columns."""
    db_file = engine.url.database
    if not db_file:
        return
    path = Path(db_file)
    probe = sqlite3.connect(path, timeout=5.0)
    try:
        ddl_row = probe.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='tickets'").fetchone()
        if ddl_row is None:
            return
        ddl = str(ddl_row[0])
        needs_rebuild = ("'chart'" in ddl) or ("'deferred'" not in ddl) or ("until_kind" not in ddl)
        if not needs_rebuild:
            return
        existing_cols = {row[1] for row in probe.execute("PRAGMA table_info(tickets)").fetchall()}
    finally:
        probe.close()

    conn = sqlite3.connect(path, timeout=5.0)
    try:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("BEGIN")
        for trig in ("tickets_ai", "tickets_ad", "tickets_au"):
            conn.execute(f"DROP TRIGGER IF EXISTS {trig}")
        conn.execute("CREATE TABLE ticket_edges_backup AS SELECT * FROM ticket_edges")
        conn.execute("DROP TABLE ticket_edges")
        conn.execute("""
            CREATE TABLE tickets_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                public_id TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                ticket_type TEXT NOT NULL CHECK(
                    ticket_type IN ('research','grilling','prototype','impl','task')
                ),
                status TEXT NOT NULL DEFAULT 'open'
                    CHECK(status IN ('open','in_progress','deferred','closed','archived')),
                question TEXT NOT NULL DEFAULT '',
                answer TEXT NOT NULL DEFAULT '',
                assignee TEXT,
                claimed_at TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                closed_at TEXT,
                token_budget_hint INTEGER,
                execution_mode TEXT,
                source_fog_id TEXT,
                until_kind TEXT,
                until_target TEXT,
                deferred_at TEXT
            )
            """)
        exec_expr = (
            "CASE WHEN ticket_type = 'chart' THEN COALESCE(execution_mode, 'afk') ELSE execution_mode END"
            if "execution_mode" in existing_cols
            else "CASE WHEN ticket_type = 'chart' THEN 'afk' ELSE NULL END"
        )
        source_fog_expr = "source_fog_id" if "source_fog_id" in existing_cols else "NULL"
        until_kind_expr = "until_kind" if "until_kind" in existing_cols else "NULL"
        until_target_expr = "until_target" if "until_target" in existing_cols else "NULL"
        deferred_at_expr = "deferred_at" if "deferred_at" in existing_cols else "NULL"
        conn.execute(f"""
            INSERT INTO tickets_new (
                id, public_id, title, ticket_type, status, question, answer,
                assignee, claimed_at, created_at, closed_at, token_budget_hint,
                execution_mode, source_fog_id, until_kind, until_target, deferred_at
            )
            SELECT
                id, public_id, title,
                CASE WHEN ticket_type = 'chart' THEN 'task' ELSE ticket_type END,
                status, question, answer,
                assignee, claimed_at, created_at, closed_at, token_budget_hint,
                {exec_expr},
                {source_fog_expr},
                {until_kind_expr},
                {until_target_expr},
                {deferred_at_expr}
            FROM tickets
            """)
        conn.execute("DROP TABLE tickets")
        conn.execute("ALTER TABLE tickets_new RENAME TO tickets")
        conn.execute("CREATE INDEX IF NOT EXISTS tickets_status ON tickets (status)")
        conn.execute("CREATE INDEX IF NOT EXISTS tickets_type ON tickets (ticket_type)")
        conn.execute("""
            CREATE TABLE ticket_edges (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                from_ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
                to_ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
                edge_type TEXT NOT NULL CHECK(edge_type IN ('blocks','discovered_from')),
                UNIQUE(from_ticket_id, to_ticket_id, edge_type)
            )
            """)
        conn.execute("CREATE INDEX IF NOT EXISTS ticket_edges_from ON ticket_edges (from_ticket_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS ticket_edges_to ON ticket_edges (to_ticket_id)")
        conn.execute("INSERT INTO ticket_edges SELECT * FROM ticket_edges_backup")
        conn.execute("DROP TABLE ticket_edges_backup")
        conn.commit()
        conn.execute("PRAGMA foreign_keys=ON")
    finally:
        conn.close()


def _rebuild_fog_table_if_needed(engine: Engine) -> None:
    """Recreate `fog_items` when DDL lacks `'deferred'` or `until_*` columns."""
    db_file = engine.url.database
    if not db_file:
        return
    path = Path(db_file)
    probe = sqlite3.connect(path, timeout=5.0)
    try:
        ddl_row = probe.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='fog_items'").fetchone()
        if ddl_row is None:
            return
        ddl = str(ddl_row[0])
        needs_rebuild = ("'deferred'" not in ddl) or ("until_kind" not in ddl)
        if not needs_rebuild:
            return
        existing_cols = {row[1] for row in probe.execute("PRAGMA table_info(fog_items)").fetchall()}
    finally:
        probe.close()

    conn = sqlite3.connect(path, timeout=5.0)
    try:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("BEGIN")
        for trig in ("fog_ai", "fog_ad", "fog_au"):
            conn.execute(f"DROP TRIGGER IF EXISTS {trig}")
        conn.execute("CREATE TABLE fog_ticket_links_backup AS SELECT * FROM fog_ticket_links")
        conn.execute("DROP TABLE fog_ticket_links")
        conn.execute("""
            CREATE TABLE fog_items_new (
                id TEXT PRIMARY KEY,
                text TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open'
                    CHECK(status IN ('open','deferred','resolved')),
                resolution_kind TEXT,
                resolution_detail TEXT NOT NULL DEFAULT '',
                resolved_at TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                until_kind TEXT,
                until_target TEXT,
                deferred_at TEXT
            )
            """)
        until_kind_expr = "until_kind" if "until_kind" in existing_cols else "NULL"
        until_target_expr = "until_target" if "until_target" in existing_cols else "NULL"
        deferred_at_expr = "deferred_at" if "deferred_at" in existing_cols else "NULL"
        conn.execute(f"""
            INSERT INTO fog_items_new (
                id, text, status, resolution_kind, resolution_detail,
                resolved_at, created_at, until_kind, until_target, deferred_at
            )
            SELECT
                id, text, status, resolution_kind, resolution_detail,
                resolved_at, created_at,
                {until_kind_expr}, {until_target_expr}, {deferred_at_expr}
            FROM fog_items
            """)
        conn.execute("DROP TABLE fog_items")
        conn.execute("ALTER TABLE fog_items_new RENAME TO fog_items")
        conn.execute("CREATE INDEX IF NOT EXISTS fog_items_status ON fog_items (status)")
        conn.execute("""
            CREATE TABLE fog_ticket_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fog_id TEXT NOT NULL REFERENCES fog_items(id) ON DELETE CASCADE,
                ticket_public_id TEXT NOT NULL
            )
            """)
        conn.execute("CREATE INDEX IF NOT EXISTS fog_ticket_links_fog ON fog_ticket_links (fog_id)")
        conn.execute("INSERT INTO fog_ticket_links SELECT * FROM fog_ticket_links_backup")
        conn.execute("DROP TABLE fog_ticket_links_backup")
        conn.commit()
        conn.execute("PRAGMA foreign_keys=ON")
    finally:
        conn.close()


def _rebuild_links_table_if_needed(engine: Engine) -> None:
    """Recreate `links` when CHECK constraint lacks `'contradicts'`."""
    db_file = engine.url.database
    if not db_file:
        return
    path = Path(db_file)
    probe = sqlite3.connect(path, timeout=5.0)
    try:
        ddl_row = probe.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='links'").fetchone()
        if ddl_row is None or "'contradicts'" in str(ddl_row[0]):
            return
    finally:
        probe.close()

    conn = sqlite3.connect(path, timeout=5.0)
    try:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("BEGIN")
        conn.execute("""
            CREATE TABLE links_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                src_kind TEXT NOT NULL,
                src_id TEXT NOT NULL,
                dst_kind TEXT NOT NULL,
                dst_id TEXT NOT NULL,
                link_type TEXT NOT NULL DEFAULT 'ref'
                    CHECK(link_type IN ('ref','blocks','evidence','supersedes','artifact','contradicts')),
                UNIQUE(src_kind, src_id, dst_kind, dst_id, link_type)
            )
            """)
        conn.execute("""
            INSERT INTO links_new (id, src_kind, src_id, dst_kind, dst_id, link_type)
            SELECT id, src_kind, src_id, dst_kind, dst_id, link_type FROM links
            """)
        conn.execute("DROP TABLE links")
        conn.execute("ALTER TABLE links_new RENAME TO links")
        conn.execute("CREATE INDEX IF NOT EXISTS links_src ON links (src_kind, src_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS links_dst ON links (dst_kind, dst_id)")
        conn.commit()
        conn.execute("PRAGMA foreign_keys=ON")
    finally:
        conn.close()
