"""One place that knows how to refresh a tracked route's price.

Three code paths used to do this with three slightly different sets of rules:
api.check_prices (inline, no retry, no backoff), scripts/daily_check.run (its
own retry-free loop), and the background job runner. They disagreed on what
counts as a failure, whether an empty response overwrites a good price, and
what gets written to history — which is exactly the sort of drift that makes
you distrust the numbers.

Everything now goes through `refresh_flight`, which:

  * retries with exponential backoff + jitter, but only for categories where a
    retry can plausibly help (429, soft block, connection) — never for "no
    flights on this date", which would just triple the request volume
  * classifies the outcome (see source_health) so 「今天掃描失敗」 and 「這條
    航線沒有班次」 are never rendered the same way
  * writes provenance onto the price row (currency, TWD, FX rate + source)
  * NEVER deletes or overwrites the last good price on failure — a failed scan
    must not make a tracked route look like it has no flights
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

try:
    from . import fx, source_health
    from .database import PriceHistory, TrackedFlight, get_session
    from .flight_links import search_results_url
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import fx
    import source_health
    from database import PriceHistory, TrackedFlight, get_session
    from flight_links import search_results_url

from helpers import build_filters
from search_utils import cheapest_offer, offer_total, search_with_currency

SOURCE_NAME = "google_flights"

# Retries here sit *above* search_utils' own 429 backoff. That layer protects a
# single HTTP call; this one protects a whole route refresh, including the case
# where the inner layer gave up and raised.
MAX_ATTEMPTS = 3
BASE_BACKOFF = 5.0

RETRYABLE = {source_health.RATE_LIMITED, source_health.SOFT_BLOCKED, source_health.CONNECTION}


@dataclass
class ScanOutcome:
    """What happened to one route, in enough detail to render and to retry."""

    flight_id: str
    route: str
    ok: bool
    category: str
    message: str | None = None
    price: float | None = None
    currency: str | None = None
    price_twd: int | None = None
    airline: str | None = None
    booking_url: str | None = None
    attempts: int = 1
    advice: dict | None = None
    # Populated on failure: the last price we still trust, so the caller can say
    # "keeping the figure from 2 days ago" rather than showing nothing.
    last_known: dict | None = None

    def as_dict(self) -> dict:
        return {
            "flight_id": self.flight_id,
            "route": self.route,
            "ok": self.ok,
            "category": self.category,
            "category_label": source_health.label(self.category),
            "message": self.message,
            "price": self.price,
            "currency": self.currency,
            "price_twd": self.price_twd,
            "airline": self.airline,
            "booking_url": self.booking_url,
            "attempts": self.attempts,
            "advice": self.advice,
            "last_known": self.last_known,
        }


def _now() -> datetime:
    return datetime.now(timezone.utc)


def route_label(flight) -> str:
    label = f"{flight.origin} → {flight.destination} {flight.date}"
    if flight.return_date:
        label += f" / {flight.return_date}"
    return label


def _airline_name(result):
    outbound = result[0] if isinstance(result, tuple) else result
    if not outbound.legs:
        return None
    airline = outbound.legs[0].airline
    return getattr(airline, "value", None) or getattr(airline, "name", None) or str(airline)


def last_known_price(flight_id: str) -> dict | None:
    """Most recent price we still believe, with its age — the failure fallback."""
    with get_session() as session:
        row = (
            session.query(PriceHistory)
            .filter(PriceHistory.flight_id == flight_id, PriceHistory.best_price.isnot(None))
            .order_by(PriceHistory.timestamp.desc())
            .first()
        )
        if not row:
            return None
        ts = row.timestamp
        if ts is not None and ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        twd = row.price_twd
        if twd is None:
            twd = fx.to_twd(row.best_price, row.currency or "TWD")
        return {
            "price": row.best_price,
            "currency": row.currency,
            "price_twd": round(twd) if twd is not None else None,
            "airline": row.airline,
            "booking_url": row.booking_url,
            "observed_at": ts.isoformat() if ts else None,
            "age_seconds": int((_now() - ts).total_seconds()) if ts else None,
            "source": row.source,
        }


def _attempt(flight) -> tuple[str, object, str | None, str | None]:
    """One search. Returns (category, result, currency, message)."""
    try:
        filters = build_filters(
            flight.origin, flight.destination, flight.date,
            flight.return_date, str(flight.cabin or "ECONOMY"), str(flight.stops or "ANY"),
        )
    except KeyError as exc:
        return source_health.ERROR, None, None, f"未知的機場代碼: {exc}"

    try:
        results, currency = search_with_currency(filters, top_n=1)
    except Exception as exc:
        return source_health.classify_exception(exc), None, None, str(exc)

    if not results:
        return source_health.classify_empty(flight.date), None, currency, None

    result, _token = cheapest_offer(results)
    if result is None:
        return source_health.INVALID_PRICE, None, currency, "回傳結果沒有有效價格"
    price = offer_total(result)
    if price is None or price <= 0:
        return source_health.INVALID_PRICE, None, currency, f"價格無效 ({price})"
    return source_health.OK, result, currency, None


def refresh_flight(
    flight_id: str,
    source: str = "manual_refresh",
    max_attempts: int = MAX_ATTEMPTS,
    sleep=time.sleep,
) -> ScanOutcome:
    """Fetch and persist one tracked route's current price.

    `source` is stamped onto the history row so the UI can say whether a figure
    came from the nightly scan, the daily check, or a button you just pressed.
    `sleep` is injectable so tests can exercise the backoff without waiting.
    """
    with get_session() as session:
        flight = session.get(TrackedFlight, flight_id)
        if flight is None:
            return ScanOutcome(flight_id, flight_id, False, source_health.ERROR, "找不到這條追蹤")
        snapshot = {
            "origin": flight.origin, "destination": flight.destination,
            "date": flight.date, "return_date": flight.return_date,
            "cabin": flight.cabin, "stops": flight.stops,
            "target_price": flight.target_price,
        }
        route = route_label(flight)

    class _Snap:  # lightweight stand-in so _attempt needn't hold a session open
        pass

    snap = _Snap()
    for key, value in snapshot.items():
        setattr(snap, key, value)

    if source_health.is_paused(SOURCE_NAME):
        until = source_health.paused_until(SOURCE_NAME)
        return ScanOutcome(
            flight_id, route, False, source_health.SOFT_BLOCKED,
            f"來源暫停中，預計 {until.isoformat() if until else ''} 後恢復",
            last_known=last_known_price(flight_id),
        )

    category, result, currency, message = source_health.ERROR, None, None, None
    attempts = 0
    for attempt in range(max_attempts):
        attempts = attempt + 1
        category, result, currency, message = _attempt(snap)
        if category == source_health.OK or category not in RETRYABLE:
            break
        if attempt < max_attempts - 1:
            backoff = BASE_BACKOFF * (2 ** attempt)
            sleep(backoff + random.uniform(0, backoff * 0.4))

    if category != source_health.OK:
        source_health.record_failure(SOURCE_NAME, category, message)
        return ScanOutcome(
            flight_id, route, False, category, message,
            attempts=attempts, last_known=last_known_price(flight_id),
        )

    source_health.record_ok(SOURCE_NAME)
    price = offer_total(result)
    airline = _airline_name(result)
    conversion = fx.convert(price, currency)
    booking_url = search_results_url(
        snapshot["origin"], snapshot["destination"], snapshot["date"],
        snapshot["return_date"], currency,
    )

    with get_session() as session:
        flight = session.get(TrackedFlight, flight_id)
        if flight is None:  # deleted while the search was in flight
            return ScanOutcome(flight_id, route, False, source_health.ERROR, "追蹤已被刪除")
        row = PriceHistory(
            flight_id=flight_id,
            timestamp=_now(),
            best_price=price,
            airline=airline,
            booking_url=booking_url,
            currency=currency,
            price_twd=conversion.twd,
            fx_rate=conversion.rate,
            fx_source=conversion.fx_source,
            source=source,
        )
        session.add(row)
        flight.currency = currency
        session.commit()

    return ScanOutcome(
        flight_id, route, True, source_health.OK,
        price=price, currency=currency, price_twd=conversion.twd,
        airline=airline, booking_url=booking_url, attempts=attempts,
    )
