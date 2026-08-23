"""fast-flights (AWeirdDev) as a fallback one-way price source.

Why a second library at all: fli and fast-flights reach Google by different
routes. fli POSTs the internal GetShoppingResults RPC; fast-flights GETs the
public /travel/flights page and reads the JSON embedded in its `script.ds:1`
block. Those are separate rate-limit buckets, so when fli is being handed empty
responses fast-flights frequently still answers.

Scope is deliberately limited to **one-way** lookups:

  * fast-flights returns no booking token, so it cannot produce the Google
    Flights deep links the portal and Telegram digest rely on.
  * its round-trip mode does a single call and returns outbound options priced
    at "cheapest total reachable with this outbound" — not the total for a
    specific outbound+return pairing, and with no return leg times. That is the
    exact double-counting trap search_utils.offer_total() documents, so tracked
    round trips must stay on fli's two-pass flow.

Which leaves the full-year scan (`-OW` rows), where a bare cheapest-price-per-
date is all we ever store — and where rate limiting hurts most.

    FLIGHTCLAW_ONEWAY_FALLBACK=1    # opt in (default off)
"""

from dataclasses import dataclass

from env_config import env_bool
from proxy_pool import get_pool


@dataclass
class OneWayQuote:
    price: float
    airline: str | None
    currency: str
    source: str


def available() -> bool:
    """True when fast-flights is installed and the fallback is switched on."""
    if not env_bool("FLIGHTCLAW_ONEWAY_FALLBACK", False):
        return False
    try:
        import fast_flights  # noqa: F401
        return True
    except ImportError:
        return False


def fetch_oneway_cheapest(
    origin: str,
    dest: str,
    travel_date: str,
    currency: str = "TWD",
    language: str = "zh-TW",
) -> OneWayQuote | None:
    """Cheapest one-way quote for a route/date, or None if nothing came back.

    Unlike fli's path, currency here is a request parameter rather than
    something decoded out of a booking token — so the caller gets back exactly
    the currency it asked for.
    """
    try:
        from fast_flights import (
            FlightQuery,
            Passengers,
            create_query,
            get_flights,
        )
        from fast_flights.exceptions import FlightsNotFound
    except ImportError:
        return None

    query = create_query(
        flights=[FlightQuery(date=travel_date, from_airport=origin, to_airport=dest)],
        seat="economy",
        trip="one-way",
        passengers=Passengers(adults=1),
        currency=currency,
        language=language,
    )

    try:
        results = get_flights(query, proxy=get_pool().acquire())
    except FlightsNotFound:
        return None
    except Exception:
        # Fallback path — a failure here must never break the caller, which
        # already has fli's own (empty) answer in hand.
        return None

    priced = [f for f in (results or []) if getattr(f, "price", 0)]
    if not priced:
        return None

    cheapest = min(priced, key=lambda f: f.price)
    airlines = getattr(cheapest, "airlines", None) or []
    return OneWayQuote(
        price=float(cheapest.price),
        airline=airlines[0] if airlines else None,
        currency=currency,
        source="fast-flights",
    )
