"""Session context manager factory for CLI commands and service orchestration."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy.engine import Engine
from sqlmodel import Session


@contextmanager
def open_session(engine: Engine) -> Iterator[Session]:
    """Yield a SQLModel `Session`, committing on success and rolling back on exception."""
    with Session(engine) as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
