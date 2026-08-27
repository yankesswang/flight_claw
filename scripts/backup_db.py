#!/usr/bin/env python3
"""Nightly database backup — snapshot, retain, record.

Run from launchd (see com.flightclaw.backup.plist) or by hand:

    python3 scripts/backup_db.py            # snapshot + apply retention
    python3 scripts/backup_db.py --list     # what snapshots exist
    python3 scripts/backup_db.py --restore  # print the restore steps
    python3 scripts/backup_db.py --export csv > flights.csv

The run is recorded in job_runs, so a backup that stops happening shows up on
the 系統狀態 page rather than only in the absence of files nobody looks at.
"""

import argparse
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLIGHTCLAW = os.path.join(ROOT, "flightclaw")
sys.path.insert(0, FLIGHTCLAW)
sys.path.insert(0, os.path.join(FLIGHTCLAW, "scripts"))

import backup
import status as run_status
from database import init_db


def _human(size: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f}{unit}" if unit != "B" else f"{size}B"
        size /= 1024
    return f"{size:.1f}GB"


def main() -> int:
    parser = argparse.ArgumentParser(description="FlightClaw 資料庫備份")
    parser.add_argument("--list", action="store_true", help="列出現有備份")
    parser.add_argument("--restore", action="store_true", help="印出還原步驟")
    parser.add_argument("--export", choices=["csv", "json"], help="匯出價格歷史")
    parser.add_argument("--prune-only", action="store_true", help="只套用保留策略，不新增備份")
    args = parser.parse_args()

    init_db()

    if args.restore:
        print(backup.RESTORE_INSTRUCTIONS)
        return 0

    if args.export:
        sys.stdout.write(backup.export_csv() if args.export == "csv" else backup.export_json())
        return 0

    if args.list:
        entries = backup.list_backups()
        if not entries:
            print("尚無備份。")
            return 0
        for entry in entries:
            print(f"{entry['created_at'][:19]}  {_human(entry['size_bytes']):>8}  {entry['name']}")
        state = backup.status()
        print(f"\n共 {state['count']} 份，合計 {_human(state['total_bytes'])}"
              f"（保留策略：{state['retention']['daily']} 日 / "
              f"{state['retention']['weekly']} 週 / {state['retention']['monthly']} 月）")
        return 0

    started = datetime.now(timezone.utc)
    try:
        if args.prune_only:
            result = {"pruned": backup.prune(), "created": None}
        else:
            result = backup.run_daily()
    except Exception as exc:
        run_status.record_run("backup", "failed", started, error=str(exc))
        print(f"備份失敗：{exc}", file=sys.stderr)
        return 1

    created = result.get("created")
    if created:
        print(f"✓ 備份 {created['name']}（{_human(created['size_bytes'])}，"
              f"壓縮 {created.get('compression_ratio', '?')}x）")
    removed = result["pruned"]["removed"]
    if removed:
        print(f"  依保留策略刪除 {len(removed)} 份舊備份")
    thinned = result.get("history_thinned") or {}
    if thinned.get("deleted"):
        print(f"  價格歷史精簡 {thinned['deleted']:,} 筆（保留 {thinned['keep_days']} 天內的完整記錄）")

    run_status.record_run(
        "backup", "ok", started, ok_count=1,
        meta={
            "name": created["name"] if created else None,
            "size_bytes": created["size_bytes"] if created else None,
            "removed": len(removed),
            "history_deleted": thinned.get("deleted", 0),
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
