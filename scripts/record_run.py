#!/usr/bin/env python3
"""Record a scheduled run's outcome into job_runs, from a shell script.

scan_rolling_year.sh orchestrates the nightly scan across regions in bash, so
the Python process that would naturally write the result never sees the whole
picture — each region is a separate invocation. Rather than move the loop into
Python (the staged region pauses are the point of the shell script), the shell
calls this at the end with its own tallies.

    scripts/record_run.py rolling_scan --status ok --ok 8 --failed 0 \
        --rate-limited 3 --started-at "$START_ISO" --meta '{"window":"..."}'

Without this, the app has no way to know whether last night's scan finished —
which is exactly the question the 系統狀態 page exists to answer.
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLIGHTCLAW = os.path.join(ROOT, "flightclaw")
sys.path.insert(0, FLIGHTCLAW)
sys.path.insert(0, os.path.join(FLIGHTCLAW, "scripts"))

import status as run_status
from database import init_db


def _parse_started(value: str | None) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        # Accept the shell's `date '+%Y-%m-%d %H:%M:%S'` format too, so the
        # caller doesn't need to remember which one this wants.
        try:
            parsed = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return datetime.now(timezone.utc)
    aware = parsed if parsed.tzinfo else parsed.astimezone()
    # job_runs.started_at is a naive DateTime column, and SQLite drops the
    # offset on write — so an aware local time is read back as if it were UTC.
    # Every other caller passes datetime.now(timezone.utc); normalise here too,
    # or the shell-driven rolling_scan lands 8h in the future and its duration
    # comes out negative.
    return aware.astimezone(timezone.utc)


def main() -> int:
    parser = argparse.ArgumentParser(description="記錄排程執行結果")
    parser.add_argument("kind", help="daily_check | rolling_scan | backup")
    parser.add_argument("--status", default="ok", choices=["ok", "partial", "failed"])
    parser.add_argument("--ok", type=int, default=0)
    parser.add_argument("--skipped", type=int, default=0)
    parser.add_argument("--failed", type=int, default=0)
    parser.add_argument("--rate-limited", type=int, default=0)
    parser.add_argument("--error", default=None)
    parser.add_argument("--started-at", default=None)
    parser.add_argument("--meta", default=None, help="JSON object")
    parser.add_argument("--failures", default=None, help="JSON array")
    args = parser.parse_args()

    init_db()

    def _load(raw, fallback):
        if not raw:
            return fallback
        try:
            return json.loads(raw)
        except ValueError:
            return fallback

    run_id = run_status.record_run(
        args.kind,
        args.status,
        _parse_started(args.started_at),
        ok_count=args.ok,
        skipped_count=args.skipped,
        failed_count=args.failed,
        rate_limited_count=args.rate_limited,
        error=args.error,
        failures=_load(args.failures, []),
        meta=_load(args.meta, {}),
    )
    print(f"recorded job_run #{run_id} kind={args.kind} status={args.status}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
