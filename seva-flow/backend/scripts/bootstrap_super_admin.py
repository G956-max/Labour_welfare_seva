"""Explicit CLI script to bootstrap the initial SUPER_ADMIN account.

Never hardcodes credentials and never accepts passwords as command-line arguments
(preventing shell-history and process-list exposure).

Usage (interactive — recommended):
    python scripts/bootstrap_super_admin.py

Usage (non-interactive via environment variables, e.g. CI / provisioning):
    BOOTSTRAP_ADMIN_NAME="Owner Name"
    BOOTSTRAP_ADMIN_EMAIL="owner@example.org"
    BOOTSTRAP_ADMIN_PHONE="+919876543210"
    BOOTSTRAP_ADMIN_PASSWORD="<strong-12+-char-password>"
    python scripts/bootstrap_super_admin.py --from-env
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.auth_security import (
    constant_time_equal,
    hash_argon2,
    normalize_email,
    normalize_phone,
    validate_email_address,
    validate_password_policy,
    validate_phone_number,
)
from app.core.config import Settings, get_settings
from app.core.database import configure_database
from app.models.auth import AuthUser, Role, UserAuditLog, UserCredential, UserRole
from sqlalchemy import func, select
from sqlalchemy.orm import Session


def create_super_admin(
    db: Session,
    *,
    settings: Settings,
    full_name: str,
    email: str,
    phone: str,
    password: str,
    password_confirmation: str,
) -> tuple[str, str]:
    """Create an active, email-verified SUPER_ADMIN user with Argon2id password hashing."""
    clean_name = full_name.strip()
    if len(clean_name) < 2 or len(clean_name) > 160:
        raise ValueError("Full name must be between 2 and 160 characters.")

    clean_email = normalize_email(email)
    email_err = validate_email_address(clean_email)
    if email_err:
        raise ValueError(email_err)

    clean_phone = normalize_phone(phone)
    phone_err = validate_phone_number(clean_phone)
    if phone_err:
        raise ValueError(phone_err)

    if not constant_time_equal(password, password_confirmation):
        raise ValueError("Passwords do not match.")

    pw_errors = validate_password_policy(
        password,
        min_length=settings.password_min_length,
        email=clean_email,
        full_name=clean_name,
    )
    if pw_errors:
        raise ValueError("Password rejected: " + " ".join(pw_errors))

    existing = db.execute(
        select(AuthUser).where(
            (func.lower(AuthUser.email) == clean_email) | (AuthUser.phone == clean_phone)
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ValueError(
            "An account with this email or phone already exists. "
            "Refusing to overwrite existing account credentials."
        )

    super_admin_role = db.execute(
        select(Role).where(Role.code == "SUPER_ADMIN")
    ).scalar_one_or_none()
    if super_admin_role is None:
        raise RuntimeError(
            "SUPER_ADMIN role not found. Run database migrations (0003_auth_security) first."
        )

    now = datetime.now(tz=UTC)
    user = AuthUser(
        full_name=clean_name,
        email=clean_email,
        phone=clean_phone,
        status="active",
        email_verified_at=now,
    )
    db.add(user)
    db.flush()

    db.add(
        UserCredential(
            user_id=user.id,
            password_hash=hash_argon2(password),
            algorithm="argon2id",
            password_changed_at=now,
        )
    )
    db.add(UserRole(user_id=user.id, role_id=super_admin_role.id, assigned_by=user.id))
    db.add(
        UserAuditLog(
            user_id=user.id,
            actor_user_id=user.id,
            event_type="SUPER_ADMIN_BOOTSTRAPPED",
            request_id="cli-bootstrap",
            metadata_json='{"source":"bootstrap_super_admin_cli","role":"SUPER_ADMIN"}',
        )
    )
    db.commit()
    return user.id, clean_email


def _read_inputs(*, from_env: bool) -> tuple[str, str, str, str, str]:
    if from_env:
        name = os.getenv("BOOTSTRAP_ADMIN_NAME", "")
        email = os.getenv("BOOTSTRAP_ADMIN_EMAIL", "")
        phone = os.getenv("BOOTSTRAP_ADMIN_PHONE", "")
        password = os.getenv("BOOTSTRAP_ADMIN_PASSWORD", "")
        if not (name and email and phone and password):
            raise ValueError(
                "When using --from-env, set BOOTSTRAP_ADMIN_NAME, BOOTSTRAP_ADMIN_EMAIL, "
                "BOOTSTRAP_ADMIN_PHONE, and BOOTSTRAP_ADMIN_PASSWORD."
            )
        return name, email, phone, password, password

    name = input("Full name: ").strip()
    email = input("Email address: ").strip()
    phone = input("Phone number (e.g. +919876543210): ").strip()
    password = getpass.getpass("Password (12+ chars, upper/lower/digit/special): ")
    confirm = getpass.getpass("Confirm password: ")
    return name, email, phone, password, confirm


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Bootstrap an initial SUPER_ADMIN account in the SevaFlow auth database."
    )
    parser.add_argument(
        "--from-env",
        action="store_true",
        help="Read BOOTSTRAP_ADMIN_* variables from the environment instead of prompting.",
    )
    args = parser.parse_args()

    try:
        full_name, email, phone, password, confirm = _read_inputs(from_env=args.from_env)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    settings = get_settings()
    db_manager = configure_database(settings)
    try:
        with db_manager.session_factory() as db:
            user_id, clean_email = create_super_admin(
                db,
                settings=settings,
                full_name=full_name,
                email=email,
                phone=phone,
                password=password,
                password_confirmation=confirm,
            )
        print(f"SUPER_ADMIN created successfully (user_id={user_id}, email={clean_email}).")
        print("Next step: sign in via POST /api/v1/auth/login and enroll TOTP MFA.")
        return 0
    except (ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        db_manager.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
