"""PostgreSQL transaction-local tenant context helpers and background-job tenant runner."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TypeVar

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.database import DatabaseManager

T = TypeVar("T")

_TENANT_ID_RE = re.compile(r"^[0-9a-fA-F-]{36}$")


def validate_tenant_id(tenant_id: str) -> str:
    """Validate canonical UUID tenant identifier before touching SQL or storage keys."""
    clean = (tenant_id or "").strip()
    if not _TENANT_ID_RE.fullmatch(clean):
        raise ValueError("Invalid tenant identifier format.")
    return clean


def apply_pg_tenant_context(
    db: Session,
    *,
    tenant_id: str | None = None,
    user_id: str | None = None,
    is_platform_admin: bool = False,
) -> None:
    """Set transaction-local PostgreSQL RLS GUCs (no-op on SQLite test dialect).

    Uses `set_config(..., is_local => true)` so settings automatically revert at
    COMMIT/ROLLBACK and cannot leak across pooled connections.
    """
    bind = db.get_bind()
    if bind.dialect.name != "postgresql":
        return

    safe_tid = validate_tenant_id(tenant_id) if tenant_id else ""
    safe_uid = validate_tenant_id(user_id) if user_id else ""
    admin_flag = "true" if is_platform_admin else "false"
    db.execute(
        text(
            "SELECT "
            "set_config('app.current_tenant_id', :tid, true), "
            "set_config('app.current_user_id', :uid, true), "
            "set_config('app.is_platform_admin', :adm, true)"
        ),
        {"tid": safe_tid, "uid": safe_uid, "adm": admin_flag},
    )


def clear_pg_tenant_context(db: Session) -> None:
    """Explicitly clear tenant context GUCs before returning a connection to the pool."""
    bind = db.get_bind()
    if bind.dialect.name != "postgresql":
        return
    try:
        db.execute(
            text(
                "SELECT "
                "set_config('app.current_tenant_id', '', true), "
                "set_config('app.current_user_id', '', true), "
                "set_config('app.is_platform_admin', 'false', true)"
            )
        )
    except Exception:
        # Transaction may already be aborted/rolled back; pool reset clears session state.
        return


@contextmanager
def tenant_transaction_scope(
    db: Session,
    *,
    tenant_id: str | None = None,
    user_id: str | None = None,
    is_platform_admin: bool = False,
) -> Iterator[Session]:
    """Bind trusted tenant context for the current transaction and clear it on exit."""
    apply_pg_tenant_context(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        is_platform_admin=is_platform_admin,
    )
    try:
        yield db
    finally:
        clear_pg_tenant_context(db)


def run_in_tenant_context(
    db_manager: DatabaseManager,
    *,
    tenant_id: str,
    job: Callable[[Session, str], T],
    user_id: str | None = None,
) -> T:
    """Execute a background job strictly scoped to a single active centre tenant."""
    safe_tid = validate_tenant_id(tenant_id)
    with (
        db_manager.transaction() as db,
        tenant_transaction_scope(db, tenant_id=safe_tid, user_id=user_id),
    ):
        row = db.execute(
            text("SELECT status FROM centres WHERE id = :tid"),
            {"tid": safe_tid},
        ).scalar_one_or_none()
        if row != "active":
            raise PermissionError("Background job refused: centre is missing or not active.")
        return job(db, safe_tid)
