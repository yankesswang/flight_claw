#!/bin/bash
# Shared mutex for the two scan_fullyear.py schedules (春節窗口 03:00 / 全年 04:30).
#
# Both jobs drive the same Google Flights price-graph endpoint, which rate-limits
# hard (HTTP 429). Running them concurrently doubles the request rate and makes
# BOTH slower, so only one may hold the lock at a time.
#
# Usage — caller must set ROOT before sourcing:
#   source "$ROOT/scripts/scan_lock.sh"
#   acquire_scan_lock 1800 || { echo "…忙碌，跳過"; exit 0; }
#
# Note: acquire_scan_lock installs an EXIT/INT/TERM trap to release the lock, so
# callers should not set their own trap on those signals afterwards.

SCAN_LOCK_DIR="${SCAN_LOCK_DIR:-$ROOT/logs/.scan_fullyear.lock}"

# A lock counts as live only if the process that recorded it is still running —
# a crashed or killed run leaves the directory behind and must not block the
# next day's job forever.
_scan_lock_alive() {
  [ -d "$SCAN_LOCK_DIR" ] || return 1
  local pid
  pid=$(cat "$SCAN_LOCK_DIR/pid" 2>/dev/null)
  [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null
}

# A manual `python3 scripts/scan_fullyear.py …` holds no lock, so check for the
# process too — otherwise a scheduled job would pile on top of a hand-run scan.
_scan_running() { pgrep -f "scan_fullyear\.py" >/dev/null; }

# acquire_scan_lock <max_wait_seconds>
# Returns 0 once the lock is held, 1 if still busy after max_wait.
acquire_scan_lock() {
  local max_wait="${1:-0}" waited=0
  while :; do
    if ! _scan_running && mkdir "$SCAN_LOCK_DIR" 2>/dev/null; then
      echo $$ > "$SCAN_LOCK_DIR/pid"
      trap release_scan_lock EXIT INT TERM
      return 0
    fi
    _scan_lock_alive || rm -rf "$SCAN_LOCK_DIR" 2>/dev/null
    [ "$waited" -ge "$max_wait" ] && return 1
    sleep 20
    waited=$((waited + 20))
  done
}

release_scan_lock() { rm -rf "$SCAN_LOCK_DIR" 2>/dev/null; }
