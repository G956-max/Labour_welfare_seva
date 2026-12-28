"""Real PostgreSQL Row-Level Security (RLS) verification tests.

Runs ONLY when BOTH environment variables are set:
- TEST_POSTGRES_ADMIN_URL: migration/admin URL used solely to run Alembic upgrade & seed fixtures.
- TEST_POSTGRES_APP_URL: restricted runtime role URL (NOSUPERUSER, NOBYPASSRLS).

This test suite is explicitly skipped when PostgreSQL is unavailable so we NEVER
claim RLS passed on SQLite.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

ADMIN_URL = os.getenv("TEST_POSTGRES_ADMIN_URL", "").strip()
APP_URL = os.getenv("TEST_POSTGRES_APP_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not (ADMIN_URL and APP_URL),
    reason=(
        "PostgreSQL RLS verification requires TEST_POSTGRES_ADMIN_URL and "
        "TEST_POSTGRES_APP_URL (restricted NOSUPERUSER/NOBYPASSRLS role)."
    ),
)


def test_postgres_rls_strict_isolation_and_pool_safety() -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "migrations"))
    cfg.attributes["database_url"] = ADMIN_URL
    command.upgrade(cfg, "head")

    admin_engine = create_engine(ADMIN_URL, future=True)
    app_engine = create_engine(APP_URL, pool_size=1, max_overflow=0, future=True)

    owner_a = str(uuid.uuid4())
    owner_b = str(uuid.uuid4())
    centre_a = str(uuid.uuid4())
    centre_b = str(uuid.uuid4())
    applicant_a = str(uuid.uuid4())
    applicant_b = str(uuid.uuid4())

    try:
        # 1. Verify runtime role is strictly non-superuser and NOBYPASSRLS.
        with app_engine.connect() as conn:
            rolsuper, rolbypass = conn.execute(
                text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
            ).one()
            assert rolsuper is False
            assert rolbypass is False

        # 2. Seed two users & centres via admin connection.
        with admin_engine.begin() as conn:
            for uid, email, phone in (
                (owner_a, f"{owner_a}@rls.test", f"+9191{uuid.uuid4().int % 10**8:08d}"),
                (owner_b, f"{owner_b}@rls.test", f"+9192{uuid.uuid4().int % 10**8:08d}"),
            ):
                conn.execute(
                    text(
                        "INSERT INTO auth_users (id, full_name, email, phone, status) "
                        "VALUES (:id, 'RLS User', :email, :phone, 'active')"
                    ),
                    {"id": uid, "email": email, "phone": phone},
                )
            for cid, code, owner in (
                (centre_a, f"RLS-A-{centre_a[:6]}", owner_a),
                (centre_b, f"RLS-B-{centre_b[:6]}", owner_b),
            ):
                conn.execute(
                    text(
                        "INSERT INTO centres (id, centre_code, centre_name, owner_user_id, "
                        "business_email, business_phone, status, verification_status) "
                        "VALUES (:id, :code, 'RLS Centre', :owner, 'c@rls.test', '+919876543210', "
                        "'active', 'verified')"
                    ),
                    {"id": cid, "code": code, "owner": owner},
                )
            conn.execute(
                text(
                    "INSERT INTO applicants (id, tenant_id, reference_code, full_name) "
                    "VALUES (:id, :tid, 'A1', 'Person A')"
                ),
                {"id": applicant_a, "tid": centre_a},
            )
            conn.execute(
                text(
                    "INSERT INTO applicants (id, tenant_id, reference_code, full_name) "
                    "VALUES (:id, :tid, 'B1', 'Person B')"
                ),
                {"id": applicant_b, "tid": centre_b},
            )

        # 3. SELECT isolation: Centre A sees only Centre A; unset context sees ZERO rows.
        with app_engine.begin() as conn:
            assert conn.execute(text("SELECT count(*) FROM applicants")).scalar_one() == 0
            conn.execute(
                text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": centre_a}
            )
            rows = conn.execute(text("SELECT id FROM applicants")).scalars().all()
            assert rows == [applicant_a]

        # 4. Connection pool leak protection: next checkout on pool_size=1 sees ZERO rows!
        with app_engine.begin() as conn:
            assert conn.execute(text("SELECT count(*) FROM applicants")).scalar_one() == 0

        # 5. INSERT isolation: Centre A CANNOT insert a row owned by Centre B.
        with app_engine.begin() as conn:
            conn.execute(
                text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": centre_a}
            )
            with pytest.raises(ProgrammingError):
                conn.execute(
                    text(
                        "INSERT INTO applicants (id, tenant_id, reference_code, full_name) "
                        "VALUES (:id, :tid, 'EVIL', 'Spoofed')"
                    ),
                    {"id": str(uuid.uuid4()), "tid": centre_b},
                )

        # 6. UPDATE & DELETE isolation: Centre A cannot affect Centre B rows.
        with app_engine.begin() as conn:
            conn.execute(
                text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": centre_a}
            )
            upd = conn.execute(
                text("UPDATE applicants SET full_name = 'Tampered' WHERE id = :id"),
                {"id": applicant_b},
            )
            assert upd.rowcount == 0
            dele = conn.execute(
                text("DELETE FROM applicants WHERE id = :id"),
                {"id": applicant_b},
            )
            assert dele.rowcount == 0
    finally:
        with admin_engine.begin() as conn:
            conn.execute(
                text("DELETE FROM applicants WHERE id IN (:a, :b)"),
                {"a": applicant_a, "b": applicant_b},
            )
            conn.execute(
                text("DELETE FROM centres WHERE id IN (:a, :b)"), {"a": centre_a, "b": centre_b}
            )
            conn.execute(
                text("DELETE FROM auth_users WHERE id IN (:a, :b)"), {"a": owner_a, "b": owner_b}
            )
        admin_engine.dispose()
        app_engine.dispose()
