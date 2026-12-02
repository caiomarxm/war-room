"""Public cross-module boundary for the fog module."""

from wr.modules.fog.core.fog_service import FogService, fog_service
from wr.modules.fog.core.models import (
    FogCreateResult,
    FogDeferResult,
    FogItem,
    FogListResult,
    FogResolveResult,
    FogStub,
)

__all__ = [
    "FogCreateResult",
    "FogDeferResult",
    "FogItem",
    "FogListResult",
    "FogResolveResult",
    "FogService",
    "FogStub",
    "fog_service",
]
