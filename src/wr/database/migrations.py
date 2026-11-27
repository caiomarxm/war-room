"""Idempotent SQLite schema migrations keyed by `meta.schema_version`."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from sqlmodel import Session

from wr.database.meta_repository import MetaRow, meta_repository

_SCHEMA_VERSION_KEY = "schema_version"
_TARGET_SCHEMA_VERSION = "2"


def _table_columns(engine: Engine, table_name: str) -> set[str]:
    """Return column names present on `table_name` in the live database."""
    inspector = inspect(engine)
    if table_name not in inspector.get_table_names():
        return set()
    return {col["name"] for col in inspector.get_columns(table_name)}


def run_pending_migrations(engine: Engine) -> None:
    """Apply pending migrations until `meta.schema_version` reaches the target."""
    current = "0"
    with Session(engine) as session:
        raw = meta_repository.get_value(session, _SCHEMA_VERSION_KEY)
        if raw:
            current = raw
        if int(current) >= int(_TARGET_SCHEMA_VERSION):
            return
        _migrate_to_v2(engine, session)
        session.commit()
    _rebuild_tickets_table_if_needed(engine)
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
    """Upgrade legacy databases: room notes, fog/out tables, ticket task mode, chart→task."""
    room_cols = _table_columns(engine, "room")
    if "notes" not in room_cols and "room" in inspect(engine).get_table_names():
        session.execute(text("ALTER TABLE room ADD COLUMN notes TEXT NOT NULL DEFAULT ''"))

    ticket_cols = _table_columns(engine, "tickets")
    if "execution_mode" not in ticket_cols and "tickets" in inspect(engine).get_table_names():
        session.execute(text("ALTER TABLE tickets ADD COLUMN execution_mode TEXT"))
    if "source_fog_id" not in ticket_cols and "tickets" in inspect(engine).get_table_names():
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
                status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','resolved')),
                resolution_kind TEXT,
                resolution_detail TEXT NOT NULL DEFAULT '',
                resolved_at TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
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


def _rebuild_tickets_table_if_needed(engine: Engine) -> None:
    """Recreate `tickets` when the legacy CHECK still allows `chart`."""
    db_file = engine.url.database
    if not db_file:
        return
    path = Path(db_file)
    probe = sqlite3.connect(path, timeout=5.0)
    try:
        ddl = probe.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='tickets'").fetchone()
        if ddl is None or "'chart'" not in str(ddl[0]):
            return
    finally:
        probe.close()

    conn = sqlite3.connect(path, timeout=5.0)
    try:
        conn.execute("BEGIN")
        conn.execute("PRAGMA foreign_keys=OFF")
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
                    CHECK(status IN ('open','in_progress','closed','archived')),
                question TEXT NOT NULL DEFAULT '',
                answer TEXT NOT NULL DEFAULT '',
                assignee TEXT,
                claimed_at TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                closed_at TEXT,
                token_budget_hint INTEGER,
                execution_mode TEXT,
                source_fog_id TEXT
            )
            """)
        conn.execute("""
            INSERT INTO tickets_new (
                id, public_id, title, ticket_type, status, question, answer,
                assignee, claimed_at, created_at, closed_at, token_budget_hint,
                execution_mode, source_fog_id
            )
            SELECT
                id, public_id, title,
                CASE WHEN ticket_type = 'chart' THEN 'task' ELSE ticket_type END,
                status, question, answer,
                assignee, claimed_at, created_at, closed_at, token_budget_hint,
                CASE
                    WHEN ticket_type = 'chart' THEN COALESCE(execution_mode, 'afk')
                    ELSE execution_mode
                END,
                source_fog_id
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
        conn.execute("PRAGMA foreign_keys=ON")
        conn.commit()
    finally:
        conn.close()
