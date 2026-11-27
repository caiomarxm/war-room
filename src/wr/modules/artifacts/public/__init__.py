"""Public cross-module boundary for the artifacts module."""

from wr.modules.artifacts.core.artifact_service import ArtifactService, artifact_service
from wr.modules.artifacts.core.models import Artifact, ArtifactCreateInput

__all__ = [
    "Artifact",
    "ArtifactCreateInput",
    "ArtifactService",
    "artifact_service",
]
