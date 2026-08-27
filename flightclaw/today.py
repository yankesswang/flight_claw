"""「今天有沒有值得買的票」 — the one question the homepage should answer.

The app opened on a feature menu: a world map, four view toggles, a search
form, an assistant. All useful, none of them the thing you actually came for.
Answering the question needs no new data — every ingredient is already in
price_history — only a ranking and an honest statement of how fresh the
numbers are.

Three signals, in priority order, because they are not equally actionable:

  1. 達到目標價 — you already decided this price is a buy. Nothing outranks it.
  2. 今日新低 — cheapest ever observed for this route, so there is no evidence
     of a better moment.
  3. 相比上次下降最多 — movement worth a look, but a fare 12% below yesterday
     can still be 30% above last month, so it ranks last.

Every card carries its own freshness, because a compelling number captured two
days ago during a failed scan is not a reason to act today.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

try:
    from . import alerts, fx, scan_ops, status
    from .advice import build_price_advice
    from .database import PriceHistory, TrackedFlight, get_session
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import alerts
    import fx
    import scan_ops
    import status
    from advice import build_price_advice
    from database import PriceHistory, TrackedFlight, get_session

TARGET = "target"
NEW_LOW = "new_low"
BIGGEST_DROP = "drop"

SIGNAL_RANK = {TARGET: 3, NEW_LOW: 2, BIGGEST_DROP: 1}
SIGNAL_LABELS = {
    TARGET: "達到目標價",
    NEW_LOW: "今日新低",
    BIGGEST_DROP: "跌幅最大",
}

# Beyond this a price is labelled 歷史快取 rather than presented as current.
FRESH_SECONDS = 26 * 3600          # covers a daily scan plus a few hours of slack
TODAY_SECONDS = 6 * 3600           # captured in this scan cycle

DEFAULT_LIMIT = 3


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value):
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def price_state(age_seconds: int | None) -> dict:
    """Which of the three price states this observation is in.

    The UI must never render 即時 / 今日 / 快取 the same way — conflating them is
    how a two-day-old figure gets mistaken for a live quote.
    """
    if age_seconds is None:
        return {"state": "unknown", "label": "無資料", "stale": True, "age_seconds": None}
    if age_seconds <= 600:
        return {"state": "live", "label": "即時價格", "stale": False, "age_seconds": age_seconds}
    if age_seconds <= TODAY_SECONDS:
        return {"state": "today", "label": "今日掃描", "stale": False, "age_seconds": age_seconds}
    if age_seconds <= FRESH_SECONDS:
        return {"state": "recent", "label": "近期掃描", "stale": False, "age_seconds": age_seconds}
    return {"state": "cached", "label": "歷史快取", "stale": True, "age_seconds": age_seconds}


def humanize_age(age_seconds: int | None) -> str:
    if age_seconds is None:
        return "無資料"
    if age_seconds < 90:
        return "剛剛"
    minutes = age_seconds // 60
    if minutes < 60:
        return f"{minutes} 分鐘前"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} 小時前"
    return f"{hours // 24} 天前"


def _twd(row: PriceHistory) -> int | None:
    """TWD for one observation, preferring the rate frozen at capture time."""
    if row.price_twd is not None:
        return round(row.price_twd)
    return fx.to_twd(row.best_price, row.currency or "TWD")


def _collect(session, limit_history: int = 60) -> list[dict]:
    """Every active tracked route with its recent observations, TWD-normalised."""
    flights = (
        session.query(TrackedFlight)
        .filter(~TrackedFlight.id.like("%-OW"))
        .all()
    )
    if not flights:
        return []

    today_str = datetime.now().strftime("%Y-%m-%d")
    out = []
    for flight in flights:
        rule = alerts.get_rule(flight.id)
        if rule.get("paused"):
            continue
        # A departed route is history, not an opportunity.
        if flight.date and flight.date < today_str:
            continue

        rows = (
            session.query(PriceHistory)
            .filter(
                PriceHistory.flight_id == flight.id,
                PriceHistory.best_price.isnot(None),
                PriceHistory.best_price > 0,
            )
            .order_by(PriceHistory.timestamp.desc())
            .limit(limit_history)
            .all()
        )
        if not rows:
            continue
        rows = list(reversed(rows))  # oldest → newest
        out.append({"flight": flight, "rows": rows, "rule": rule})
    return out


def _card(entry: dict, now: datetime) -> dict | None:
    flight = entry["flight"]
    rows = entry["rows"]
    latest = rows[-1]
    current = _twd(latest)
    if current is None or current <= 0:
        return None

    observed_at = _aware(latest.timestamp)
    age = int((now - observed_at).total_seconds()) if observed_at else None
    prices = [p for p in (_twd(row) for row in rows) if p]
    previous = prices[-2] if len(prices) >= 2 else None
    low = min(prices) if prices else None

    target = flight.target_price
    # target_price is stored in whatever currency the route carried when it was
    # set; comparing it to a TWD figure only works once it is converted too.
    target_twd = fx.to_twd(target, flight.currency or "TWD") if target else None

    drop_pct = None
    if previous and previous > 0:
        drop_pct = round((previous - current) / previous * 100, 1)

    signals = []
    if target_twd and current <= target_twd:
        signals.append(TARGET)
    if low is not None and current <= low and len(prices) >= 3:
        signals.append(NEW_LOW)
    if drop_pct is not None and drop_pct >= 3:
        signals.append(BIGGEST_DROP)
    if not signals:
        return None

    advice = build_price_advice(flight.date, target, rows, now=now)
    primary = max(signals, key=lambda s: SIGNAL_RANK[s])
    return {
        "flight_id": flight.id,
        "origin": flight.origin,
        "destination": flight.destination,
        "date": flight.date,
        "return_date": flight.return_date,
        "board": flight.board or "全年",
        "price": current,
        "currency": "TWD",
        "previous_price": previous,
        "drop_pct": drop_pct,
        "all_time_low": low,
        "target_price": target_twd,
        "airline": latest.airline,
        # Rows written before booking_url existed carry None; serving that
        # rendered 前往訂票 as href="null". A route/date search link always
        # works, so build one rather than offer a dead button.
        "booking_url": latest.booking_url or scan_ops.search_results_url(
            flight.origin, flight.destination, flight.date, flight.return_date,
            latest.currency or flight.currency,
        ),
        "observed_at": observed_at.isoformat() if observed_at else None,
        "age_seconds": age,
        "age_text": humanize_age(age),
        "freshness": price_state(age),
        "source": latest.source,
        "signals": signals,
        "signal": primary,
        "signal_label": SIGNAL_LABELS[primary],
        "action": advice["action"],
        "score": advice["score"],
        "confidence": advice["confidence"],
        "summary": advice["summary"],
        "evidence": advice["evidence"],
        "alert_rule": entry["rule"],
        "alert_summary": alerts.describe(entry["rule"]),
    }


def _sort_key(card: dict) -> tuple:
    """Most actionable first: signal tier, then score, then depth of the drop.

    Fresh beats stale at equal strength — a two-day-old new low is a weaker
    reason to act right now than today's.
    """
    return (
        SIGNAL_RANK.get(card["signal"], 0),
        0 if card["freshness"]["stale"] else 1,
        card["score"],
        card["drop_pct"] or 0,
    )


def opportunities(limit: int = DEFAULT_LIMIT) -> dict:
    """The homepage payload: what to look at today, and how much to trust it."""
    now = _now()
    with get_session() as session:
        entries = _collect(session)

    cards = [card for card in (_card(entry, now) for entry in entries) if card]
    cards.sort(key=_sort_key, reverse=True)

    freshness = status.data_freshness()
    last_check = status.last_run("daily_check")
    last_scan = status.last_run("rolling_scan")

    stale_cards = sum(1 for card in cards if card["freshness"]["stale"])
    return {
        "generated_at": now.isoformat(),
        "count": len(cards),
        "top": cards[:limit],
        "all": cards,
        "by_signal": {
            key: [card for card in cards if key in card["signals"]]
            for key in (TARGET, NEW_LOW, BIGGEST_DROP)
        },
        "data": {
            "newest_price_at": freshness["newest_price_at"],
            "age_seconds": freshness["age_seconds"],
            "age_text": humanize_age(freshness["age_seconds"]),
            "tracked_routes": freshness["tracked_routes"],
            "stale_cards": stale_cards,
        },
        "last_check": _run_summary(last_check, "每日追蹤刷新"),
        "last_scan": _run_summary(last_scan, "全年掃描"),
        # The honest headline. "沒有" is a real answer and is shown as one
        # rather than being padded out with the least-bad route on the list.
        "headline": _headline(cards, freshness),
    }


def _run_summary(run: dict | None, label: str) -> dict:
    if not run:
        return {"label": label, "status": "unknown", "text": f"{label}：尚無執行記錄", "complete": False}
    started = run.get("started_at")
    when = humanize_age(
        int((_now() - datetime.fromisoformat(started)).total_seconds())
    ) if started else "?"
    ok, failed, skipped = run["ok_count"], run["failed_count"], run["skipped_count"]
    complete = run["status"] == "ok" and failed == 0
    if complete:
        text = f"{label}：{when}完成，成功 {ok} 筆"
    elif failed:
        text = f"{label}：{when}執行，成功 {ok} 筆、失敗 {failed} 筆"
    else:
        text = f"{label}：{when}執行，成功 {ok} 筆、略過 {skipped} 筆"
    return {
        "label": label,
        "status": run["status"],
        "text": text,
        "complete": complete,
        "ok": ok,
        "failed": failed,
        "skipped": skipped,
        "started_at": started,
    }


def _headline(cards: list[dict], freshness: dict) -> dict:
    if not cards:
        age = freshness.get("age_seconds")
        return {
            "tone": "quiet",
            "title": "今天沒有值得出手的票",
            "detail": f"已追蹤 {freshness['tracked_routes']} 條路線，最新價格更新於{humanize_age(age)}。",
        }
    best = cards[0]
    route = f"{best['origin']} → {best['destination']}"
    # `route` is carried separately so the UI can substitute city names — this
    # module has no airport-name table and should not grow one just to render.
    codes = {"origin": best["origin"], "destination": best["destination"]}
    if best["signal"] == TARGET:
        return {
            "tone": "act",
            "title": f"{route} 已達目標價",
            "detail": f"NT${best['price']:,}（目標 NT${best['target_price']:,}）· {best['age_text']}更新",
            "route": codes,
        }
    if best["signal"] == NEW_LOW:
        return {
            "tone": "act",
            "title": f"{route} 創觀測新低",
            "detail": f"NT${best['price']:,} · {best['age_text']}更新",
            "route": codes,
        }
    return {
        "tone": "watch",
        "title": f"{route} 較上次下降 {best['drop_pct']:.0f}%",
        "detail": f"NT${best['price']:,} · {best['age_text']}更新",
        "route": codes,
    }
