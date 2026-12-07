"""Application settings and path resolution for the war-room CLI."""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class WarRoomSettings(BaseSettings):
    """Runtime settings controlling where war-room data is stored and resolved."""

    model_config = SettingsConfigDict(extra="ignore", populate_by_name=True)

    wr_home: Path = Field(
        default_factory=lambda: _discover_default_home(Path.cwd().resolve()),
        validation_alias=AliasChoices("wr_home", "WR_HOME"),
        description="Root directory containing the .war-rooms folder.",
    )
    default_assignee: str = Field(
        default="agent",
        validation_alias=AliasChoices("default_assignee", "USER"),
        description="Fallback assignee name when claiming tickets without `--assignee`.",
    )

    default_rules_file: Path | None = Field(
        default=None,
        validation_alias=AliasChoices("default_rules_file", "WR_DEFAULT_RULES"),
        description="Markdown file of rules seeded into new rooms; defaults to `.war-rooms/default-rules.md`.",
    )

    @field_validator("default_rules_file", mode="before")
    @classmethod
    def _normalize_default_rules_file(cls: type[WarRoomSettings], value: object) -> object:
        """Expand `WR_DEFAULT_RULES`; a blank value means "use the default path"."""
        if isinstance(value, str):
            stripped = value.strip()
            return Path(stripped).expanduser().resolve() if stripped else None
        if isinstance(value, Path):
            return value.expanduser().resolve()
        return value

    @field_validator("wr_home", mode="before")
    @classmethod
    def _normalize_wr_home(cls: type[WarRoomSettings], value: object) -> object:
        """Resolve `WR_HOME` paths and fall back to discovered Home Repo root when blank."""
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return _discover_default_home(Path.cwd().resolve())
            return Path(stripped).expanduser().resolve()
        if isinstance(value, Path):
            return value.expanduser().resolve()
        return value

    @field_validator("default_assignee", mode="before")
    @classmethod
    def _normalize_default_assignee(cls: type[WarRoomSettings], value: object) -> str:
        """Ensure fallback assignee is always a non-empty identifier."""
        if value is None:
            return "agent"
        cleaned = str(value).strip()
        return cleaned or "agent"

    @property
    def war_rooms_dir(self: WarRoomSettings) -> Path:
        """Return the `.war-rooms` root directory inside `wr_home`."""
        return self.wr_home / ".war-rooms"

    @property
    def default_rules_path(self: WarRoomSettings) -> Path:
        """Return the default rules file: `WR_DEFAULT_RULES`, else `<wr_home>/.war-rooms/default-rules.md`."""
        return self.default_rules_file or self.war_rooms_dir / "default-rules.md"

    def room_dir(self: WarRoomSettings, slug: str) -> Path:
        """Return the directory path for a specific war room slug."""
        return self.war_rooms_dir / slug

    def room_db_path(self: WarRoomSettings, slug: str) -> Path:
        """Return the database file path for a specific war room slug."""
        return self.room_dir(slug) / "warroom.db"

    @classmethod
    def from_env(cls: type[WarRoomSettings], cwd: Path | None = None) -> WarRoomSettings:
        """Build settings from environment variables and an optional working directory."""
        if cwd is not None and not os.environ.get("WR_HOME", "").strip():
            return cls(wr_home=_discover_default_home(cwd.resolve()))
        return cls()


def _discover_default_home(start_dir: Path) -> Path:
    """Walk upward from `start_dir` for `.war-rooms/`, falling back to DESIGN.md Home Repo root."""
    for candidate in (start_dir, *start_dir.parents):
        if (candidate / ".war-rooms").is_dir():
            return candidate
    # DESIGN.md §Packaging specifies `$HOME/checkr/projects` as the default Home Repo root.
    home_repo = Path.home() / "checkr" / "projects"
    if home_repo.is_dir():
        return home_repo
    return start_dir
