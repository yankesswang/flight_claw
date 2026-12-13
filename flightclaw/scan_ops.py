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

import json
import os
import random
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

try:
    from . import advice, fx, source_health
    from .database import PriceHistory, TrackedFlight, get_session
    from .flight_links import search_results_url
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import advice
    import fx
    import source_health
    from database import PriceHistory, TrackedFlight, get_session
    from flight_links import search_results_url

from helpers import build_filters
from official_price_check import PROVIDER_LABELS, cheaper_official_price, official_booking_url
from search_utils import cheapest_offer, offer_total, search_with_currency

_REAL_SEARCH_WITH_CURRENCY = search_with_currency
_REAL_CHEAPER_OFFICIAL_PRICE = cheaper_official_price


def _is_test_mode() -> bool:
    return (os.environ.get("FLIGHTCLAW_TEST_MODE") or "").strip() == "1"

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
    # Set when an airline's own site beat Google's quote — see official_price_check.
    price_provider: str | None = None
    # Round trips only: {"outbound": leg_detail(), "return": leg_detail()}.
    legs: dict | None = None
    # Populated on failure: the last price we still trust, so the caller can say
    # "keeping the figure from 2 days ago" rather than showing nothing.
    last_known: dict | None = None
    value_score: float | None = None
    schedule: dict | None = None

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
            "legs": self.legs,
            "value_score": self.value_score,
            "schedule": self.schedule,
        }


def _now() -> datetime:
    return datetime.now(timezone.utc)


def route_label(flight) -> str:
    label = f"{flight.origin} → {flight.destination} {flight.date}"
    if flight.return_date:
        label += f" / {flight.return_date}"
    return label


def _try_official(origin: str, destination: str, date_str: str, current_price_twd) -> tuple[float, str] | None:
    """Best-effort Tigerair/AirAsia cross-check for one leg on one date.

    Never raises — a malformed date or a network hiccup here should degrade to
    "no official opinion", not fail the whole refresh. See official_price_check
    for why China Airlines isn't in this list.
    """
    if _is_test_mode() and cheaper_official_price is _REAL_CHEAPER_OFFICIAL_PRICE:
        return None
    try:
        travel_date = datetime.strptime(str(date_str), "%Y-%m-%d").date()
        twd = float(current_price_twd) if current_price_twd is not None else None
        return cheaper_official_price(origin, destination, travel_date, twd)
    except Exception:
        return None


def _airline_display(airline):
    if airline is None:
        return None
    return getattr(airline, "value", None) or getattr(airline, "name", None) or str(airline)


def _airline_name(result):
    outbound = result[0] if isinstance(result, tuple) else result
    if not outbound.legs:
        return None
    return _airline_display(outbound.legs[0].airline)


def _leg_flights(result) -> list[dict]:
    """Flight number / airports / times for each segment of one one-way result.
    Tolerant of partial objects (tests, official-site quotes) that carry a
    price and an airline but no schedule."""
    flight = result[0] if isinstance(result, tuple) else result
    rows = []
    for leg in getattr(flight, "legs", None) or []:
        airline = getattr(leg, "airline", None)
        dep, arr = getattr(leg, "departure_datetime", None), getattr(leg, "arrival_datetime", None)
        dep_ap, arr_ap = getattr(leg, "departure_airport", None), getattr(leg, "arrival_airport", None)
        rows.append({
            "airline": _airline_display(airline),
            "airline_code": getattr(airline, "name", None),
            "flight_number": getattr(leg, "flight_number", None),
            "departure_airport": getattr(dep_ap, "value", None) or (str(dep_ap) if dep_ap else None),
            "arrival_airport": getattr(arr_ap, "value", None) or (str(arr_ap) if arr_ap else None),
            "departure_time": dep.strftime("%H:%M") if hasattr(dep, "strftime") else None,
            "arrival_time": arr.strftime("%H:%M") if hasattr(arr, "strftime") else None,
            "aircraft": getattr(leg, "aircraft", None),
        })
    return rows


def schedule_value_for_legs(
    legs: dict | None,
    price_twd: float | None,
    airline: str | None = None,
    *,
    include_bag: bool = True,
    include_seat: bool = True,
) -> dict | None:
    """Compute P1-3 schedule utility and composite value_score for parsed leg dicts."""
    if price_twd is None or price_twd <= 0:
        return None
    return advice.compute_value_score(
        price_twd,
        airline,
        legs=legs,
        include_bag=include_bag,
        include_seat=include_seat,
    )


def leg_detail(origin, destination, date, result, raw_price, currency, price_twd,
               airline, provider=None) -> dict:
    """One half of a round-trip observation — the shape stored under
    PriceHistory.legs_json["outbound"] / ["return"].

    Everything the drawer needs to answer 「去程多少錢、哪家、幾點的班」
    without a second search: the TWD figure for *this* leg, the airline (or
    the official site's label when that quote won), the segments, and a
    one-way booking link — the airline's own filled-in search when a provider
    beat Google, otherwise the one-way Google Flights page.
    """
    flight = result[0] if isinstance(result, tuple) else result
    link = official_booking_url(provider, origin, destination, date) if provider else None
    # An official-site quote has no schedule of its own, and the segments in
    # `result` belong to Google's cheapest itinerary — a different flight than
    # the one being priced. Showing "AirAsia X D7 378" under a Tigerair fare
    # is worse than showing nothing, so drop them when the provider won.
    official = provider is not None
    return {
        "origin": origin,
        "destination": destination,
        "date": date,
        "price_twd": round(price_twd) if price_twd is not None else None,
        "raw_price": raw_price,
        "currency": currency,
        "airline": airline,
        "provider": provider,
        "duration": None if official else getattr(flight, "duration", None),
        "stops": None if official else getattr(flight, "stops", None),
        "flights": [] if official else _leg_flights(result),
        "booking_url": link or search_results_url(origin, destination, date),
    }


def legs_from_row(row) -> dict | None:
    """Parse PriceHistory.legs_json, treating anything unreadable as absent."""
    raw = getattr(row, "legs_json", None)
    if not raw:
        return None
    try:
        legs = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return legs if isinstance(legs, dict) else None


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
    if _is_test_mode() and search_with_currency is _REAL_SEARCH_WITH_CURRENCY:
        return source_health.CONNECTION, None, None, "blocked live fli search in test mode"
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


def _attempt_leg(origin: str, destination: str, date: str, cabin: str, stops: str):
    """One *one-way* search for a single leg. Same contract as `_attempt`,
    minus the flight/snapshot object — used to price each half of a round
    trip independently (see `_refresh_round_trip`)."""
    if _is_test_mode() and search_with_currency is _REAL_SEARCH_WITH_CURRENCY:
        return source_health.CONNECTION, None, None, "blocked live fli search in test mode"
    try:
        filters = build_filters(origin, destination, date, None, cabin, stops)
    except KeyError as exc:
        return source_health.ERROR, None, None, f"未知的機場代碼: {exc}"

    try:
        results, currency = search_with_currency(filters, top_n=1)
    except Exception as exc:
        return source_health.classify_exception(exc), None, None, str(exc)

    if not results:
        return source_health.classify_empty(date), None, currency, None

    result, _token = cheapest_offer(results)
    if result is None:
        return source_health.INVALID_PRICE, None, currency, "回傳結果沒有有效價格"
    price = offer_total(result)
    if price is None or price <= 0:
        return source_health.INVALID_PRICE, None, currency, f"價格無效 ({price})"
    return source_health.OK, result, currency, None


def _search_leg_with_retry(origin, destination, date, cabin, stops, max_attempts, sleep):
    """Same retry/backoff shape as `refresh_flight`'s own loop, scoped to one leg."""
    category, result, currency, message = source_health.ERROR, None, None, None
    attempts = 0
    for attempt in range(max_attempts):
        attempts = attempt + 1
        category, result, currency, message = _attempt_leg(origin, destination, date, cabin, stops)
        if category == source_health.OK or category not in RETRYABLE:
            break
        if attempt < max_attempts - 1:
            backoff = BASE_BACKOFF * (2 ** attempt)
            sleep(backoff + random.uniform(0, backoff * 0.4))
    return category, result, currency, message, attempts


def _refresh_round_trip(flight_id, route, snapshot, source, max_attempts, sleep) -> ScanOutcome:
    """Round-trip price = 去程單程 + 回程單程, each leg searched and retried on
    its own, then summed in TWD — the same method `/api/vacations` uses to
    build its combos. A leg that can't be priced is not a floor worth keeping
    (`/api/vacations` only forms a combo once both legs are known), so this
    reports the failing leg's category and falls back to `last_known` rather
    than writing a half-priced row.
    """
    cabin = str(snapshot["cabin"] or "ECONOMY")
    stops = str(snapshot["stops"] or "ANY")

    out_cat, out_result, out_cur, out_msg, out_attempts = _search_leg_with_retry(
        snapshot["origin"], snapshot["destination"], snapshot["date"],
        cabin, stops, max_attempts, sleep,
    )
    if out_cat != source_health.OK:
        source_health.record_failure(SOURCE_NAME, out_cat, out_msg)
        return ScanOutcome(
            flight_id, route, False, out_cat, out_msg,
            attempts=out_attempts, last_known=last_known_price(flight_id),
        )

    ret_cat, ret_result, ret_cur, ret_msg, ret_attempts = _search_leg_with_retry(
        snapshot["destination"], snapshot["origin"], snapshot["return_date"],
        cabin, stops, max_attempts, sleep,
    )
    total_attempts = out_attempts + ret_attempts
    if ret_cat != source_health.OK:
        source_health.record_failure(SOURCE_NAME, ret_cat, ret_msg)
        return ScanOutcome(
            flight_id, route, False, ret_cat, ret_msg,
            attempts=total_attempts, last_known=last_known_price(flight_id),
        )

    out_conv = fx.convert(offer_total(out_result), out_cur)
    ret_conv = fx.convert(offer_total(ret_result), ret_cur)
    # 跟 /api/vacations 同一條門檻：低於 NT$1,000 的單程腿當雜訊，不當有效報價。
    if out_conv.twd is None or out_conv.twd < 1000 or ret_conv.twd is None or ret_conv.twd < 1000:
        source_health.record_failure(SOURCE_NAME, source_health.INVALID_PRICE, "單程腿價格無效")
        return ScanOutcome(
            flight_id, route, False, source_health.INVALID_PRICE, "單程腿價格無效",
            attempts=total_attempts, last_known=last_known_price(flight_id),
        )

    source_health.record_ok(SOURCE_NAME)
    out_airline = _airline_name(out_result)
    ret_airline = _airline_name(ret_result)
    fx_sources = (out_conv.fx_source, ret_conv.fx_source)
    fx_source = "fallback" if "fallback" in fx_sources else "stale" if "stale" in fx_sources else out_conv.fx_source
    booking_url = search_results_url(
        snapshot["origin"], snapshot["destination"], snapshot["date"], snapshot["return_date"],
    )

    # Each leg is priced independently already (that's how this function works
    # at all — see the docstring), so cross-check each leg against the airline
    # sites separately too, rather than the round-trip total against nothing.
    out_twd, out_provider = out_conv.twd, None
    official_out = _try_official(snapshot["origin"], snapshot["destination"], snapshot["date"], out_conv.twd)
    if official_out is not None:
        out_twd, out_provider = official_out
        out_airline = PROVIDER_LABELS.get(out_provider, out_airline)

    ret_twd, ret_provider = ret_conv.twd, None
    official_ret = _try_official(snapshot["destination"], snapshot["origin"], snapshot["return_date"], ret_conv.twd)
    if official_ret is not None:
        ret_twd, ret_provider = official_ret
        ret_airline = PROVIDER_LABELS.get(ret_provider, ret_airline)

    if out_provider or ret_provider:
        fx_source = "identity" if not (out_provider is None or ret_provider is None) else fx_source
    provider = " + ".join(p for p in (out_provider, ret_provider) if p) or None
    total_twd = round(out_twd + ret_twd)
    airline = " / ".join(a for a in (out_airline, ret_airline) if a) or None
    legs = {
        "outbound": leg_detail(
            snapshot["origin"], snapshot["destination"], snapshot["date"], out_result,
            offer_total(out_result), out_cur, out_twd, out_airline, out_provider,
        ),
        "return": leg_detail(
            snapshot["destination"], snapshot["origin"], snapshot["return_date"], ret_result,
            offer_total(ret_result), ret_cur, ret_twd, ret_airline, ret_provider,
        ),
    }

    if provider:
        # Both legs on one airline is the normal case (an LCC that flies out
        # usually flies back), and gets a proper round-trip link. A mixed
        # itinerary has no single URL that covers it, so link the leg that
        # went official — its own site is still a better destination than
        # Google Flights, which has neither of the numbers being shown.
        if out_provider and out_provider == ret_provider:
            link = official_booking_url(
                out_provider, snapshot["origin"], snapshot["destination"],
                snapshot["date"], snapshot["return_date"],
            )
        elif out_provider:
            link = official_booking_url(
                out_provider, snapshot["origin"], snapshot["destination"], snapshot["date"],
            )
        else:
            link = official_booking_url(
                ret_provider, snapshot["destination"], snapshot["origin"], snapshot["return_date"],
            )
        booking_url = link or booking_url

    with get_session() as session:
        flight = session.get(TrackedFlight, flight_id)
        if flight is None:  # deleted while the search was in flight
            return ScanOutcome(flight_id, route, False, source_health.ERROR, "追蹤已被刪除")
        row = PriceHistory(
            flight_id=flight_id,
            timestamp=_now(),
            best_price=total_twd,
            airline=airline,
            booking_url=booking_url,
            currency="TWD",
            price_twd=total_twd,
            fx_rate=None,
            fx_source=fx_source,
            source=source,
            price_provider=provider,
            legs_json=json.dumps(legs, ensure_ascii=False),
        )
        session.add(row)
        flight.currency = "TWD"
        session.commit()

    sched = schedule_value_for_legs(legs, total_twd, airline)
    return ScanOutcome(
        flight_id, route, True, source_health.OK,
        price=total_twd, currency="TWD", price_twd=total_twd,
        airline=airline, booking_url=booking_url, attempts=total_attempts,
        price_provider=provider, legs=legs,
        value_score=sched["value_score"] if sched else None,
        schedule=sched,
    )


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

    A round trip (`return_date` set) prices as 去程單程 + 回程單程 — two
    independent one-way searches added together, the same method
    `/api/vacations` uses to build its combos (see `_refresh_round_trip`).
    A genuine round-trip search often quotes a different total, since
    airlines price a return itinerary as one unit rather than two halves —
    that gap used to make the tracked board disagree with the 低價地圖 a
    deal was tracked from.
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

    if source_health.is_paused(SOURCE_NAME):
        until = source_health.paused_until(SOURCE_NAME)
        return ScanOutcome(
            flight_id, route, False, source_health.SOFT_BLOCKED,
            f"來源暫停中，預計 {until.isoformat() if until else ''} 後恢復",
            last_known=last_known_price(flight_id),
        )

    if snapshot["return_date"]:
        return _refresh_round_trip(flight_id, route, snapshot, source, max_attempts, sleep)

    class _Snap:  # lightweight stand-in so _attempt needn't hold a session open
        pass

    snap = _Snap()
    for key, value in snapshot.items():
        setattr(snap, key, value)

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

    write_price, write_currency, write_twd, write_rate, write_fx_source, write_airline, provider = (
        price, currency, conversion.twd, conversion.rate, conversion.fx_source, airline, None
    )
    official = _try_official(snapshot["origin"], snapshot["destination"], snapshot["date"], conversion.twd)
    if official is not None:
        official_twd, provider = official
        write_price, write_currency = official_twd, "TWD"
        write_twd, write_rate, write_fx_source = official_twd, 1.0, "identity"
        write_airline = PROVIDER_LABELS.get(provider, airline)
        # Send the booking button to the airline's own filled-in search, since
        # the Google Flights link would show a different price than the one
        # just saved.
        booking_url = official_booking_url(
            provider, snapshot["origin"], snapshot["destination"],
            snapshot["date"], snapshot["return_date"],
        ) or booking_url

    with get_session() as session:
        flight = session.get(TrackedFlight, flight_id)
        if flight is None:  # deleted while the search was in flight
            return ScanOutcome(flight_id, route, False, source_health.ERROR, "追蹤已被刪除")
        row = PriceHistory(
            flight_id=flight_id,
            timestamp=_now(),
            best_price=write_price,
            airline=write_airline,
            booking_url=booking_url,
            currency=write_currency,
            price_twd=write_twd,
            fx_rate=write_rate,
            fx_source=write_fx_source,
            source=source,
            price_provider=provider,
        )
        session.add(row)
        flight.currency = write_currency
        session.commit()

    ow_legs = {"outbound": {"flights": [] if provider else _leg_flights(result)}}
    sched = schedule_value_for_legs(ow_legs, write_twd, write_airline)
    return ScanOutcome(
        flight_id, route, True, source_health.OK,
        price=write_price, currency=write_currency, price_twd=write_twd,
        airline=write_airline, booking_url=booking_url, attempts=attempts,
        price_provider=provider,
        value_score=sched["value_score"] if sched else None,
        schedule=sched,
    )
