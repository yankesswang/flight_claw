#!/bin/bash
# 2027 Lunar New Year long-holiday scan. Global destinations, 2027-01-29 to
# 2027-02-14, 9-12 nights on the main board.
#
# NO LONGER SCHEDULED — run by hand when you want the LNY-specific board printed.
# The 04:30 rolling-year scan covers tomorrow → +364 days, so this window's price
# rows land in flights.db either way; analyze_vacations() only prints (it writes
# nothing), and the UI's 「2027 春節窗口」 scope computes live from those same rows
# via /api/vacations. Running this on a schedule re-fetched ~196 routes nightly
# for output that existed only in this log.

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOG_DIR="$ROOT/logs"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/scan_fullyear.log"

if [ -x "$ROOT/.venv/bin/python3" ]; then
  PYTHON="$ROOT/.venv/bin/python3"
else
  PYTHON="python3"
fi

# Shared with scan_rolling_year.sh: only one scan may talk to Google at a time.
# Wait up to 30 min for a manual run or an overrunning rolling-year scan to
# finish rather than skipping outright — this is the daily-priority job.
# Fail loudly if the helper is missing — otherwise acquire_scan_lock returns 127
# and reads as "busy", silently skipping the job every night.
if [ ! -r "$ROOT/scripts/scan_lock.sh" ]; then
  echo "$(date '+%Y-%m-%d %H:%M:%S') ❌ 找不到 $ROOT/scripts/scan_lock.sh，無法取得掃描鎖，中止。" >> "$LOG"
  exit 1
fi
source "$ROOT/scripts/scan_lock.sh"
if ! acquire_scan_lock 1800; then
  echo "$(date '+%Y-%m-%d %H:%M:%S') ⚠️ 等待 30 分鐘仍有掃描在執行，跳過本次以免重疊。" >> "$LOG"
  exit 0
fi

echo "" >> "$LOG"
echo "$(date '+%Y-%m-%d %H:%M:%S') ===== 開始 2027 春節全球長假掃描 =====" >> "$LOG"

if "$PYTHON" "$ROOT/scripts/scan_fullyear.py" >> "$LOG" 2>&1; then
  echo "$(date '+%Y-%m-%d %H:%M:%S') ===== 完成 =====" >> "$LOG"
else
  status=$?
  echo "$(date '+%Y-%m-%d %H:%M:%S') ===== 失敗 (exit $status) =====" >> "$LOG"
  exit "$status"
fi
