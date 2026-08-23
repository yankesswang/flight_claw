#!/usr/bin/env python3
"""
Standalone daily price checker — runs independently of the FastAPI server.
Reads tracked flights from DB, fetches latest prices, and saves history back.
Sends Telegram alerts when BUY_NOW, price drops ≥ threshold, or target reached.

Usage:
    python3 scripts/daily_check.py
"""

import os
import sys
import json
import urllib.request
from datetime import datetime, timezone

# Resolve paths
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLIGHTCLAW = os.path.join(ROOT, "flightclaw")
SCRIPTS    = os.path.join(FLIGHTCLAW, "scripts")
sys.path.insert(0, FLIGHTCLAW)
sys.path.insert(0, SCRIPTS)

from airports import label as _airport_label
from database import PriceHistory, TrackedFlight, get_session, init_db
from advice import build_price_advice
from helpers import build_filters
from search_utils import cheapest_offer, offer_total, search_with_currency

from env_config import load_env


# ---------- .env ----------

# Shared loader: Arthur_App/.env then flight_claw/.env, real env vars win.
# Previously duplicated here; the scan and API paths need the same values now
# that proxy/fetcher settings live in .env too.
load_env()


# ---------- Telegram helpers ----------

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("ADMIN_ID", "")

_DROP_THRESHOLD_PCT = 8.0   # flag when price drops ≥ this %
_MAX_ALERTS = 5             # cap on flagged flights per digest

# Alert priority tiers (higher = more actionable, shown first)
_TIER_TARGET = 3            # 🎯 hit target price
_TIER_BUY    = 2           # 🔥 BUY_NOW signal
_TIER_DROP   = 1           # 📉 big day-over-day drop

# Persisted "last alerted" state, so the same BUY_NOW / target flight doesn't
# scream every single day. Keyed by flight_id -> {"tier": int, "price": float}.
_STATE_PATH = os.path.join(FLIGHTCLAW, "data", "alert_state.json")


def _load_alert_state() -> dict:
    try:
        with open(_STATE_PATH) as f:
            return json.load(f)
    except Exception:
        return {}


def _save_alert_state(state: dict):
    try:
        os.makedirs(os.path.dirname(_STATE_PATH), exist_ok=True)
        with open(_STATE_PATH, "w") as f:
            json.dump(state, f)
    except Exception as e:
        print(f"  [state] 儲存提醒狀態失敗: {e}")


def _valid_price(price) -> bool:
    return price is not None and price > 0


def _tg_send(text: str) -> bool:
    """Send a Telegram message. Returns True on success."""
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = json.dumps({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }).encode()
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status == 200
    except Exception as e:
        print(f"  [Telegram] 發送失敗: {e}")
        return False


def _short_date(d: str | None) -> str:
    """'2026-12-19' -> '12/19'."""
    return d[5:].replace("-", "/") if d else ""


def _evaluate_alert(flight_id: str, price: float, prev_price: float | None,
                    advice: dict, target_price: float | None,
                    state: dict) -> tuple[int, str] | None:
    """Decide if this flight warrants an alert *today*.

    Returns (tier, tag) for a genuinely new/actionable event, or None.
    Uses persisted state so a flight that's been BUY_NOW / below-target for
    days doesn't re-fire every run — it only speaks up on first crossing or
    when it makes a fresh new low below the last alerted price.
    """
    action = advice.get("action", "WAIT")
    score = advice.get("score", 0)

    # Pick the single most important reason (highest tier wins).
    tier, tag = 0, ""
    if target_price and price <= target_price:
        tier, tag = _TIER_TARGET, "🎯達標"
    elif action == "BUY_NOW":
        tier, tag = _TIER_BUY, f"🔥可買{score}"
    elif prev_price and prev_price > 0:
        drop_pct = ((prev_price - price) / prev_price) * 100
        if drop_pct >= _DROP_THRESHOLD_PCT:
            tier, tag = _TIER_DROP, f"📉跌{drop_pct:.0f}%"

    if tier == 0:
        return None

    prev = state.get(flight_id) or {}
    prev_tier = prev.get("tier", 0)
    prev_price_alerted = prev.get("price")
    new_low = prev_price_alerted is not None and price < prev_price_alerted

    # Suppress repeats: same-or-lower tier already alerted, and not a new low.
    if tier <= prev_tier and not new_low:
        return None
    if new_low and tier <= prev_tier:
        tag += "・再低"

    state[flight_id] = {"tier": tier, "price": price}
    return tier, tag


def _send_digest(alerts: list[dict]):
    """Send one terse, priority-sorted digest. Silent when nothing's new."""
    if not alerts:
        return  # quiet days stay quiet — no noise to train you into ignoring it

    alerts.sort(key=lambda a: a["tier"], reverse=True)
    lines = [f"✈️ <b>FlightClaw</b> {datetime.now().strftime('%m/%d')} ｜ {len(alerts)} 則"]
    for a in alerts[:_MAX_ALERTS]:
        orig, dest = a["route"].split(" → ")
        route = f"{_airport_label(orig)}→{_airport_label(dest)}"
        lines.append(
            f'{a["tag"]} <b>{route}</b> {a["dates"]} '
            f'{a["price"]:,.0f}{a["currency"]} '
            f'<a href="{a["url"]}">訂</a>'
        )
    if len(alerts) > _MAX_ALERTS:
        lines.append(f"…另 {len(alerts) - _MAX_ALERTS} 則（詳見 check.log）")

    _tg_send("\n".join(lines))


# ---------- Booking URL ----------

def booking_url(origin: str, destination: str, date: str, return_date: str | None, currency: str | None):
    cur = (currency or "TWD").upper()
    if return_date:
        flt = f"{origin}.{destination}.{date}*{destination}.{origin}.{return_date}"
    else:
        flt = f"{origin}.{destination}.{date}"
    return f"https://www.google.com/travel/flights?hl=zh-TW&curr={cur}#flt={flt}"


# ---------- Main ----------

def run():
    init_db()

    with get_session() as session:
        # Only check manually-tracked flights. The thousands of "-OW" rows are
        # full-year scan data owned by scan_fullyear.py (03:00); re-querying them
        # here every day at 09:00 multiplied request volume ~17x and was the main
        # driver of Google Flights HTTP 429 rate-limiting.
        flights = (
            session.query(TrackedFlight)
            .filter(~TrackedFlight.id.like("%-OW"))
            .all()
        )

    if not flights:
        print("No flights tracked.")
        return

    now = datetime.now(timezone.utc)
    state = _load_alert_state()
    ok = 0
    skipped = 0
    errors = 0
    alerts: list[dict] = []

    for flight in flights:
        route = f"{flight.origin} → {flight.destination} ({flight.date})"
        try:
            filters = build_filters(
                flight.origin, flight.destination,
                flight.date, flight.return_date,
                str(flight.cabin), str(flight.stops),
            )
            results, currency = search_with_currency(filters, top_n=1)
        except Exception as e:
            print(f"  ✗ {route}: {e}")
            errors += 1
            continue

        if not results:
            print(f"  — {route}: 查無結果（票尚未開賣）")
            skipped += 1
            continue

        result, _token = cheapest_offer(results)
        if result is None:
            print(f"  — {route}: 查無有效價格，略過寫入")
            skipped += 1
            continue
        outbound = result[0] if isinstance(result, tuple) else result
        price = offer_total(result)
        airline = outbound.legs[0].airline.name if outbound.legs else None
        if not _valid_price(price):
            print(f"  — {route}: 無效價格（{price}），略過寫入")
            skipped += 1
            continue
        url = booking_url(flight.origin, flight.destination, flight.date, flight.return_date, currency)

        # Grab previous price before writing
        with get_session() as session:
            prev_histories = (
                session.query(PriceHistory)
                .filter(PriceHistory.flight_id == flight.id, PriceHistory.best_price.isnot(None))
                .order_by(PriceHistory.timestamp.desc())
                .limit(1)
                .all()
            )
            prev_price = prev_histories[0].best_price if prev_histories else None

        with get_session() as session:
            history_row = PriceHistory(
                flight_id=flight.id,
                timestamp=now,
                best_price=price,
                airline=airline,
                booking_url=url,
            )
            session.add(history_row)
            tracked = session.get(TrackedFlight, flight.id)
            if tracked:
                tracked.currency = currency
                tracked.price_history.append(history_row)
                advice = build_price_advice(tracked.date, tracked.target_price, tracked.price_history, now=now)
            else:
                advice = {"action": "WAIT", "score": 0, "reasons": []}
            session.commit()

        print(
            f"  ✓ {route}: {price:,.0f} {currency} ({airline})"
            f" | 建議: {advice['action']} ({advice['score']})"
        )
        ok += 1

        # Collect alerts (deduped against persisted state; no per-flight sends)
        evaluated = _evaluate_alert(flight.id, price, prev_price, advice, flight.target_price, state)
        if evaluated:
            tier, tag = evaluated
            dates = _short_date(flight.date)
            if flight.return_date:
                dates += f"-{_short_date(flight.return_date)}"
            alerts.append({
                "tier": tier,
                "tag": tag,
                "route": f"{flight.origin} → {flight.destination}",
                "dates": dates,
                "price": price,
                "currency": currency,
                "url": url,
            })

    # One terse, priority-sorted digest at the end (silent if nothing new)
    _send_digest(alerts)
    _save_alert_state(state)
    print(f"\n完成：✓ {ok}  — {skipped} 查無結果  ✗ {errors} 錯誤  📨 {len(alerts)} 則提醒（已彙整發送）")


if __name__ == "__main__":
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] FlightClaw 每日價格刷新")
    run()
