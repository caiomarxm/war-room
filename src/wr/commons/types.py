"""Shared domain enums used when parsing notes and links."""

from __future__ import annotations

from enum import StrEnum


class EntityKind(StrEnum):
    """Node categories participating in the cross-entity links graph."""

    DOC = "doc"
    TICKET = "ticket"
    DECISION = "decision"
    ARTIFACT = "artifact"
    SECTION = "section"


class LinkType(StrEnum):
    """Edge labels stored in the cross-entity links table."""

    REF = "ref"
    BLOCKS = "blocks"
    EVIDENCE = "evidence"
    SUPERSEDES = "supersedes"
    ARTIFACT = "artifact"
