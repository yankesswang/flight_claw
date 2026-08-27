#!/usr/bin/env python3
"""每日匯率抓取與提醒 —— 從 launchd 跑，與 API server 無關。

形狀刻意跟 daily_check.py 一樣：抓一次、評估一次、只在有事時發一則、把成敗寫進
job_runs 讓系統狀態頁看得到。差別只在它打的是 Yahoo 而不是 Google Flights，所以
不會跟票價掃描搶同一個限流桶 —— 這也是它排在 08:30、票價掃描與住宿掃描都跑完
之後的原因。

它同時負責回填：任何一組樣本數不足的貨幣（剛新增的、或歷史被清掉的）會在這裡
自動補齊兩年，因為沒有分布的匯率頁只能顯示一個數字，而那個數字使用者本來就有。

Usage:
    python3 scripts/fx_check.py
"""

import os
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLIGHTCLAW = os.path.join(ROOT, "flightclaw")
SCRIPTS = os.path.join(FLIGHTCLAW, "scripts")
sys.path.insert(0, FLIGHTCLAW)
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fx_track
import notify
import status as run_status
from database import init_db
from env_config import load_env

# Shared loader: Arthur_App/.env then flight_claw/.env, real env vars win.
load_env()

_MAX_ALERTS = 4  # 匯率一天最多值得說這麼多件事；再多就是雜訊


def _send_digest(items: list[dict]) -> None:
    """一則摘要，沒事就完全安靜。

    匯率的提醒特別容易變成雜訊：一組貨幣只要低於目標價，它明天、後天、下週都還
    會低於目標價。抑制重複的邏輯在 fx_track.evaluate 裡（跟機票同一套），這裡只
    負責把已經通過的那幾則排好、發出去、記錄下來。
    """
    if not items:
        return

    items.sort(key=lambda item: item["tier"], reverse=True)
    shown = items[:_MAX_ALERTS]
    lines = [f"💱 <b>FlightClaw 匯率</b> {datetime.now().strftime('%m/%d')} ｜ {len(items)} 則"]
    for item in shown:
        lines.append(item["line"])
        if item.get("reason"):
            lines.append(f'　<i>↳ {item["reason"]}</i>')
    hidden = len(items) - len(shown)
    if hidden > 0:
        lines.append(f"…另 {hidden} 則（詳見匯率頁）")

    delivered, error = notify.send("\n".join(lines))
    if not delivered:
        print(f"  [Telegram] 發送失敗: {error}")
    for item in items:
        notify.record(item["pair"], item["tier"], item["tag"], item["rate"],
                      delivered=delivered, error=error, kind="fx")


def run() -> dict:
    started = datetime.now().astimezone()
    init_db()

    tracked = fx_track.list_tracked()
    if not tracked:
        print("沒有任何追蹤中的貨幣。")
        run_status.record_run("fx_check", "ok", started, meta={"tracked": 0})
        return {"ok": 0, "failed": 0, "alerts": 0}

    ok = failed = 0
    failures: list[dict] = []
    pending: list[dict] = []

    for row in tracked:
        pair = row["pair"]
        # 前一次觀測要在寫入今天之前讀，否則「單日跌幅」會拿今天跟今天比。
        history = fx_track.series(pair, days=10)
        prev_rate = history[-1]["rate"] if history else None

        filled = fx_track.ensure_history(pair)
        if filled and not filled.get("ok"):
            print(f"  [{pair}] 回填失敗：{filled.get('error')}")

        result = fx_track.capture(pair)
        if not result.get("ok"):
            failed += 1
            failures.append({"id": pair, "label": pair, "error": result.get("error"),
                             "retryable": True})
            print(f"✗ {pair}：{result.get('error')}")
            continue
        ok += 1

        analysis = fx_track.analyze(
            pair, budget_amount=row.get("budget_amount"),
            target_rate=row.get("target_rate"),
        )
        marker = "（交叉匯率）" if result.get("source") == "cross" else ""
        print(f"✓ {pair} {result['rate']}{marker} — {analysis['verdict']}"
              f"（百分位 {analysis.get('percentile')}）")

        decision = fx_track.evaluate(row, analysis, prev_rate=prev_rate)
        if decision.fire:
            pending.append({
                "pair": pair,
                "tier": decision.tier,
                "tag": decision.tag,
                "reason": decision.reason,
                "rate": analysis["current"],
                "line": fx_track.alert_line(row, analysis, decision),
            })

    _send_digest(pending)

    outcome = "ok" if failed == 0 else ("failed" if ok == 0 else "partial")
    run_status.record_run(
        "fx_check", outcome, started,
        ok_count=ok, failed_count=failed, failures=failures,
        meta={"tracked": len(tracked), "alerts": len(pending)},
    )
    print(f"\n完成：✓ {ok}  ✗ {failed}  📨 {len(pending)} 則匯率提醒")
    return {"ok": ok, "failed": failed, "alerts": len(pending)}


if __name__ == "__main__":
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] FlightClaw 匯率追蹤")
    run()
