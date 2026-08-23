#!/bin/bash
# 掃描狀態：全年 rolling 365 天 (04:30，唯一排程) + 春節窗口 (已退役，僅手動執行)
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/.venv/bin/python3"; [ -x "$PY" ] || PY=python3

# report_job <標題> <log 路徑> <本次 run 的起始標記>
report_job() {
  local title="$1" log="$2" marker="$3"
  echo "── $title ──"
  if [ ! -f "$log" ]; then
    echo "  ⚪ 尚無 log ($log)"
    return
  fi

  local start_line run
  start_line=$(grep -n "$marker" "$log" | tail -1 | cut -d: -f1)
  run=$(tail -n +"${start_line:-1}" "$log")

  # 只有還沒印出結束標記，才算這條排程仍在跑。
  if echo "$run" | grep -qE "===== (完成|失敗|分析失敗)"; then
    echo "  ⚪ 已完成 — $(echo "$run" | grep -E '===== (完成|失敗|分析失敗)' | tail -1)"
  elif pgrep -f "scan_fullyear\.py" >/dev/null; then
    local reg
    reg=$(echo "$run" | grep -E "區域 .* 開始" | tail -1 | sed -E 's/.*區域 (.*) 開始.*/\1/')
    echo "  🟢 掃描中${reg:+ — 目前區域: $reg}"
  else
    echo "  🟡 中斷？(有起始標記但無結束標記，也沒有掃描進程)"
  fi

  echo "  起始: $(echo "$run" | head -1)"
  echo "$run" | grep -E "區域 .* (開始|結束)" | sed 's/^/  /' | tail -6
  local progress
  progress=$(echo "$run" | grep -oE '\[[0-9]+/[0-9]+\][^(]*' | tail -1)
  [ -n "$progress" ] && echo "  最新進度: $progress"
  echo "  軟限流冷卻: $(echo "$run" | grep -c '連續空回應') 次 ｜ 429退避: $(echo "$run" | grep -c 'HTTP Error 429') 次"
}

report_job "全年 rolling 365 天 (04:30)" "$ROOT/logs/scan_rolling_year.log" "===== 開始全年掃描 (分區批次) ====="
echo
# 春節窗口掃描已無排程（rolling scan 的 365 天窗口本來就涵蓋 1/29-2/14），
# 所以這裡的時間戳通常是舊的手動執行 —— 不代表排程掛掉。
report_job "春節窗口 (僅手動)" "$ROOT/logs/scan_fullyear.log" "===== 開始 2027 春節全球長假掃描 ====="
echo

if [ -d "$ROOT/logs/.scan_fullyear.lock" ]; then
  echo "🔒 掃描鎖持有中 (pid $(cat "$ROOT/logs/.scan_fullyear.lock/pid" 2>/dev/null || echo '?'))"
fi

"$PY" - <<PYEOF 2>/dev/null
import sys
from datetime import datetime, timezone, timedelta
sys.path.insert(0,"$ROOT/flightclaw"); sys.path.insert(0,"$ROOT/flightclaw/scripts")
from database import PriceHistory, get_session, init_db
init_db()
# Count writes in the last 12h (timestamps are UTC; avoids local/UTC date-boundary skew).
cutoff = datetime.now(timezone.utc) - timedelta(hours=12)
with get_session() as s:
    rows = s.query(PriceHistory.timestamp).all()
    n = sum(1 for (ts,) in rows if ts and (ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)) >= cutoff)
print(f"近12小時寫入: {n:,} 筆")
PYEOF
