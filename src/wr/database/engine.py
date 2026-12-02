"""SQLModel engine factory, SQLite WAL/FK/FTS5 DDL setup, and WAL-safe database backup."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from wr.commons.errors import StorageError

SCHEMA_VERSION = 3

_FTS5_AND_TRIGGER_STATEMENTS: tuple[str, ...] = (
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS sections_fts USING fts5(
      doc_id UNINDEXED,
      heading,
      body,
      gist,
      content='sections',
      content_rowid='id',
      tokenize='porter'
    )
    """,
    """
    CREATE TRIGGER IF NOT EXISTS sections_ai AFTER INSERT ON sections BEGIN
      INSERT INTO sections_fts(rowid, doc_id, heading, body, gist)
      VALUES (new.id, new.doc_id, new.heading, new.body, new.gist);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS sections_ad AFTER DELETE ON sections BEGIN
      INSERT INTO sections_fts(sections_fts, rowid, doc_id, heading, body, gist)
      VALUES ('delete', old.id, old.doc_id, old.heading, old.body, old.gist);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS sections_au AFTER UPDATE ON sections BEGIN
      INSERT INTO sections_fts(sections_fts, rowid, doc_id, heading, body, gist)
      VALUES ('delete', old.id, old.doc_id, old.heading, old.body, old.gist);
      INSERT INTO sections_fts(rowid, doc_id, heading, body, gist)
      VALUES (new.id, new.doc_id, new.heading, new.body, new.gist);
    END
    """,
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS decisions_fts USING fts5(
      id UNINDEXED,
      summary,
      detail,
      topic,
      content='decisions',
      content_rowid='rowid',
      tokenize='porter'
    )
    """,
    """
    CREATE TRIGGER IF NOT EXISTS decisions_ai AFTER INSERT ON decisions BEGIN
      INSERT INTO decisions_fts(rowid, id, summary, detail, topic)
      VALUES (new.rowid, new.id, new.summary, new.detail, new.topic);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS decisions_ad AFTER DELETE ON decisions BEGIN
      INSERT INTO decisions_fts(decisions_fts, rowid, id, summary, detail, topic)
      VALUES ('delete', old.rowid, old.id, old.summary, old.detail, old.topic);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS decisions_au AFTER UPDATE ON decisions BEGIN
      INSERT INTO decisions_fts(decisions_fts, rowid, id, summary, detail, topic)
      VALUES ('delete', old.rowid, old.id, old.summary, old.detail, old.topic);
      INSERT INTO decisions_fts(rowid, id, summary, detail, topic)
      VALUES (new.rowid, new.id, new.summary, new.detail, new.topic);
    END
    """,
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS tickets_fts USING fts5(
      public_id UNINDEXED,
      title,
      question,
      answer,
      content='tickets',
      content_rowid='id',
      tokenize='porter'
    )
    """,
    """
    CREATE TRIGGER IF NOT EXISTS tickets_ai AFTER INSERT ON tickets BEGIN
      INSERT INTO tickets_fts(rowid, public_id, title, question, answer)
      VALUES (new.id, new.public_id, new.title, new.question, new.answer);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS tickets_ad AFTER DELETE ON tickets BEGIN
      INSERT INTO tickets_fts(tickets_fts, rowid, public_id, title, question, answer)
      VALUES ('delete', old.id, old.public_id, old.title, old.question, old.answer);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS tickets_au AFTER UPDATE ON tickets BEGIN
      INSERT INTO tickets_fts(tickets_fts, rowid, public_id, title, question, answer)
      VALUES ('delete', old.id, old.public_id, old.title, old.question, old.answer);
      INSERT INTO tickets_fts(rowid, public_id, title, question, answer)
      VALUES (new.id, new.public_id, new.title, new.question, new.answer);
    END
    """,
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS fog_fts USING fts5(
      id UNINDEXED,
      text,
      content='fog_items',
      content_rowid='rowid',
      tokenize='porter'
    )
    """,
    """
    CREATE TRIGGER IF NOT EXISTS fog_ai AFTER INSERT ON fog_items BEGIN
      INSERT INTO fog_fts(rowid, id, text)
      VALUES (new.rowid, new.id, new.text);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS fog_ad AFTER DELETE ON fog_items BEGIN
      INSERT INTO fog_fts(fog_fts, rowid, id, text)
      VALUES ('delete', old.rowid, old.id, old.text);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS fog_au AFTER UPDATE ON fog_items BEGIN
      INSERT INTO fog_fts(fog_fts, rowid, id, text)
      VALUES ('delete', old.rowid, old.id, old.text);
      INSERT INTO fog_fts(rowid, id, text)
      VALUES (new.rowid, new.id, new.text);
    END
    """,
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS out_fts USING fts5(
      id UNINDEXED,
      what,
      why,
      content='out_of_scope',
      content_rowid='rowid',
      tokenize='porter'
    )
    """,
    """
    CREATE TRIGGER IF NOT EXISTS out_ai AFTER INSERT ON out_of_scope BEGIN
      INSERT INTO out_fts(rowid, id, what, why)
      VALUES (new.rowid, new.id, new.what, new.why);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS out_ad AFTER DELETE ON out_of_scope BEGIN
      INSERT INTO out_fts(out_fts, rowid, id, what, why)
      VALUES ('delete', old.rowid, old.id, old.what, old.why);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS out_au AFTER UPDATE ON out_of_scope BEGIN
      INSERT INTO out_fts(out_fts, rowid, id, what, why)
      VALUES ('delete', old.rowid, old.id, old.what, old.why);
      INSERT INTO out_fts(rowid, id, what, why)
      VALUES (new.rowid, new.id, new.what, new.why);
    END
    """,
)

_FTS5_TABLES: tuple[str, ...] = (
    "sections_fts",
    "decisions_fts",
    "tickets_fts",
    "fog_fts",
    "out_fts",
)


def _register_all_tables() -> None:
    """Import all SQLModel table modules so `SQLModel.metadata` knows every table."""
    import wr.database.meta_repository  # noqa: F401
    import wr.modules.artifacts.database.tables  # noqa: F401
    import wr.modules.decisions.database.tables  # noqa: F401
    import wr.modules.docs.database.tables  # noqa: F401
    import wr.modules.fog.database.tables  # noqa: F401
    import wr.modules.out.database.tables  # noqa: F401
    import wr.modules.rooms.database.tables  # noqa: F401
    import wr.modules.rules.database.tables  # noqa: F401
    import wr.modules.tickets.database.tables  # noqa: F401


def create_war_room_engine(db_path: Path | None = None) -> Engine:
    """Create a configured SQLModel engine for either a file path or `:memory:` SQLite."""
    _register_all_tables()
    is_memory = db_path is None
    if is_memory:
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
    else:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False, "timeout": 5.0},
        )

    @event.listens_for(engine, "connect")
    def _configure_sqlite_connection(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
        if not is_memory:
            cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()

    return engine


def ensure_fts5_and_triggers(engine: Engine) -> None:
    """Create all Porter FTS5 virtual tables and sync triggers idempotently."""
    with engine.begin() as connection:
        for statement in _FTS5_AND_TRIGGER_STATEMENTS:
            connection.execute(text(statement))


def rebuild_all_fts5(engine: Engine) -> None:
    """Rebuild all external-content FTS5 virtual tables from their authoritative tables."""
    with engine.begin() as connection:
        for table_name in _FTS5_TABLES:
            connection.execute(text(f"INSERT INTO {table_name}({table_name}) VALUES ('rebuild')"))


def initialize_schema(engine: Engine) -> None:
    """Create all core SQLModel tables, indexes, Porter FTS5 tables, and sync triggers."""
    _register_all_tables()
    SQLModel.metadata.create_all(engine)
    ensure_fts5_and_triggers(engine)


def ensure_database_ready(engine: Engine) -> None:
    """Create schema if needed, apply idempotent migrations, and ensure FTS5 triggers."""
    _register_all_tables()
    SQLModel.metadata.create_all(engine)
    from wr.database.migrations import run_pending_migrations

    run_pending_migrations(engine)
    ensure_fts5_and_triggers(engine)
    with Session(engine) as session:
        from wr.modules.rooms.public import room_service

        if room_service.backfill_destination_history(session):
            session.commit()


def checkpoint_wal_file(db_path: Path) -> None:
    """Flush and truncate WAL state into the primary SQLite database file before directory moves."""
    if not db_path.is_file():
        return
    conn = sqlite3.connect(str(db_path.resolve()), timeout=5.0)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.commit()
    finally:
        conn.close()


def checkpoint_and_copy_database(source_db: Path, destination_db: Path) -> Path:
    """Flush WAL changes into the main database file and write a verified backup copy."""
    if not source_db.is_file():
        raise StorageError(
            f"Database file does not exist: {source_db}",
            hint="Run `wr room init <slug> --destination ...` to create the war room first.",
        )

    resolved_src = source_db.resolve()
    resolved_dst = destination_db.resolve()
    if resolved_src == resolved_dst:
        raise StorageError(
            "Backup destination cannot overwrite the active warroom.db file.",
            hint="Pass `--out <other-path>` or omit `--out` to write `warroom.db.bak`.",
        )

    resolved_dst.parent.mkdir(parents=True, exist_ok=True)
    if resolved_dst.exists():
        resolved_dst.unlink()

    src_conn = sqlite3.connect(str(resolved_src), timeout=5.0)
    try:
        src_conn.execute("PRAGMA foreign_keys=ON")
        src_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        dst_conn = sqlite3.connect(str(resolved_dst), timeout=5.0)
        try:
            src_conn.backup(dst_conn)
            dst_conn.commit()
        finally:
            dst_conn.close()
    finally:
        src_conn.close()

    return resolved_dst
