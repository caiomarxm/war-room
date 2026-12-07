"""Shared pytest fixtures: real `:memory:` SQLModel sessions and real temp `WR_HOME` CLI runners."""

from __future__ import annotations

import contextlib
import dataclasses
import io
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy.engine import Engine
from sqlmodel import Session

from wr.cli.app import main as wr_cli_main
from wr.database.engine import create_war_room_engine, ensure_database_ready
from wr.modules.rooms.public import room_service
from wr.settings import WarRoomSettings


@dataclasses.dataclass(slots=True)
class CliResult:
    """In-process CLI invocation result."""

    exit_code: int
    stdout: str
    stderr: str


def invoke_wr(
    args: list[str],
    *,
    wr_home: Path,
    input_text: str | None = None,
    extra_env: dict[str, str] | None = None,
    unset_wr_room: bool = True,
) -> CliResult:
    """Execute `wr.cli.app.main` in-process with isolated `WR_HOME` and captured stdio."""
    saved_env = dict(os.environ)
    saved_stdin = sys.stdin
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    try:
        os.environ["WR_HOME"] = str(wr_home)
        os.environ.pop("WR_DEFAULT_RULES", None)
        if unset_wr_room:
            os.environ.pop("WR_ROOM", None)
        if extra_env:
            os.environ.update(extra_env)
        if input_text is not None:
            sys.stdin = io.StringIO(input_text)
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            try:
                exit_code = int(wr_cli_main(args))
            except SystemExit as exc:
                exit_code = int(exc.code) if isinstance(exc.code, int) else (1 if exc.code else 0)
        return CliResult(exit_code=exit_code, stdout=stdout_buf.getvalue(), stderr=stderr_buf.getvalue())
    finally:
        sys.stdin = saved_stdin
        os.environ.clear()
        os.environ.update(saved_env)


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
    env.pop("WR_DEFAULT_RULES", None)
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
