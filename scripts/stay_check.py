#!/usr/bin/env python3
"""Nightly stay refresh, and the stay half of the daily digest.

Split into two jobs on purpose, because they are two different costs:

    05:30  stay_check.py            fetches — the expensive, rate-limited part
    09:00  daily_check.py           evaluates and sends the single digest

Fetching runs after the flight scan (04:30) rather than alongside it: both use
the same home IP, and a stay scan that competes with the fare scan makes the
fare scan look soft-blocked. Evaluation runs inside daily_check because the
digest must stay **one message** — a second Telegram push labelled 「住宿」 is
how a channel goes from useful to ignored.

Alerts here therefore read stored quotes and never fetch. If the 05:30 run
failed, the digest says so instead of silently reporting yesterday's prices as
today's.
"""

import argparse
import os
import sys
from datetime import date, datetime, timedelta, timezone

# Same resolution order as daily_check.py: flightclaw/ then flightclaw/scripts/,
# so `import notify` finds the app module and its own `import env_config` works.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLIGHTCLAW = os.path.join(ROOT, "flightclaw")
sys.path.insert(0, FLIGHTCLAW)
sys.path.insert(0, os.path.join(FLIGHTCLAW, "scripts"))

import guardian  # noqa: E402
import notify  # noqa: E402
import status as run_status  # noqa: E402
import trips  # noqa: E402
from database import init_db  # noqa: E402
from env_config import load_env  # noqa: E402
from stays import advice as stay_advice  # noqa: E402
from stays import opportunities, providers, scan, store  # noqa: E402

load_env()

# The digest shows at most this many stays. See daily_check._send_digest for
# why it is an allocation and not a second cap: a night where five fares fire
# must not push a free-cancellation deadline off the bottom of the message.
MAX_STAY_ALERTS = 2


def check_rebooking_guardian(*, within_days: int = 90, notify_user: bool = True) -> dict:
    """Evaluate stay rebooking opportunities for upcoming trips via `guardian`."""
    today = date.today()
    cutoff = (today + timedelta(days=max(1, int(within_days)))).isoformat()
    today_iso = today.isoformat()
    checked = 0
    suggestions = 0
    notified = 0
    for trip in trips.listing(include_past=False):
        dep = trip.get("depart_date") or ""
        ret = trip.get("return_date") or dep
        if not dep or dep > cutoff or ret < today_iso:
            continue
        checked += 1
        found = guardian._check_stay_rebook(trip)
        suggestions += len(found)
        if notify_user and found:
            notified += guardian._notify_new_suggestions(trip, found)
        for s in found:
            s.pop("_is_new", None)
    return {"checked_trips": checked, "suggestions": suggestions, "notified": notified}


def run_scan(budget: int | None = None) -> dict:
    """Fetch today's due cells. Records a JobRun so the status page can see it."""
    init_db()
    started = datetime.now(timezone.utc)
    if not providers.enabled():
        print("尚未設定任何住宿來源（FLIGHTCLAW_STAY_PROVIDERS / 憑證），略過。")
        rebook_summary = {"checked_trips": 0, "suggestions": 0, "notified": 0}
        try:
            rebook_summary = check_rebooking_guardian(notify_user=True)
        except Exception as exc:  # noqa: BLE001
            print(f"  [住宿護航] 檢查失敗: {exc}")
        run_status.record_run("stay_scan", "ok", started,
                              meta={"skipped": "no provider configured",
                                    "rebook_guardian": rebook_summary})
        return {"ok": 0, "failed": 0, "empty": 0, "rebook_guardian": rebook_summary}

    def progress(index, total, label):
        print(f"  [{index}/{total}] {label}")

    result = scan.run(budget=budget, progress=progress)
    rebook_summary = {"checked_trips": 0, "suggestions": 0, "notified": 0}
    try:
        rebook_summary = check_rebooking_guardian(notify_user=True)
    except Exception as exc:  # noqa: BLE001
        print(f"  [住宿護航] 檢查失敗: {exc}")
    status = "ok" if result["failed"] == 0 else ("failed" if result["ok"] == 0 else "partial")
    run_status.record_run(
        "stay_scan", status, started,
        ok_count=result["ok"], skipped_count=result["empty"],
        failed_count=result["failed"], failures=result["failures"],
        meta={"budget": result["budget"], "due_total": result["due_total"],
              "skipped_for_budget": len(result["skipped_for_budget"]),
              "day_bucket_enabled": True,
              "rebook_guardian": rebook_summary},
    )
    print(f"\n完成：✓ {result['ok']}  — {result['empty']} 查無房價  ✗ {result['failed']} 失敗")
    if result["skipped_for_budget"]:
        # Said out loud, never silently. A short run that just shows fewer
        # prices is indistinguishable from a source that has stopped answering.
        print(f"  ⚠ 今日預算 {result['budget']} 用完，{len(result['skipped_for_budget'])} 個格子排到明天")
    result["rebook_guardian"] = rebook_summary
    return result


def pending_alerts() -> list[dict]:
    """Stay items for today's digest. Reads stored quotes; never fetches."""
    pending: list[dict] = []
    for track in store.list_tracks(kind="property"):
        if track["paused"]:
            continue
        advice = opportunities.advice_for(track)
        if advice is None:
            continue
        latest = store.latest_quote(track["property_id"], track["checkin"],
                                    track["nights"], track["adults"])
        rule = store.get_rule(track["id"])
        decision = stay_advice.evaluate_alert(
            track, advice, rule, latest,
            sent_today=notify.sent_today(track["id"]),
            last_alert=notify.last_alert(track["id"]),
        )
        if not decision.get("fire"):
            continue
        prop = store.get_property(track["property_id"]) or {}
        day_bucket = store.resolve_day_bucket(
            latest.get("day_bucket") if latest else None,
            track["city_code"], track["checkin"], track["nights"],
        )
        pending.append({
            "kind": "stay",
            "subject_id": track["id"],
            "tier": decision["tier"],
            "tag": decision["tag"],
            "bypass_cap": decision.get("bypass_cap", False),
            "day_bucket": day_bucket,
            "name": prop.get("name") or track["city_name"],
            "where": " ".join(x for x in [track["city_name"], track.get("area_name")] if x),
            "checkin": track["checkin"],
            "checkout": track["checkout"],
            "nights": track["nights"],
            "adults": track["adults"],
            "rooms": track["rooms"],
            "price": decision.get("price"),
            "booked_price": (advice.get("booking") or {}).get("booked_twd")
            or (advice.get("booking") or {}).get("booked_price"),
            "savings": advice.get("savings_twd"),
            "days_to_deadline": advice.get("days_to_deadline"),
            "free_cancel_until": advice.get("free_cancel_until"),
            "url": prop.get("deep_link"),
            "action": advice["action"],
            "is_demo": advice.get("is_demo"),
        })
    # Deadline first, then biggest saving — the same order 今日機會 uses.
    pending.sort(key=lambda item: (-item["tier"], -(item["savings"] or 0)))
    return pending


def format_lines(items: list[dict], limit: int = MAX_STAY_ALERTS) -> list[str]:
    """The 🏨 section of the digest. Empty list when there is nothing to say."""
    if not items:
        return []
    lines = ["", "🏨 <b>住宿</b>"]
    for item in items[:limit]:
        head = f'{item["tag"]} <b>{item["name"]}</b>'
        if item.get("is_demo"):
            head += " ⚠示範資料"
        lines.append(head)
        stay = (f'{item["checkin"][5:].replace("-", "/")}–'
                f'{item["checkout"][5:].replace("-", "/")}'
                f'（{item["nights"]}晚）· {item["adults"]}人{item["rooms"]}房')
        lines.append(f'  {item["where"]} ｜ {stay}')
        price = f'NT${item["price"]:,.0f}/晚' if item.get("price") else "無報價"
        if item.get("booked_price"):
            price += f'（你訂的 NT${item["booked_price"]:,.0f}）'
        lines.append(f"  {price}")
        if item.get("savings"):
            lines.append(f'  📉 可改訂省 NT${item["savings"]:,.0f}')
        if item.get("days_to_deadline") is not None and item.get("free_cancel_until"):
            lines.append(f'  ⏳ 免費取消到 {item["free_cancel_until"]}'
                         f'（剩 {item["days_to_deadline"]} 天）')
        if item.get("url"):
            lines.append(f'  <a href="{item["url"]}">看房價</a>')
    if len(items) > limit:
        lines.append(f"…另 {len(items) - limit} 則住宿提醒（詳見今日機會）")
    return lines


def purge_demo() -> dict:
    """Delete everything the `demo` provider produced.

    Demo prices exist so the feature can be reviewed before any API paperwork
    clears, but they look exactly like real ones in a database dump. Leaving
    them mixed into a year of real observations would poison the seasonal
    baseline and, worse, could reach a Telegram digest — so removing them has
    to be one command, not an archaeology exercise.
    """
    init_db()
    from database import (
        StayBooking, StayProperty, StayPropertyQuote, StayQuote, StayTrack,
        AlertLog, get_session,
    )
    with get_session() as session:
        property_ids = [
            pid for (pid,) in session.query(StayProperty.id)
            .filter(StayProperty.provider == "demo").all()
        ]
        track_ids = [
            tid for (tid,) in session.query(StayTrack.id)
            .filter(StayTrack.property_id.in_(property_ids)).all()
        ] if property_ids else []

        counts = {}
        if track_ids:
            counts["bookings"] = session.query(StayBooking).filter(
                StayBooking.stay_track_id.in_(track_ids)).delete(synchronize_session=False)
            counts["alerts"] = session.query(AlertLog).filter(
                AlertLog.kind == "stay", AlertLog.flight_id.in_(track_ids)
            ).delete(synchronize_session=False)
            counts["tracks"] = session.query(StayTrack).filter(
                StayTrack.id.in_(track_ids)).delete(synchronize_session=False)
        if property_ids:
            counts["quotes"] = session.query(StayPropertyQuote).filter(
                StayPropertyQuote.property_id.in_(property_ids)
            ).delete(synchronize_session=False)
            counts["properties"] = session.query(StayProperty).filter(
                StayProperty.id.in_(property_ids)).delete(synchronize_session=False)
        counts["bands"] = session.query(StayQuote).filter(
            StayQuote.provider == "demo").delete(synchronize_session=False)
        session.commit()
    return {k: v for k, v in counts.items() if v}


def main():
    parser = argparse.ArgumentParser(description="FlightClaw 住宿掃描")
    parser.add_argument("--budget", type=int, default=None,
                        help="今日最多查幾個格子（預設用 FLIGHTCLAW_STAY_DAILY_CALL_BUDGET）")
    parser.add_argument("--plan", action="store_true",
                        help="只印出今天會查什麼，不實際查")
    parser.add_argument("--alerts", action="store_true",
                        help="只評估提醒（不查價），印出會進日報的內容")
    parser.add_argument("--purge-demo", action="store_true",
                        help="刪掉所有 demo 來源產生的示範住宿資料")
    args = parser.parse_args()

    if args.purge_demo:
        removed = purge_demo()
        print("已清除示範資料：" + (
            "、".join(f"{k} {v} 筆" for k, v in removed.items()) if removed else "沒有可清的"))
        return

    if args.plan:
        init_db()
        planned = scan.plan(budget=args.budget)
        print(f"預算 {planned['budget']} ｜ 到期 {planned['due_total']} ｜ "
              f"排入 {len(planned['queue'])} ｜ 因預算略過 {len(planned['skipped_for_budget'])}")
        for cell in planned["queue"][:40]:
            print("  ·", cell.label())
        return

    if args.alerts:
        init_db()
        items = pending_alerts()
        print(f"{len(items)} 則住宿提醒")
        print("\n".join(format_lines(items)) or "（無）")
        return

    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] FlightClaw 住宿掃描")
    run_scan(args.budget)


if __name__ == "__main__":
    main()
