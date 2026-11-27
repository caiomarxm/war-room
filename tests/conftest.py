"""Shared pytest fixtures: real `:memory:` SQLModel sessions and real temp `WR_HOME` CLI runners."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy.engine import Engine
from sqlmodel import Session

from wr.database.engine import create_war_room_engine, ensure_database_ready
from wr.modules.rooms.public import room_service
from wr.settings import WarRoomSettings


@pytest.fixture
def memory_engine() -> Iterator[Engine]:
    """Create a fresh in-memory SQLite SQLModel engine with full schema and FTS5 triggers."""
    engine = create_war_room_engine(None)
    ensure_database_ready(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def db_session(memory_engine: Engine) -> Iterator[Session]:
    """Yield a real SQLModel `Session` pre-seeded with a primary `test-room` row via public API."""
    with Session(memory_engine) as session:
        room_service.ensure_room_in_session(
            session,
            slug="test-room",
            destination="Unit test room",
            goal="Validate services",
        )
        session.commit()
        yield session


@pytest.fixture
def wr_home(tmp_path: Path) -> Path:
    """Return an isolated temporary `WR_HOME` directory for end-to-end tests."""
    home = tmp_path / "home-repo"
    home.mkdir(parents=True, exist_ok=True)
    return home


@pytest.fixture
def wr_settings(wr_home: Path) -> WarRoomSettings:
    """Return `WarRoomSettings` pointing at the temporary `wr_home`."""
    return WarRoomSettings(wr_home=wr_home, default_room=None, default_assignee="tester")


def run_wr(
    args: list[str],
    *,
    wr_home: Path,
    cwd: Path | None = None,
    stdin_text: str | None = None,
    extra_env: dict[str, str] | None = None,
    unset_wr_room: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Execute the real `wr` CLI via `python -m wr.cli.app` in an isolated environment."""
    env = dict(os.environ)
    env["WR_HOME"] = str(wr_home)
    if unset_wr_room:
        env.pop("WR_ROOM", None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-m", "wr.cli.app", *args],
        cwd=str(cwd or wr_home),
        env=env,
        input=stdin_text,
        text=True,
        capture_output=True,
        check=False,
    )
