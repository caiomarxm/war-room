"""Migration tests using real SQLite files (zero mocks)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from sqlmodel import Session, select

from wr.database.engine import create_war_room_engine, ensure_database_ready
from wr.database.meta_repository import meta_repository
from wr.modules.tickets.database.tables import TicketRow


def _create_v1_chart_db(db_path: Path, *, public_id: str = "chart-01") -> None:
    """Build a minimal schema v1 database with a `chart` ticket row."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO meta (key, value) VALUES ('schema_version', '1');

            CREATE TABLE room (
                slug TEXT PRIMARY KEY,
                destination TEXT NOT NULL DEFAULT '',
                frontier TEXT NOT NULL DEFAULT '',
                phase TEXT NOT NULL DEFAULT 'explore',
                goal TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            INSERT INTO room (slug, destination, phase, goal)
            VALUES ('migrate-room', 'Old destination', 'explore', 'Test');

            CREATE TABLE tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                public_id TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                ticket_type TEXT NOT NULL CHECK(
                    ticket_type IN ('research','grilling','prototype','impl','chart')
                ),
                status TEXT NOT NULL DEFAULT 'open'
                    CHECK(status IN ('open','in_progress','closed','archived')),
                question TEXT NOT NULL DEFAULT '',
                answer TEXT NOT NULL DEFAULT '',
                assignee TEXT,
                claimed_at TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                closed_at TEXT,
                token_budget_hint INTEGER
            );
            INSERT INTO tickets (public_id, title, ticket_type, status)
            VALUES ('01', 'Chart ticket', 'chart', 'open');

            CREATE TABLE ticket_edges (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                from_ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
                to_ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
                edge_type TEXT NOT NULL CHECK(edge_type IN ('blocks','discovered_from')),
                UNIQUE(from_ticket_id, to_ticket_id, edge_type)
            );
            """)
        if public_id != "01":
            conn.execute("UPDATE tickets SET public_id = ? WHERE id = 1", (public_id,))
        conn.commit()
    finally:
        conn.close()


def test_v1_chart_ticket_migrates_to_task_afk(tmp_path: Path) -> None:
    """Opening a v1 DB with a chart row upgrades schema and maps chart→task/afk."""
    db_path = tmp_path / "warroom.db"
    _create_v1_chart_db(db_path, public_id="01")

    engine = create_war_room_engine(db_path)
    try:
        ensure_database_ready(engine)
        with Session(engine) as session:
            assert meta_repository.get_value(session, "schema_version") == "4"
            row = session.exec(select(TicketRow).where(TicketRow.public_id == "01")).one()
            assert row.ticket_type == "task"
            assert row.execution_mode == "afk"
    finally:
        engine.dispose()

    conn = sqlite3.connect(db_path)
    try:
        ddl = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='tickets'").fetchone()[0]
    finally:
        conn.close()
    assert "'task'" in ddl
    assert "'deferred'" in ddl
    assert "'chart'" not in ddl


def test_v1_migration_is_idempotent(tmp_path: Path) -> None:
    """Second `ensure_database_ready` is a no-op after v1→v3."""
    db_path = tmp_path / "warroom.db"
    _create_v1_chart_db(db_path)
    engine = create_war_room_engine(db_path)
    try:
        ensure_database_ready(engine)
        ensure_database_ready(engine)
        with Session(engine) as session:
            assert meta_repository.get_value(session, "schema_version") == "4"
    finally:
        engine.dispose()
