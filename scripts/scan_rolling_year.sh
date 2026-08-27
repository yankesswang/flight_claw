#!/bin/bash
# Daily rolling-365-day low-price tracking: TPE ⇄ every destination, both
# directions, from tomorrow to tomorrow+364.
#
# This is the job that commit f5dd2fc repurposed into a 17-day Lunar New Year
# window (scan_fullyear.sh). That window is a subset of this one, so this is now
# the only scheduled scan and the sole writer of the price series in flights.db.
#
# Scanned one region at a time (--scan-only) to spread Google's rate limit over
# the run, then ONE --analyze-only pass over all destinations at the end —
# _latest_scan_start() anchors freshness to the Taipei calendar day, so the
# analysis sees every region scanned tonight, not just the last one.

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOG_DIR="$ROOT/logs"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/scan_rolling_year.log"

if [ -x "$ROOT/.venv/bin/python3" ]; then
  PYTHON="$ROOT/.venv/bin/python3"
else
  PYTHON="python3"
fi

# Seconds to idle between regions, letting Google's soft rate limiter recover.
REGION_PAUSE="${REGION_PAUSE:-60}"

# Rolling window: tomorrow → +364 days. Recomputed every run so the horizon
# always stays a full year ahead (the old code used a fixed START, which broke
# pydantic validation once the date fell into the past).
if date -v+1d '+%Y-%m-%d' >/dev/null 2>&1; then   # BSD/macOS date
  START="$(date -v+1d '+%Y-%m-%d')"
  END="$(date -v+365d '+%Y-%m-%d')"
else                                              # GNU date
  START="$(date -d '+1 day' '+%Y-%m-%d')"
  END="$(date -d '+365 days' '+%Y-%m-%d')"
fi

# Shared with scan_fullyear.sh, which is now manual-only. Nothing else holds the
# lock on a schedule, so this normally acquires immediately; the 60 min wait is
# there for the case where someone kicked off a manual scan by hand.
# Fail loudly if the helper is missing — otherwise acquire_scan_lock returns 127
# and reads as "busy", silently skipping the job every night.
if [ ! -r "$ROOT/scripts/scan_lock.sh" ]; then
  echo "$(date '+%Y-%m-%d %H:%M:%S') ❌ 找不到 $ROOT/scripts/scan_lock.sh，無法取得掃描鎖，中止。" >> "$LOG"
  exit 1
fi
source "$ROOT/scripts/scan_lock.sh"
if ! acquire_scan_lock 3600; then
  echo "$(date '+%Y-%m-%d %H:%M:%S') ⚠️ 等待 60 分鐘仍有掃描在執行，跳過本次以免重疊。" >> "$LOG"
  "$PYTHON" "$ROOT/scripts/record_run.py" rolling_scan --status failed --ok 0 \
    --error "另一個掃描仍在執行，等待 60 分鐘後跳過" >> "$LOG" 2>&1 || true
  exit 0
fi

# Region names come from scan_fullyear.py so the two never drift apart; the
# hardcoded list is only a fallback if that import fails. Pass regions as args
# (e.g. `scan_rolling_year.sh 歐洲 非洲`) to re-run just those after a failure.
if [ "$#" -gt 0 ]; then
  REGION_LIST="$(printf '%s\n' "$@")"
else
  REGION_LIST="$("$PYTHON" - "$ROOT/scripts/scan_fullyear.py" <<'PYEOF' 2>/dev/null
import importlib.util, sys
spec = importlib.util.spec_from_file_location("scan_fullyear", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
print("\n".join(module.REGIONS))
PYEOF
)"
  if [ -z "$REGION_LIST" ]; then
    echo "$(date '+%Y-%m-%d %H:%M:%S') ⚠️ 無法從 scan_fullyear.py 讀出區域清單，改用內建 fallback。" >> "$LOG"
    REGION_LIST=$'東北亞\n東南亞\n南亞中東\n北美\n大洋洲\n歐洲\n中南美洲\n非洲'
  fi
fi

echo "" >> "$LOG"
RUN_STARTED="$(date '+%Y-%m-%d %H:%M:%S')"
echo "$RUN_STARTED ===== 開始全年掃描 (分區批次) =====" >> "$LOG"
echo "掃描區間：$START → $END" >> "$LOG"

# The app cannot read this log, and until it could there was no way for the UI
# to answer 「昨晚的掃描跑完了嗎？」. Every exit path below records a job_runs
# row; the 系統狀態 page reads only that.
record_run() {
  "$PYTHON" "$ROOT/scripts/record_run.py" rolling_scan \
    --status "$1" --ok "$2" --failed "$3" --rate-limited "$4" \
    --started-at "$RUN_STARTED" \
    --meta "{\"start\":\"$START\",\"end\":\"$END\",\"regions\":$5}" \
    ${6:+--error "$6"} >> "$LOG" 2>&1 || true
}

failed_regions=0
ok_regions=0
total_regions=0
while IFS= read -r region; do
  [ -z "$region" ] && continue
  total_regions=$((total_regions + 1))
  echo "$(date '+%Y-%m-%d %H:%M:%S') 區域 $region 開始" >> "$LOG"
  if "$PYTHON" "$ROOT/scripts/scan_fullyear.py" \
      --region "$region" --scan-only --start "$START" --end "$END" >> "$LOG" 2>&1; then
    ok_regions=$((ok_regions + 1))
    echo "$(date '+%Y-%m-%d %H:%M:%S') 區域 $region 結束" >> "$LOG"
  else
    status=$?
    failed_regions=$((failed_regions + 1))
    # Keep going: one region rate-limited out shouldn't cost the other seven.
    echo "$(date '+%Y-%m-%d %H:%M:%S') 區域 $region 結束 (失敗 exit $status)" >> "$LOG"
  fi
  sleep "$REGION_PAUSE"
done <<< "$REGION_LIST"

# Count the throttling this run actually hit, so the status page can show
# 「Google 429 次數」 without anyone grepping a log.
rate_limited=$(grep -c 'HTTP Error 429\|連續空回應' "$LOG" 2>/dev/null || echo 0)

echo "$(date '+%Y-%m-%d %H:%M:%S') ── 全年榜單分析 ──" >> "$LOG"
if "$PYTHON" "$ROOT/scripts/scan_fullyear.py" \
    --analyze-only --countries 全球 --start "$START" --end "$END" >> "$LOG" 2>&1; then
  if [ "$failed_regions" -gt 0 ]; then
    echo "$(date '+%Y-%m-%d %H:%M:%S') ===== 完成 ($failed_regions 個區域失敗) =====" >> "$LOG"
    record_run partial "$ok_regions" "$failed_regions" "$rate_limited" "$total_regions"
  else
    echo "$(date '+%Y-%m-%d %H:%M:%S') ===== 完成 =====" >> "$LOG"
    record_run ok "$ok_regions" 0 "$rate_limited" "$total_regions"
  fi
else
  status=$?
  echo "$(date '+%Y-%m-%d %H:%M:%S') ===== 分析失敗 (exit $status) =====" >> "$LOG"
  record_run failed "$ok_regions" "$failed_regions" "$rate_limited" "$total_regions" "分析階段失敗 (exit $status)"
  exit "$status"
fi
