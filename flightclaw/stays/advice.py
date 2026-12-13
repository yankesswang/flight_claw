"""Buy/hold advice for a stay — where hotels stop resembling flights.

A flight's BUY_NOW is terminal: you buy, you are locked in, so the score has to
be confident before it speaks. Most hotels can be cancelled free until N days
out, which inverts the optimal play. The right move is usually 「先訂起來鎖住
上限」 — book, keep watching, rebook if it drops, decide for real at the
deadline. That is not "buy now" with a softer word; it is a different action,
and it needs its own vocabulary:

    HOLD        refundable, price is reasonable → lock a ceiling, keep watching
    REBOOK      you booked, it is now materially cheaper, deadline not passed
    FINAL_CALL  free cancellation expires within a few days — decide
    BOOK_NOW    non-refundable but genuinely low; the flight-style call
    WAIT        nothing worth doing

REBOOK is the reason this feature earns its keep, and it is the only branch
that depends on user input (`stay_bookings`). FINAL_CALL is the only alert in
the whole app that ignores 「每天最多 N 則」, because it has a hard expiry —
tomorrow's digest is not a substitute for one that missed the deadline.

Three ways this deliberately differs from advice.py:

  1. Nothing is compared across differing booking terms. `store.can_compare`
     gates every comparison; a tax-exclusive non-refundable rate is not a
     cheaper version of your refundable one.
  2. The seasonal baseline is the *city band*, not the property's own average,
     because otherwise every hotel is a new high in cherry-blossom week.
  3. LOW confidence suppresses notification rather than downgrading it. Hotel
     price series are noisier (promo windows, room-type substitution, platform
     switches) and a false 「可改訂」 makes the user cancel a good booking.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from statistics import median
from zoneinfo import ZoneInfo

try:
    from .. import cities
except ImportError:  # package loaded as top-level `stays`, parent on sys.path
    import cities

from . import store

try:
    from .. import settings
except ImportError:  # package loaded as top-level `stays`, parent on sys.path
    import settings

HOLD = "HOLD"
REBOOK = "REBOOK"
FINAL_CALL = "FINAL_CALL"
BOOK_NOW = "BOOK_NOW"
WAIT = "WAIT"

ACTION_LABELS = {
    HOLD: "先訂起來",
    REBOOK: "可改訂",
    FINAL_CALL: "取消期限將至",
    BOOK_NOW: "現在訂",
    WAIT: "再等等",
}

# Ordered by "how much this needs you to do something today". Used both for
# sorting cards and for deciding whether a repeat alert has escalated.
ACTION_RANK = {WAIT: 0, HOLD: 1, BOOK_NOW: 2, REBOOK: 3, FINAL_CALL: 4}

CAVEAT = ("住宿價格會隨房型、平台與取消條件變動，這裡只比較條件相同的報價；"
          "實際可訂價格以訂房頁面為準。")


def _today() -> date:
    """The date the user is living in, not UTC.

    Counting 「免費取消剩 N 天」 in UTC is wrong for half the world for part of
    every day: at 02:00 in Taipei the UTC date is still yesterday, so a
    deadline one day away renders as two — and FINAL_CALL is the one alert
    whose whole value is arriving before an expiry. notify.sent_today made the
    same call, for the same reason.
    """
    return datetime.now().astimezone().date()


def _city_today(city_code: str | None) -> date | None:
    """Local date where the hotel is, when the city's zone is known."""
    if not city_code:
        return None
    zone = cities.tz_of(city_code)
    if not zone:
        return None
    try:
        return datetime.now(ZoneInfo(zone)).date()
    except Exception:  # noqa: BLE001 - an unknown zone must not break advice
        return None


def _days_until(value: str | None, today: date | None = None,
                city_code: str | None = None) -> int | None:
    """Days remaining, never overstated.

    When `today` is explicitly injected (e.g. deterministic evaluation/tests),
    use that clock exclusively rather than mixing it with real wall-clock
    `_city_today()`. Otherwise take the smaller of local today and property-city
    today so a deadline prompt can arrive a day early but never a day late.
    """
    if not value:
        return None
    try:
        target = date.fromisoformat(value[:10])
    except ValueError:
        return None
    if today is not None:
        return (target - today).days
    counts = [(target - _today()).days]
    there = _city_today(city_code)
    if there is not None:
        counts.append((target - there).days)
    return min(counts)


def _confidence(samples: int) -> str:
    if samples >= 10:
        return "HIGH"
    if samples >= 4:
        return "MEDIUM"
    return "LOW"


def _band_position(price: float | None, band: dict | None) -> tuple[str | None, float | None]:
    """Where today's price sits in the city band, and how far below the median."""
    if not price or not band or not band.get("usable") or not band.get("p50"):
        return None, None
    p25, p50, p75 = band.get("p25"), band.get("p50"), band.get("p75")
    delta = round((p50 - price) / p50 * 100, 1)
    if p25 is not None and price <= p25:
        return "cheap", delta
    if price <= p50:
        return "below_median", delta
    if p75 is not None and price <= p75:
        return "above_median", delta
    return "expensive", delta


def build_stay_advice(track: dict, latest: dict | None, history: list[dict],
                      band: dict | None = None, booking: dict | None = None,
                      seasonal: list[dict] | None = None,
                      today: date | None = None) -> dict:
    """Everything the drawer, the digest and the alert evaluator need.

    `history` must already be term-filtered (store.comparable_history) — this
    function trusts it and does not re-check, so a caller that passes raw
    history gets exactly the mixed-product comparison this design forbids.
    """
    today = today or _today()
    nights = track.get("nights") or store.nights_between(track["checkin"], track["checkout"])
    rooms = track.get("rooms") or 1
    city = track.get("city_code")
    days_to_checkin = _days_until(track.get("checkin"), today, city)

    prices = [row["price_twd"] or row["price"] for row in history
              if (row.get("price_twd") or row.get("price"))]
    current = (latest or {}).get("price_twd") or (latest or {}).get("price")
    samples = len(prices)
    confidence = _confidence(samples)

    low = min(prices) if prices else None
    high = max(prices) if prices else None
    mid = median(prices) if prices else None
    prev = prices[-2] if len(prices) >= 2 else None
    drop_pct = round((prev - current) / prev * 100, 1) if prev and current and prev > 0 else None

    day_bucket = store.classify_day_bucket(city, track.get("checkin"), nights)
    position, vs_median = _band_position(current, band)
    seasonal_note = _seasonal_note(current, seasonal, day_bucket=day_bucket, city_code=city)

    deadline = (booking or {}).get("free_cancel_until") or (latest or {}).get("free_cancel_until")
    days_to_deadline = _days_until(deadline, today, city)
    booked_price = (booking or {}).get("booked_twd") or (booking or {}).get("booked_price")

    action, reasons, savings = _decide(
        track=track, latest=latest, booking=booking, current=current,
        booked_price=booked_price, band=band, position=position,
        days_to_deadline=days_to_deadline, low=low, nights=nights, rooms=rooms,
    )

    return {
        "action": action,
        "action_label": ACTION_LABELS[action],
        "rank": ACTION_RANK[action],
        "confidence": confidence,
        "days_to_checkin": days_to_checkin,
        "days_to_deadline": days_to_deadline,
        "free_cancel_until": deadline,
        "savings_twd": savings,
        "reasons": reasons,
        "summary": _summary(action, current, booked_price, savings, vs_median,
                            days_to_deadline, seasonal_note, nights, rooms),
        "stats": {
            "samples": samples,
            "current": current,
            "min": low,
            "max": high,
            "median": mid,
            "prev": prev,
            "drop_pct": drop_pct,
            "band_position": position,
            "vs_band_median_pct": vs_median,
            "nights": nights,
            "rooms": rooms,
            "total_twd": round(current * nights * rooms) if current else None,
        },
        "band": band,
        "day_bucket": day_bucket,
        "booking": booking,
        "caveat": CAVEAT,
        "is_demo": bool((latest or {}).get("is_demo")),
    }


def _seasonal_note(current: float | None, seasonal: list[dict] | None,
                   *, day_bucket: str | None = None,
                   city_code: str | None = None) -> str | None:
    """How this week compares with the city's own recent level in the same day_bucket.

    Separates `weekday` from `weekend_event` (Fri/Sat + festival/event surges)
    so a Saturday or cherry-blossom rate is benchmarked against weekend/event
    baselines rather than mixed into Tuesday medians.
    """
    if not current or not seasonal:
        return None
    usable_rows = [row for row in seasonal if row.get("usable") and row.get("p50")]
    if day_bucket in (store.WEEKDAY_BUCKET, store.WEEKEND_EVENT_BUCKET):
        bucket_rows = []
        for row in usable_rows:
            row_bucket = row.get("day_bucket")
            if row_bucket not in (store.WEEKDAY_BUCKET, store.WEEKEND_EVENT_BUCKET):
                row_bucket = store.resolve_day_bucket(
                    row_bucket,
                    row.get("city_code") or city_code,
                    row.get("checkin"),
                    row.get("nights") or 1,
                )
            if row_bucket == day_bucket:
                bucket_rows.append(row)
        if len(bucket_rows) >= 3:
            usable_rows = bucket_rows

    medians = [row["p50"] for row in usable_rows]
    if len(medians) < 3:
        return None
    baseline = median(medians)
    if not baseline:
        return None
    delta = (current - baseline) / baseline * 100
    if delta <= -12:
        return f"比這座城市近期水準低 {abs(delta):.0f}%"
    if delta >= 15:
        return f"比這座城市近期水準高 {delta:.0f}%"
    return None


def _decide(track, latest, booking, current, booked_price, band, position,
            days_to_deadline, low, nights, rooms) -> tuple[str, list[str], int | None]:
    reasons: list[str] = []
    target = track.get("target_nightly")
    refundable = bool((latest or {}).get("free_cancel_until") or (latest or {}).get("refundable"))

    if booking:
        # Comparisons only run between matching terms — a cheaper rate that is
        # non-refundable is not cheaper, it is a different product, and acting
        # on it costs the user the flexibility they paid for.
        comparable = store.can_compare(latest, {
            "tax_included": booking.get("tax_included"),
            "refundable": True,
            "breakfast": booking.get("breakfast"),
        }) if latest else False
        threshold = settings.stay_rebook_threshold_pct()
        if (comparable and current and booked_price
                and current <= booked_price * (1 - threshold / 100)
                and (days_to_deadline is None or days_to_deadline > 0)):
            savings = round((booked_price - current) * nights * rooms)
            reasons.append(f"現價比你訂的低 {(booked_price - current) / booked_price * 100:.0f}%")
            if days_to_deadline is not None:
                reasons.append(f"免費取消還有 {days_to_deadline} 天，改訂沒有成本")
            return REBOOK, reasons, savings
        if days_to_deadline is not None and 0 <= days_to_deadline <= settings.stay_final_call_days():
            reasons.append(f"免費取消只剩 {days_to_deadline} 天，過了就不能反悔")
            if current and booked_price and current > booked_price:
                reasons.append("目前市價比你訂的高，留著是對的")
            return FINAL_CALL, reasons, None
        if not comparable and latest and current:
            reasons.append("目前抓到的報價條件和你訂的不同，不列入比較")
        reasons.append("已訂，持續追蹤中")
        return HOLD, reasons, None

    if target and current and current <= target:
        reasons.append(f"低於你設定的每晚目標 NT${round(target):,}")
        return (HOLD if refundable else BOOK_NOW), reasons, None

    if refundable and position in ("cheap", "below_median"):
        reasons.append("可免費取消，先訂起來就等於鎖住上限")
        if position == "cheap":
            reasons.append("目前落在同區同級距最便宜的四分之一")
        return HOLD, reasons, None

    if not refundable and position == "cheap":
        reasons.append("不可退，但價格已在同區最低的四分之一")
        return BOOK_NOW, reasons, None

    if position == "expensive":
        reasons.append("目前落在同區最貴的四分之一")
    elif position is None:
        reasons.append("樣本不足，還畫不出這幾天的價格帶")
    if low and current and current <= low:
        reasons.append("是觀測以來的最低價")
    if not reasons:
        reasons.append("沒有明顯的行動理由")
    return WAIT, reasons, None


def _summary(action, current, booked_price, savings, vs_median, days_to_deadline,
             seasonal_note, nights, rooms) -> str:
    price = f"NT${round(current):,}/晚" if current else "尚無報價"
    total = f"（{nights} 晚共 NT${round(current * nights * rooms):,}）" if current else ""
    if action == REBOOK and savings:
        return (f"現價 {price}，比你訂的 NT${round(booked_price):,} 低，"
                f"改訂可省 NT${savings:,}。")
    if action == FINAL_CALL:
        return (f"免費取消剩 {days_to_deadline} 天，現價 {price}"
                f"{'，你訂的是 NT$%s' % f'{round(booked_price):,}' if booked_price else ''}。")
    bits = [f"現價 {price}{total}"]
    if vs_median is not None and vs_median > 0:
        bits.append(f"低於同區中位 {vs_median:.0f}%")
    if seasonal_note:
        bits.append(seasonal_note)
    if action == HOLD:
        bits.append("可免費取消，建議先訂起來")
    elif action == BOOK_NOW:
        bits.append("不可退但價位夠低")
    elif action == WAIT:
        bits.append("暫時沒有行動理由")
    return "，".join(bits) + "。"


# ---------- notification decision ----------

def evaluate_alert(track: dict, advice: dict, rule: dict, latest: dict | None,
                   sent_today: int = 0, last_alert=None) -> dict:
    """Whether this stay earns a notification right now, and why (or why not).

    Mirrors alerts.evaluate for flights, with two stay-specific departures:
    FINAL_CALL ignores max_per_day (a hard deadline cannot wait for tomorrow's
    quota), and LOW confidence stays silent entirely.
    """
    if rule.get("paused") or track.get("paused"):
        return {"fire": False, "reason": "此追蹤的通知已暫停"}

    days_to_checkin = advice.get("days_to_checkin")
    if rule.get("auto_archive") and days_to_checkin is not None and days_to_checkin < 0:
        return {"fire": False, "reason": "入住日已過，已自動封存"}

    action = advice["action"]
    price = (latest or {}).get("price_twd") or (latest or {}).get("price")

    if action == FINAL_CALL and rule.get("on_cancel_deadline"):
        # The one alert that is not rate limited. Everything else can wait a
        # day; this one expires.
        return {"fire": True, "tier": ACTION_RANK[FINAL_CALL], "tag": "⏳取消期限",
                "reason": "免費取消期限將至", "price": price, "bypass_cap": True}

    if advice.get("confidence") == "LOW" and action != REBOOK:
        return {"fire": False, "reason": "樣本不足（住宿價格雜訊高），暫不通知"}

    cap = rule.get("max_per_day", 1)
    if cap and sent_today >= cap:
        return {"fire": False, "reason": f"今日已發送 {sent_today}/{cap} 則，達上限"}

    matched = None
    if action == REBOOK and rule.get("on_rebook"):
        savings = advice.get("savings_twd") or 0
        matched = {"tier": ACTION_RANK[REBOOK], "tag": f"📉可改訂省{savings:,}",
                   "reason": "現價低於你訂的價格且仍可免費取消"}
    elif rule.get("on_target") and track.get("target_nightly") and price \
            and price <= track["target_nightly"]:
        matched = {"tier": ACTION_RANK[BOOK_NOW], "tag": "🎯達標",
                   "reason": "低於你設定的每晚目標價"}
    elif rule.get("on_new_low") and advice["stats"].get("min") is not None and price \
            and price <= advice["stats"]["min"]:
        matched = {"tier": ACTION_RANK[HOLD], "tag": "🆕新低",
                   "reason": "刷新觀測期間最低價"}
    else:
        drop = rule.get("on_drop_pct")
        actual = advice["stats"].get("drop_pct")
        if drop and actual and actual >= drop:
            matched = {"tier": ACTION_RANK[HOLD], "tag": f"📉跌{actual:.0f}%",
                       "reason": f"單次下降 {actual:.1f}%，超過 {drop:.0f}% 門檻"}

    if matched is None:
        return {"fire": False, "reason": "沒有符合的通知條件"}

    return _suppress_repeat({**matched, "fire": True, "price": price}, last_alert)


def _suppress_repeat(decision: dict, last_alert) -> dict:
    """Same news, no better price → stay quiet. Same rule as the flight side.

    A stay sitting below target for a week satisfies the condition every day,
    and firing daily is how a channel gets ignored — which costs the one alert
    that mattered.
    """
    if last_alert is None:
        return decision
    prev_tier = getattr(last_alert, "tier", 0) or 0
    prev_price = getattr(last_alert, "price", None)
    price = decision.get("price")
    if decision["tier"] > prev_tier:
        return decision
    if prev_price is not None and price is not None and price < prev_price:
        decision = dict(decision)
        decision["tag"] += "・再低"
        decision["reason"] += "，且低於上次通知的價格"
        return decision
    return {"fire": False, "reason": "與上次通知相同且沒有更低，本次不重複通知"}
