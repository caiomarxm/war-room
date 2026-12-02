"""Explicit domain error hierarchy for the war-room CLI."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ErrorPayload(BaseModel):
    """Structured error payload emitted when the CLI runs with `--json`."""

    error: str = Field(description="Human-readable description of what failed.")
    code: str = Field(description="Stable machine-readable error code.")
    hint: str | None = Field(default=None, description="Actionable suggestion for how to fix the error.")


class WarRoomError(Exception):
    """Base application error carrying a stable code, exit status, and actionable hint."""

    code: str = "war_room_error"
    exit_code: int = 1

    def __init__(self: WarRoomError, message: str, *, hint: str | None = None) -> None:
        """Initialize the error with a clear message and optional actionable hint."""
        super().__init__(message)
        self.message = message
        self.hint = hint

    def to_payload(self: WarRoomError) -> ErrorPayload:
        """Convert this exception into a serializable Pydantic error payload."""
        return ErrorPayload(error=self.message, code=self.code, hint=self.hint)


WrError = WarRoomError


class ValidationError(WarRoomError):
    """Raised when caller input violates domain or argument constraints."""

    code = "validation_error"
    exit_code = 2


class NotFoundError(WarRoomError):
    """Raised when a requested room, ticket, decision, doc, section, or artifact does not exist."""

    code = "not_found"
    exit_code = 1


class ConflictError(WarRoomError):
    """Raised when an operation conflicts with current entity state (e.g. double claim)."""

    code = "conflict"
    exit_code = 1


class AmbiguousRoomError(WarRoomError):
    """Raised when multiple war rooms exist and no explicit room target was provided."""

    code = "ambiguous_room"
    exit_code = 2


class ProtectedEntityError(WarRoomError):
    """Raised when an operation tries to archive or remove a protected entity."""

    code = "protected_entity"
    exit_code = 1


class StorageError(WarRoomError):
    """Raised when reading or writing local war-room storage fails."""

    code = "storage_error"
    exit_code = 1
