"""Drop redundant duplicate unique index ix_auth_users_phone on auth_users.

Revision ID: 0012_drop_dup_phone_index
Revises: 0011_saas_billing
Create Date: 2026-12-29 13:38:00+00:00

Column `auth_users.phone` already carries a UNIQUE constraint (`auth_users_phone_key`
on PostgreSQL / unique constraint index on SQLite). Removing `ix_auth_users_phone`
resolves the Supabase Performance Advisor `duplicate_index` warning without altering
any uniqueness guarantee or table data.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0012_drop_dup_phone_index"
down_revision: str | Sequence[str] | None = "0011_saas_billing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_index("ix_auth_users_phone", table_name="auth_users")


def downgrade() -> None:
    op.create_index("ix_auth_users_phone", "auth_users", ["phone"], unique=True)
