"""Data-access repository layer (domain repositories will be added in Phase 2+)."""

from __future__ import annotations

from sqlalchemy.orm import Session


class BaseRepository:
    """Base repository encapsulating a scoped SQLAlchemy 2.0 session."""

    def __init__(self, session: Session) -> None:
        self._session = session
