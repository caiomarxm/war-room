"""Repository for fog items and fog-to-ticket resolution links."""

from __future__ import annotations

from sqlalchemy import Integer, cast, func
from sqlmodel import Session, select

from wr.commons.types import FogStatus
from wr.database.repository import BaseRepository
from wr.modules.fog.database.tables import FogItemRow, FogTicketLinkRow


class FogRepository(BaseRepository[FogItemRow]):
    """Stateless repository for fog item CRUD and listing."""

    model_class = FogItemRow

    def list_open(self: FogRepository, session: Session) -> list[FogItemRow]:
        """Return open fog items ordered by F# numeric suffix."""
        numeric_id = cast(func.substr(FogItemRow.id, 2), Integer)
        statement = (
            select(FogItemRow).where(FogItemRow.status == FogStatus.OPEN.value).order_by(numeric_id, FogItemRow.id)
        )
        return list(session.exec(statement).all())

    def list_all(self: FogRepository, session: Session) -> list[FogItemRow]:
        """Return every fog item ordered by id."""
        numeric_id = cast(func.substr(FogItemRow.id, 2), Integer)
        statement = select(FogItemRow).order_by(numeric_id, FogItemRow.id)
        return list(session.exec(statement).all())

    def add_ticket_link(
        self: FogRepository,
        session: Session,
        *,
        fog_id: str,
        ticket_public_id: str,
    ) -> FogTicketLinkRow:
        """Insert a fog→ticket resolution link row."""
        row = FogTicketLinkRow(fog_id=fog_id, ticket_public_id=ticket_public_id)
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

    def list_ticket_links(self: FogRepository, session: Session, fog_id: str) -> list[FogTicketLinkRow]:
        """Return ticket links recorded for a fog item."""
        statement = select(FogTicketLinkRow).where(FogTicketLinkRow.fog_id == fog_id)
        return list(session.exec(statement).all())


fog_repository = FogRepository()
