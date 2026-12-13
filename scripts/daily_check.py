#!/usr/bin/env python3
"""
Daily price refresh for manually-tracked routes — runs from launchd, independent
of the API server.

This script used to own a private copy of everything: its own retry-free search
loop, its own Telegram helpers, its own alert thresholds as module constants,
and its own dedup state in a JSON file. That meant the rules you saw in the UI
and the rules that actually fired could drift apart, and a broken notification
channel was invisible outside a log file.

It now drives the same modules the API does:

    scan_ops.refresh_flight  一次刷新的重試、分類、來源健康與 provenance
    alerts.evaluate          每條追蹤自己的通知條件（不再是全域常數）
    notify                   送出並記錄結果，壞掉的通道會出現在系統狀態頁
    status.record_run        這次跑完的成敗數字，首頁與狀態頁都讀這張表

Usage:
    python3 scripts/daily_check.py
"""

import os
import sys
from html import escape
from datetime import datetime, timezone

# Resolve paths
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLIGHTCLAW = os.path.join(ROOT, "flightclaw")
SCRIPTS = os.path.join(FLIGHTCLAW, "scripts")
sys.path.insert(0, FLIGHTCLAW)
sys.path.insert(0, SCRIPTS)
# This script's own directory, so `import stay_check` works however this module
# is loaded. Running it as __main__ puts it on the path implicitly; importlib
# (tests, some schedulers) does not, and the failure is an ImportError at the
# top of the daily job rather than anywhere useful.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import alerts
import flight_status
import fx
import guardian
import notify
import scan_ops
import signals
import source_health
import status as run_status
import usage
from advice import build_price_advice
from airports import label as _airport_label
from database import PriceHistory, TrackedFlight, get_session, init_db

import stay_check
import watches
from env_config import load_env

# Shared loader: Arthur_App/.env then flight_claw/.env, real env vars win.
load_env()

_MAX_ALERTS = 5  # cap on flagged items per digest, across flights *and* stays

# Stays get a reserved slice rather than competing for the same five slots.
# Without it a night where five fares fire pushes a free-cancellation deadline
# off the bottom of the message — and that is the one item that expires.
_STAY_SLOTS = 2


def _short_date(value: str | None) -> str:
    """'2026-12-19' -> '12/19'."""
    return value[5:].replace("-", "/") if value else ""


def _allocate(flights: list[dict], stays: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split the digest's five lines between fares and stays.

    Not a straight top-5: the two kinds are not interchangeable. A fare that
    dropped 8% can wait for tomorrow's digest; a free-cancellation deadline
    three days out cannot, so anything flagged `bypass_cap` is shown whatever
    else is competing. Unused slots flow both ways so a quiet night on one side
    is not wasted.
    """
    forced = [s for s in stays if s.get("bypass_cap")]
    optional = [s for s in stays if not s.get("bypass_cap")]
    stay_room = max(0, min(len(stays), _STAY_SLOTS + max(0, _MAX_ALERTS - _STAY_SLOTS - len(flights))))
    shown_stays = forced[:_MAX_ALERTS]
    for item in optional:
        if len(shown_stays) >= max(stay_room, len(forced)):
            break
        shown_stays.append(item)
    flight_room = max(0, _MAX_ALERTS - len(shown_stays))
    return flights[:flight_room], shown_stays


def _send_digest(items: list[dict], stays: list[dict] | None = None) -> None:
    """One terse, priority-sorted digest. Silent when nothing is new.

    One message, not two. A separate 「住宿」 push would double the volume of a
    channel whose entire value depends on being worth opening every time.

    Every send is recorded per subject, which is both what enforces each
    route's max_per_day and what lets the status page notice a dead channel —
    the old code printed the failure to a log nobody reads.
    """
    stays = stays or []
    if not items and not stays:
        return  # quiet days stay quiet — no noise to train you into ignoring it

    items.sort(key=lambda item: item["tier"], reverse=True)
    shown_flights, shown_stays = _allocate(items, stays)

    total = len(items) + len(stays)
    lines = [f"✈️ <b>FlightClaw</b> {datetime.now().strftime('%m/%d')} ｜ {total} 則"]
    for item in shown_flights:
        origin, dest = item["route"].split(" → ")
        route = f"{_airport_label(origin)}→{_airport_label(dest)}"
        lines.append(
            f'{escape(item["tag"])} <b>{escape(route)}</b> {escape(item["dates"])} '
            f'{item["price"]:,.0f}{item["currency"]} '
            f'<a href="{item["url"]}">訂</a>'
        )
        if item.get("reason"):
            lines.append(f'　<i>↳ {escape(item["reason"])}</i>')
    hidden_flights = len(items) - len(shown_flights)
    if hidden_flights > 0:
        lines.append(f"…另 {hidden_flights} 則機票（詳見系統狀態頁）")

    if shown_stays:
        lines.extend(stay_check.format_lines(shown_stays, limit=len(shown_stays)))
        hidden_stays = len(stays) - len(shown_stays)
        if hidden_stays > 0:
            lines.append(f"…另 {hidden_stays} 則住宿（詳見今日機會）")

    # 旅程層的訊號：整趟成本變化、出發近了還沒訂、住宿免費取消到期、行前待辦
    # 逾期。這四種都有硬截止日，而且都不是「某條航線今天多少錢」——票價迴圈
    # 看不到它們，所以要在這裡補上。同一則訊息，不是第二則推播。
    trip_lines, trip_signals = _trip_signal_lines()
    if trip_lines:
        lines.extend(trip_lines)
        total += len(trip_signals)
        lines[0] = f"✈️ <b>FlightClaw</b> {datetime.now().strftime('%m/%d')} ｜ {total} 則"

    delivered, error = notify.send("\n".join(lines))
    if not delivered:
        print(f"  [Telegram] 發送失敗: {error}")
    for item in shown_flights:
        notify.record(item["flight_id"], item["tier"], item["tag"], item["price"],
                      delivered=delivered, error=error, kind=item.get("kind", "flight"))
    for item in shown_stays:
        notify.record(item["subject_id"], item["tier"], item["tag"], item.get("price"),
                      delivered=delivered, error=error, kind="stay")
    for signal in trip_signals:
        notify.record(signal["subject"], signal["rank"], signal["label"],
                      signal.get("amount"), delivered=delivered, error=error, kind="trip")


# 只取旅程層的四種。票價類的訊號（達標、新低、跌幅）已經由上面的 alerts.evaluate
# 迴圈處理過，兩邊都送就會是同一件事說兩次 —— 而重複正是這個頻道最快失去信任的
# 方式。
_TRIP_SIGNAL_KINDS = (signals.TRIP_DOWN, signals.UNBOOKED,
                      signals.STAY_DEADLINE, signals.CHECKLIST)
_TRIP_SIGNAL_MAX = 4


def _trip_signal_lines() -> tuple[list[str], list[dict]]:
    """旅程層的提醒，每一則都帶著它的「為什麼現在」。"""
    try:
        found = [s for s in signals.collect() if s["kind"] in _TRIP_SIGNAL_KINDS]
    except Exception as exc:  # noqa: BLE001
        print(f"  [旅程] 訊號評估失敗，本次日報略過這一段: {exc}")
        return [], []
    if not found:
        return [], []
    picked = found[:_TRIP_SIGNAL_MAX]
    lines = ["", "<b>旅程</b>"]
    for signal in picked:
        lines.append(f'{signal["icon"]} {signal["title"]}')
        lines.append(f'　<i>↳ {signal["why_now"]}</i>')
    if len(found) > len(picked):
        lines.append(f"…另 {len(found) - len(picked)} 則（詳見「我的旅程」）")
    return lines, picked


def _row_twd(row) -> float | None:
    """TWD for one price row — prefers the value frozen at capture time.

    A tracked route's history can mix currencies across its lifetime (most
    visibly since a round trip now prices as 去程單程+回程單程 summed in TWD,
    while older rows still hold the round-trip search's native-currency
    total). Comparing raw `best_price` across that mix reads a real price
    move as a huge swing just because the unit changed underfoot — this is
    what keeps 跌幅/新低 comparisons apples-to-apples.
    """
    if row.price_twd is not None:
        return row.price_twd
    return fx.to_twd(row.best_price, row.currency or "TWD")


def _previous_price(flight_id: str) -> float | None:
    with get_session() as session:
        row = (
            session.query(PriceHistory)
            .filter(PriceHistory.flight_id == flight_id, PriceHistory.best_price.isnot(None))
            .order_by(PriceHistory.timestamp.desc())
            .first()
        )
        return _row_twd(row) if row else None


def _history_low(flight_id: str) -> float | None:
    with get_session() as session:
        rows = (
            session.query(PriceHistory)
            .filter(PriceHistory.flight_id == flight_id, PriceHistory.best_price > 0)
            .all()
        )
        twd_values = [v for v in (_row_twd(row) for row in rows) if v is not None and v > 0]
        return min(twd_values) if twd_values else None


def run() -> dict:
    init_db()
    started = datetime.now(timezone.utc)

    with get_session() as session:
        # Only manually-tracked routes. The thousands of "-OW" rows belong to the
        # nightly full-year scan; re-querying them here multiplied request volume
        # ~17x and was the main driver of Google Flights HTTP 429s.
        flights = [
            {
                "id": f.id, "origin": f.origin, "destination": f.destination,
                "date": f.date, "return_date": f.return_date,
                "target_price": f.target_price,
            }
            for f in session.query(TrackedFlight).filter(~TrackedFlight.id.like("%-OW")).all()
        ]

    if not flights:
        print("No flights tracked.")

    ok = skipped = failed = rate_limited = archived = 0
    failures: list[dict] = []
    pending: list[dict] = []

    for flight in flights:
        route = f"{flight['origin']} → {flight['destination']} ({flight['date']})"
        rule = alerts.get_rule(flight["id"])

        # A departed route with auto-archive on stops costing requests entirely.
        if alerts.is_archived(flight["date"], rule):
            archived += 1
            continue

        prev_price = _previous_price(flight["id"])
        low_before = _history_low(flight["id"])
        outcome = scan_ops.refresh_flight(flight["id"], source="daily_check")

        if not outcome.ok:
            label = source_health.label(outcome.category)
            if outcome.category in (source_health.NO_FLIGHTS, source_health.NOT_ON_SALE):
                skipped += 1
                print(f"  — {route}: {label}")
                continue
            failed += 1
            if outcome.category in (source_health.RATE_LIMITED, source_health.SOFT_BLOCKED):
                rate_limited += 1
            stale = ""
            if outcome.last_known and outcome.last_known.get("observed_at"):
                # Say out loud that the number on screen is now a held-over one.
                stale = f"（保留 {outcome.last_known['observed_at'][:16]} 的價格）"
            print(f"  ✗ {route}: {label} {outcome.message or ''}{stale}")
            failures.append({
                "flight_id": flight["id"], "route": outcome.route,
                "category": outcome.category, "category_label": label,
                "message": outcome.message, "retryable": True,
            })
            continue

        ok += 1
        with get_session() as session:
            tracked = session.get(TrackedFlight, flight["id"])
            advice = build_price_advice(
                tracked.date, tracked.target_price, tracked.price_history,
            ) if tracked else {"action": "WAIT", "score": 0}

        print(
            f"  ✓ {route}: {outcome.price:,.0f} {outcome.currency} ({outcome.airline})"
            f" | 建議: {advice['action']} ({advice['score']})"
        )

        # 用 TWD 值比對，不要用 outcome.price 的原幣別 —— 追蹤歷史可能混著
        # 舊制（單一幣別的來回搜尋總價）跟新制（單程加總後已經是 TWD），拿原幣別
        # 直接相減，幣別一換算就會被讀成一次巨幅漲跌，觸發假警報。
        current_twd = outcome.price_twd if outcome.price_twd is not None else outcome.price
        decision = alerts.evaluate(
            flight["id"], current_twd, prev_price, advice,
            flight["target_price"], depart_date=flight["date"],
            rule=rule, history_low=low_before,
        )
        if decision.fire:
            dates = _short_date(flight["date"])
            if flight["return_date"]:
                dates += f"-{_short_date(flight['return_date'])}"
            pending.append({
                "flight_id": flight["id"],
                "tier": decision.tier,
                "tag": decision.tag,
                # 「為什麼現在通知」——一則說不出這句話的提醒，就是訓練你忽略
                # 這個頻道的那一則。alerts.evaluate 一直都算得出這個理由，
                # 只是以前沒有送出去。
                "reason": decision.reason,
                "route": f"{flight['origin']} → {flight['destination']}",
                "dates": dates,
                "price": outcome.price,
                "currency": outcome.currency,
                "url": outcome.booking_url,
            })

    # Stays are evaluated here, not fetched here: the 05:30 stay_check run owns
    # the requests. If it failed, this reports on stored quotes rather than
    # quietly presenting yesterday's prices as today's.
    stay_pending: list[dict] = []
    try:
        stay_pending = stay_check.pending_alerts()
    except Exception as exc:  # noqa: BLE001
        print(f"  [住宿] 提醒評估失敗，本次日報只含機票: {exc}")

    try:
        pending.extend(watches.pending_alerts())
    except Exception as exc:  # preserve the rest of the digest if watch evaluation fails
        print(f"  [彈性追蹤] 提醒評估失敗: {exc}")
    _send_digest(pending, stay_pending)

    guardian_summary: dict = {"checked_trips": 0, "notified": 0}
    try:
        guardian_summary = guardian.run_checks(notify_user=True)
    except Exception as exc:  # noqa: BLE001
        print(f"  [出遊護航] 檢查失敗，略過: {exc}")

    flight_status_summary: dict = {"checked": 0, "results": []}
    try:
        with usage.attribute("daily_check"):
            flight_status_summary = flight_status.check_upcoming()
    except Exception as exc:  # noqa: BLE001
        print(f"  [航班動態] 檢查失敗，略過: {exc}")

    outcome_status = "ok" if failed == 0 else ("failed" if ok == 0 else "partial")
    run_status.record_run(
        "daily_check", outcome_status, started,
        ok_count=ok, skipped_count=skipped, failed_count=failed,
        rate_limited_count=rate_limited, failures=failures,
        meta={"archived": archived, "alerts": len(pending),
              "stay_alerts": len(stay_pending),
              "guardian_checked": guardian_summary.get("checked_trips", 0),
              "guardian_notified": guardian_summary.get("notified", 0),
              "flight_status_checked": flight_status_summary.get("checked", 0)},
    )

    print(
        f"\n完成：✓ {ok}  — {skipped} 查無結果  ✗ {failed} 失敗"
        f"  📦 {archived} 已封存  📨 {len(pending)} 則機票提醒"
        f"  🏨 {len(stay_pending)} 則住宿提醒"
    )
    if failed:
        print("  失敗項目可在系統狀態頁一鍵重跑。")
    return {"ok": ok, "skipped": skipped, "failed": failed, "alerts": len(pending),
            "stay_alerts": len(stay_pending), "guardian": guardian_summary,
            "flight_status": flight_status_summary}


if __name__ == "__main__":
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] FlightClaw 每日價格刷新")
    run()
