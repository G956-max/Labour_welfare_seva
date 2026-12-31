"""Consolidation & parity-audit script: Express web DB -> FastAPI unified PostgreSQL DB.

Safe by default: runs in `--dry-run` mode and never modifies the target database unless
`--apply` is explicitly supplied. Supports SQLite and PostgreSQL on both source and target.

Usage:
  python scripts/consolidate_web_to_pg.py --source-url sqlite:///path/to/maiyam.db
  python scripts/consolidate_web_to_pg.py --source-url postgresql+psycopg://... --apply
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.config import get_settings  # noqa: E402
from app.models.core import MetaEntry, SyncRecord, User  # noqa: E402


def _normalize_url(raw: str) -> str:
    url = raw.strip()
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg://", 1)
    if url.startswith("postgresql://") and "+psycopg" not in url:
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


def run_consolidation(
    *,
    source_url: str,
    target_url: str,
    apply: bool = False,
    overwrite_older: bool = False,
) -> dict[str, Any]:
    src_engine = create_engine(_normalize_url(source_url), future=True)
    dst_engine = create_engine(_normalize_url(target_url), future=True)
    report: dict[str, Any] = {
        "mode": "APPLY" if apply else "DRY_RUN",
        "users": {"source": 0, "to_insert": 0, "conflicts": 0},
        "records": {"source": 0, "to_insert": 0, "to_update": 0, "skipped_newer_or_equal": 0},
        "meta": {"source": 0, "to_upsert": 0},
    }

    try:
        with src_engine.connect() as src:
            src_users = [dict(r._mapping) for r in src.execute(text("SELECT * FROM users")).all()]
            src_recs = [dict(r._mapping) for r in src.execute(text("SELECT * FROM records")).all()]
            src_meta = [dict(r._mapping) for r in src.execute(text("SELECT * FROM meta")).all()]

        report["users"]["source"] = len(src_users)
        report["records"]["source"] = len(src_recs)
        report["meta"]["source"] = len(src_meta)

        with Session(dst_engine) as dst:
            dst_users = {u.id: u for u in dst.execute(select(User)).scalars().all()}
            dst_usernames = {u.username.lower(): u.id for u in dst_users.values()}
            dst_recs = {(r.coll, r.id): r for r in dst.execute(select(SyncRecord)).scalars().all()}
            dst_meta = {m.key: m for m in dst.execute(select(MetaEntry)).scalars().all()}

            for u in src_users:
                uid = str(u["id"])
                uname = str(u["username"]).lower()
                if uid in dst_users:
                    continue
                if uname in dst_usernames and dst_usernames[uname] != uid:
                    report["users"]["conflicts"] += 1
                    continue
                report["users"]["to_insert"] += 1
                if apply:
                    dst.add(
                        User(
                            id=uid,
                            username=str(u["username"]),
                            name=str(u["name"]),
                            role=str(u["role"]),
                            pass_hash=str(u["pass_hash"]),
                            aadhaar=u.get("aadhaar"),
                            mobile=u.get("mobile"),
                            dob=u.get("dob"),
                            gender=u.get("gender"),
                            address=u.get("address"),
                            photo=u.get("photo"),
                            signature=u.get("signature"),
                            details=u.get("details"),
                            active=int(u.get("active", 1)),
                            created_by=u.get("created_by"),
                            created_at=str(u["created_at"]),
                            last_login=u.get("last_login"),
                        )
                    )

            for r in src_recs:
                key = (str(r["coll"]), str(r["id"]))
                src_ver = int(r.get("version") or 0)
                cur = dst_recs.get(key)
                if cur is None:
                    report["records"]["to_insert"] += 1
                    if apply:
                        dst.add(
                            SyncRecord(
                                coll=key[0],
                                id=key[1],
                                data=r.get("data"),
                                version=src_ver,
                                deleted=int(r.get("deleted") or 0),
                                updated_by=r.get("updated_by"),
                                updated_at=r.get("updated_at"),
                            )
                        )
                elif overwrite_older and src_ver > int(cur.version or 0):
                    report["records"]["to_update"] += 1
                    if apply:
                        cur.data = r.get("data")
                        cur.version = src_ver
                        cur.deleted = int(r.get("deleted") or 0)
                        cur.updated_by = r.get("updated_by")
                        cur.updated_at = r.get("updated_at")
                else:
                    report["records"]["skipped_newer_or_equal"] += 1

            for m in src_meta:
                k = str(m["key"])
                v = str(m["value"])
                cur_m = dst_meta.get(k)
                should_update = cur_m is None
                if cur_m is not None and k in {"version", "receipt"}:
                    try:
                        should_update = int(v) > int(cur_m.value)
                    except ValueError:
                        should_update = False
                if should_update:
                    report["meta"]["to_upsert"] += 1
                    if apply:
                        if cur_m is None:
                            dst.add(MetaEntry(key=k, value=v))
                        else:
                            cur_m.value = v

            if apply:
                dst.commit()
            else:
                dst.rollback()
    finally:
        src_engine.dispose()
        dst_engine.dispose()

    return report


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Audit or migrate Express web DB (users/records/meta) into unified FastAPI DB."
    )
    parser.add_argument("--source-url", required=True, help="Source SQLAlchemy DB URL")
    parser.add_argument(
        "--target-url",
        default="",
        help="Target SQLAlchemy DB URL (defaults to backend DATABASE_URL setting)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write changes inside a single transaction (default is read-only dry run)",
    )
    parser.add_argument(
        "--overwrite-older",
        action="store_true",
        help="Update target records when source version is strictly higher",
    )
    args = parser.parse_args()

    target = args.target_url.strip() or get_settings().sqlalchemy_database_url
    result = run_consolidation(
        source_url=args.source_url,
        target_url=target,
        apply=args.apply,
        overwrite_older=args.overwrite_older,
    )
    print(json.dumps(result, indent=2))
    return 1 if result["users"]["conflicts"] > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
