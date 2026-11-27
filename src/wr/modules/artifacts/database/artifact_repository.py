"""Repository encapsulating all SQLModel queries for artifacts and prototypes."""

from __future__ import annotations

from sqlmodel import Session, asc, select

from wr.database.repository import BaseRepository
from wr.modules.artifacts.database.tables import ArtifactRow


class ArtifactRepository(BaseRepository[ArtifactRow]):
    """Stateless repository for creating, updating, and querying artifact rows."""

    model_class = ArtifactRow

    def get_by_artifact_id(self: ArtifactRepository, session: Session, artifact_id: str) -> ArtifactRow | None:
        """Fetch an artifact row by its `artifact_id` primary key."""
        return self.get_by_pk(session, artifact_id)

    def get_by_id_or_path(self: ArtifactRepository, session: Session, identifier: str) -> ArtifactRow | None:
        """Fetch an artifact row matching either `artifact_id` or `rel_path`."""
        by_id = self.get_by_artifact_id(session, identifier)
        if by_id is not None:
            return by_id
        statement = select(ArtifactRow).where(ArtifactRow.rel_path == identifier)
        return session.exec(statement).first()

    def list_all(self: ArtifactRepository, session: Session) -> list[ArtifactRow]:
        """Return all artifact and prototype rows ordered by `artifact_id`."""
        statement = select(ArtifactRow).order_by(asc(ArtifactRow.artifact_id))
        return list(session.exec(statement).all())


artifact_repository = ArtifactRepository()
