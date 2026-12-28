"""Initial Phase 1 baseline migration.

Revision ID: 0001_initial_foundation
Revises:
Create Date: 2026-12-28 00:00:00+00:00

Notes:
- Establishes the Alembic version history baseline without creating dummy business tables.
- Domain tables (tenants, users, roles, customers, applications, payments, documents)
  will be added via dedicated migrations starting in Phase 2.
"""

from __future__ import annotations

from collections.abc import Sequence

revision: str = "0001_initial_foundation"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Apply Phase 1 baseline schema revision."""


def downgrade() -> None:
    """Revert Phase 1 baseline schema revision."""
