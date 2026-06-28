#!/bin/bash
# 全年掃描即時狀態
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOG="$ROOT/logs/scan_fullyear.log"
PY="$ROOT/.venv/bin/python3"; [ -x "$PY" ] || PY=python3

if pgrep -f "scan_fullyear.py --region" >/dev/null; then
  REG=$(grep -E "區域 .* 開始" "$LOG" | tail -1 | sed -E 's/.*區域 (.*) 開始.*/\1/')
  echo "🟢 掃描中 — 目前區域: ${REG:-?}"
else
  echo "⚪ 無掃描進程 (已完成或未啟動)"
fi

SL=$(grep -n "開始全年掃描 (分區批次)" "$LOG" | tail -1 | cut -d: -f1)
RUN=$(tail -n +"${SL:-1}" "$LOG")
echo "── 本次 run ──"
echo "$RUN" | grep -E "區域 .* (開始|結束)" | sed 's/^/  /' | tail -8
echo "  最新進度: $(echo "$RUN" | grep -oE '\[[0-9]+/[0-9]+\][^(]*\(failed: [0-9]+\)' | tail -1)"
echo "  軟限流冷卻: $(echo "$RUN" | grep -c '連續空回應') 次 ｜ 429退避: $(echo "$RUN" | grep -c 'HTTP Error 429') 次"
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
print(f"  近12小時寫入: {n:,} 筆")
PYEOF
