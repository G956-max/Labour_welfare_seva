"""CLI entrypoint for the SevaFlow tenant-safe background worker.

Usage:
  python scripts/run_worker.py --once
  python scripts/run_worker.py --loop --interval 10
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.config import get_settings  # noqa: E402
from app.core.database import DatabaseManager  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from app.worker import run_worker_tick  # noqa: E402

_RUNNING = True


def _handle_stop(_signum: int, _frame: object) -> None:
    global _RUNNING
    _RUNNING = False


def main() -> int:
    parser = argparse.ArgumentParser(description="SevaFlow background job worker")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true", help="Run a single poll cycle and exit")
    mode.add_argument("--loop", action="store_true", help="Run continuously until SIGINT/SIGTERM")
    parser.add_argument(
        "--interval",
        type=int,
        default=int(os.getenv("WORKER_POLL_INTERVAL_SECONDS", "10")),
        help="Seconds to sleep between cycles in --loop mode (min 1)",
    )
    args = parser.parse_args()

    settings = get_settings()
    configure_logging(level=settings.log_level, environment=settings.app_env)
    db_manager = DatabaseManager(settings)
    db_manager.init()

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    try:
        if args.once:
            summary = run_worker_tick(db_manager, settings)
            print(json.dumps(summary), flush=True)
            return 1 if summary["errors"] else 0

        interval = max(1, args.interval)
        while _RUNNING:
            summary = run_worker_tick(db_manager, settings)
            print(json.dumps(summary), flush=True)
            for _ in range(interval):
                if not _RUNNING:
                    break
                time.sleep(1)
        return 0
    finally:
        db_manager.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
