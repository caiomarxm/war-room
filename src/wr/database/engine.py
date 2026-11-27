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


def initialize_schema(engine: Engine) -> None:
    """Create all core SQLModel tables, indexes, Porter FTS5 tables, and sync triggers."""
    _register_all_tables()
    SQLModel.metadata.create_all(engine)
    with engine.begin() as connection:
        for statement in _FTS5_AND_TRIGGER_STATEMENTS:
            connection.execute(text(statement))


def ensure_database_ready(engine: Engine) -> None:
    """Create schema if needed and apply idempotent migrations."""
    initialize_schema(engine)
    from wr.database.migrations import run_pending_migrations

    run_pending_migrations(engine)
    with Session(engine) as session:
        from wr.modules.rooms.public import room_service

        if room_service.backfill_destination_history(session):
            session.commit()


def checkpoint_and_copy_database(source_db: Path, destination_db: Path) -> Path:
    """Flush WAL changes into the main database file and write a verified backup copy."""
    if not source_db.is_file():
        raise StorageError(
            f"Database file does not exist: {source_db}",
            hint="Run `wr init <slug>` to create the war room first.",
        )

    resolved_src = source_db.resolve()
    resolved_dst = destination_db.resolve()
    if resolved_src == resolved_dst:
        raise StorageError(
            "Backup destination cannot overwrite the active warroom.db file.",
            hint="Pass `--to <other-path>` or omit `--to` to write `warroom.db.bak`.",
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
