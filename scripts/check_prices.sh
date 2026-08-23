#!/bin/bash
# Daily price check for FlightClaw — works with or without server running

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOG_DIR="$ROOT/logs"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/check.log"

# Use venv python if available, otherwise system python3
if [ -f "$ROOT/.venv/bin/python3" ]; then
  PYTHON="$ROOT/.venv/bin/python3"
else
  PYTHON="python3"
fi

echo "" >> "$LOG"
echo "$(date '+%Y-%m-%d %H:%M:%S') ===== 開始每日刷新 =====" >> "$LOG"

"$PYTHON" "$ROOT/scripts/daily_check.py" >> "$LOG" 2>&1

echo "$(date '+%Y-%m-%d %H:%M:%S') ===== 完成 =====" >> "$LOG"
