#!/bin/bash
# Daily holiday-window price scan. Defaults to the 2027 Lunar New Year leave
# window (2027-01-29 to 2027-02-14), using the Google Flights price-graph API.

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOG_DIR="$ROOT/logs"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/scan_fullyear.log"

if [ -x "$ROOT/.venv/bin/python3" ]; then
  PYTHON="$ROOT/.venv/bin/python3"
else
  PYTHON="python3"
fi

# Overlap guard: skip if a previous scan is still running (e.g. a long manual run
# when the 03:00 job fires) so we never double the request rate.
if pgrep -f "scan_fullyear\.py" >/dev/null; then
  echo "$(date '+%Y-%m-%d %H:%M:%S') ⚠️ 已有掃描在執行，跳過本次以免重疊。" >> "$LOG"
  exit 0
fi

echo "" >> "$LOG"
echo "$(date '+%Y-%m-%d %H:%M:%S') ===== 開始 2027 春節區間掃描 (價格圖) =====" >> "$LOG"

"$PYTHON" "$ROOT/scripts/scan_fullyear.py" >> "$LOG" 2>&1

echo "$(date '+%Y-%m-%d %H:%M:%S') ===== 完成 =====" >> "$LOG"
