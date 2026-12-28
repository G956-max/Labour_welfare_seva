"""Core SQLAlchemy 2.0 ORM models compatible with PostgreSQL and SQLite tests."""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class User(Base):
    """Staff account (Admin, Manager, or Employee)."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('admin', 'manager', 'employee')", name="ck_users_role"),
        Index("users_username_lower", func.lower("username"), unique=True),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    pass_hash: Mapped[str] = mapped_column(Text, nullable=False)
    aadhaar: Mapped[str | None] = mapped_column(String(16), nullable=True)
    mobile: Mapped[str | None] = mapped_column(String(20), nullable=True)
    dob: Mapped[str | None] = mapped_column(String(16), nullable=True)
    gender: Mapped[str | None] = mapped_column(String(4), nullable=True)
    address: Mapped[str | None] = mapped_column(Text, nullable=True)
    photo: Mapped[str | None] = mapped_column(Text, nullable=True)
    signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    details: Mapped[str | None] = mapped_column(Text, nullable=True)
    active: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)
    last_login: Mapped[str | None] = mapped_column(String(64), nullable=True)


class UserSession(Base):
    """Opaque DB-backed session token (stored as SHA-256 hex digest)."""

    __tablename__ = "sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), nullable=False)
    expires_at: Mapped[int] = mapped_column(BigInteger, nullable=False)


class SyncRecord(Base):
    """Versioned collection record store supporting optimistic delta polling."""

    __tablename__ = "records"
    __table_args__ = (Index("records_version", "version"),)

    coll: Mapped[str] = mapped_column(String(32), primary_key=True)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    data: Mapped[str | None] = mapped_column(Text, nullable=True)
    version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    deleted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    updated_at: Mapped[str | None] = mapped_column(String(64), nullable=True)


class MetaEntry(Base):
    """Key-value counters and metadata (e.g., sync version, receipt counter)."""

    __tablename__ = "meta"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)


class LoginFail(Base):
    """DB-backed login failure throttling window."""

    __tablename__ = "fails"

    key: Mapped[str] = mapped_column(String(256), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False)
    first_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
