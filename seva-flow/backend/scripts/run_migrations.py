"""Explicit Alembic migration runner (never executed automatically during API startup)."""

from __future__ import annotations

import argparse
from pathlib import Path

from alembic import command
from alembic.config import Config


def main() -> int:
    parser = argparse.ArgumentParser(description="Run SevaFlow Alembic database migrations.")
    parser.add_argument(
        "action",
        choices=["upgrade", "downgrade", "current", "history"],
        default="upgrade",
        nargs="?",
    )
    parser.add_argument("--revision", default=None, help="Target Alembic revision.")
    args = parser.parse_args()

    backend_dir = Path(__file__).resolve().parent.parent
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))

    if args.action == "upgrade":
        command.upgrade(alembic_cfg, args.revision or "head")
    elif args.action == "downgrade":
        command.downgrade(alembic_cfg, args.revision or "-1")
    elif args.action == "current":
        command.current(alembic_cfg, verbose=True)
    elif args.action == "history":
        command.history(alembic_cfg, verbose=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
