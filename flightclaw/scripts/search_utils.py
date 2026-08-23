"""Search wrapper that extracts currency from Google Flights API response."""

import base64
import json
import random
import re
import threading
import time
from copy import deepcopy

from fli.models import FlightSearchFilters
from fli.models.google_flights.base import TripType
from fli.search import SearchFlights

from fetchers import BASE_URL, get_chain  # noqa: F401  (BASE_URL re-exported)
from proxy_pool import get_pool

CURRENCY_SYMBOLS = {
    "USD": "$", "GBP": "\u00a3", "EUR": "\u20ac", "THB": "\u0e3f",
    "JPY": "\u00a5", "CNY": "\u00a5", "KRW": "\u20a9", "INR": "\u20b9",
    "AUD": "A$", "CAD": "C$", "SGD": "S$", "HKD": "HK$", "NZD": "NZ$",
    "TWD": "NT$", "MYR": "RM", "PHP": "\u20b1", "IDR": "Rp", "VND": "\u20ab",
    "BRL": "R$", "MXN": "MX$", "CHF": "CHF", "SEK": "kr", "NOK": "kr",
    "DKK": "kr", "PLN": "z\u0142", "CZK": "K\u010d", "HUF": "Ft",
    "TRY": "\u20ba", "ZAR": "R", "AED": "AED", "SAR": "SAR", "QAR": "QAR",
    "KWD": "KD", "BHD": "BD", "OMR": "OMR", "ILS": "\u20aa",
}


def _extract_currency(token_b64):
    """Extract 3-letter currency code from base64 booking token."""
    try:
        decoded = base64.b64decode(token_b64)
        match = re.search(rb"\x1a\x03([A-Z]{3})", decoded)
        if match:
            return match.group(1).decode("ascii")
    except Exception:
        pass
    return None


def currency_symbol(code):
    """Get currency symbol for a currency code."""
    return CURRENCY_SYMBOLS.get(code, code)


def fmt_price(price, code):
    """Format a price with currency symbol."""
    return f"{currency_symbol(code)}{price:,.0f}"


# Google's endpoint returns HTTP 429 under sustained load. fli's built-in client
# retry (3 attempts, sub-second backoff) is too short to ride out a rate-limit
# window, so we wrap it with an outer retry using longer exponential backoff +
# jitter that specifically targets 429 responses.
_MAX_RETRIES = 4
_BASE_BACKOFF = 4.0  # seconds

# Soft rate-limiting: instead of HTTP 429, Google often starts returning EMPTY
# responses (no flights at all) for every request once an IP is throttled. A
# single empty response is ambiguous — it can mean "no tickets on sale yet" — but
# a long *consecutive* streak of empties almost always means we're soft-blocked.
# We track the streak globally (across scan worker threads) and, once it crosses
# the threshold, pause + back off, then retry the request that tripped it so a
# genuine result still comes through after the block lifts.
_SOFT_LIMIT_THRESHOLD = 8       # consecutive empty responses → assume soft-blocked
_SOFT_LIMIT_COOLDOWN = 90.0     # base cooldown seconds (grows per cooldown)
_MAX_SOFT_COOLDOWNS = 3         # give up and accept the empty after this many

_empty_lock = threading.Lock()
_consecutive_empty = 0


def _note_empty_streak(is_empty: bool) -> int:
    """Update and return the global consecutive-empty-response counter.

    Any non-empty response resets the streak to 0, so scattered genuine empties
    never accumulate toward the soft-limit threshold.
    """
    global _consecutive_empty
    with _empty_lock:
        _consecutive_empty = _consecutive_empty + 1 if is_empty else 0
        return _consecutive_empty


def _reset_empty_streak():
    global _consecutive_empty
    with _empty_lock:
        _consecutive_empty = 0


def _raw_search(filters, interactive: bool = False):
    """Make raw API call and return parsed response data.

    Resilience layers, cheapest first:
    - HTTP 429 → exponential backoff + jitter (~4s, 8s, 16s).
    - Consecutive empty responses (soft rate-limit) → bench the proxy/fetcher
      that served them and retry immediately on the next one. Only when the
      chain has nothing left to rotate to do we fall back to sleeping out a
      cooldown, which is the pre-rotation behaviour.
    """
    chain = get_chain()
    encoded = filters.encode()
    attempt = 0
    cooldowns = 0
    while True:
        try:
            fetched = chain.fetch(encoded)
            parsed = json.loads(fetched.text.lstrip(")]}'"))[0][2]
        except Exception as e:
            is_rate_limited = "429" in str(e)
            if interactive and is_rate_limited:
                raise  # UI requests must fall back immediately instead of sleeping.
            if not is_rate_limited or attempt >= _MAX_RETRIES - 1:
                raise
            backoff = _BASE_BACKOFF * (2 ** attempt)
            time.sleep(backoff + random.uniform(0, backoff * 0.5))
            attempt += 1
            continue

        if parsed:
            _note_empty_streak(is_empty=False)  # real data → reset streak
            chain.report_ok(fetched)
            return json.loads(parsed)

        # Empty response: genuine "no flights" or the start of a soft block.
        streak = _note_empty_streak(is_empty=True)
        if interactive:
            return None
        if streak >= _SOFT_LIMIT_THRESHOLD and cooldowns < _MAX_SOFT_COOLDOWNS:
            cooldowns += 1
            _reset_empty_streak()  # avoid every thread re-tripping on the same streak
            rotated = _rotate_after_block(chain, fetched, cooldowns)
            if not rotated:
                cooldown = _SOFT_LIMIT_COOLDOWN * cooldowns
                print(
                    f"[search] {streak} 連續空回應，疑似軟限流 → 暫停 {cooldown:.0f}s 後重試 "
                    f"(第 {cooldowns}/{_MAX_SOFT_COOLDOWNS} 次冷卻)",
                    flush=True,
                )
                time.sleep(cooldown + random.uniform(0, cooldown * 0.3))
            continue  # retry the SAME request on a fresh proxy/fetcher
        return None  # accept as a genuine empty result


def _rotate_after_block(chain, fetched, cooldowns: int) -> bool:
    """Bench whatever served the empty streak; report whether an alternative exists.

    Returns True when the pool or chain can hand the retry a different exit —
    in that case the caller skips the sleep entirely, which is the whole point
    of configuring proxies. Returns False on a bare single-IP setup so the
    original cooldown still protects us.
    """
    pool = get_pool()
    chain.report_blocked(fetched)
    alternatives = len(pool.snapshot()) > 1 or len(chain.names) > 1
    if not alternatives:
        return False
    healthy = [entry for entry in pool.snapshot() if entry["healthy"]]
    print(
        f"[search] 疑似軟限流（{fetched.fetcher}/{fetched.proxy or 'direct'}）→ "
        f"改用其他出口重試 (第 {cooldowns}/{_MAX_SOFT_COOLDOWNS} 次；"
        f"可用出口 {len(healthy)}/{len(pool.snapshot()) or 1})",
        flush=True,
    )
    return True


def _extract_booking_token(item):
    """Extract booking token from item[8] (flight detail protobuf for tfs URL param)."""
    try:
        if len(item) > 8 and isinstance(item[8], str):
            parsed = json.loads(item[8])
            if isinstance(parsed, list) and parsed:
                return parsed[0]
    except Exception:
        pass
    return None


def offer_total(result):
    """Total itinerary price for one search result, round-trip aware.

    Google prices a round trip on BOTH legs, not per-leg: the outbound entry
    carries the cheapest total reachable with that outbound, and the return
    entry carries the total for that specific outbound+return pairing. Adding
    the two therefore double-counts the whole trip — the pairing's real total
    is the return entry's price on its own.
    """
    if isinstance(result, tuple):
        return round(result[1].price, 2)
    return round(result.price, 2)


def cheapest_offer(results):
    """Return the (result, token) with the lowest itinerary total, or (None, None).

    search_with_currency yields Google's "top flights" ordering, which weighs
    price against duration and stops rather than sorting by price, so
    results[0] is not reliably the cheapest pairing.
    """
    priced = [(r, t) for r, t in (results or []) if offer_total(r) > 0]
    if not priced:
        return None, None
    return min(priced, key=lambda pair: offer_total(pair[0]))


def search_with_currency(filters: FlightSearchFilters, top_n: int = 5, interactive: bool = False):
    """Search flights and detect currency from the raw API response.

    Returns (results, currency_code) where:
    - results is a list of (flight_or_pair, booking_token) tuples
    - booking_token is the tfs protobuf for Google Flights booking URLs
    - currency_code is e.g. 'THB', 'USD', 'GBP'
    Makes a single API call.
    """
    data = _raw_search(filters, interactive=interactive)
    if data is None:
        return None, "USD"

    # Extract currency and booking tokens from flights
    currency = None
    flights_data = []
    booking_tokens = []
    for i in [2, 3]:
        if i < len(data) and isinstance(data[i], list):
            for item in data[i][0]:
                flights_data.append(item)
                # Extract currency from item[1][1]
                if currency is None and len(item[1]) > 1 and isinstance(item[1][1], str):
                    currency = _extract_currency(item[1][1])
                # Extract booking token from item[8] (flight detail protobuf)
                booking_tokens.append(_extract_booking_token(item))

    # Parse flights using fli's parser
    results = [SearchFlights._parse_flights_data(flight) for flight in flights_data]

    if filters.trip_type == TripType.ONE_WAY or filters.flight_segments[0].selected_flight is not None:
        paired = list(zip(results, booking_tokens))
        return paired, currency or "USD"

    # Round-trip: get return flights with tokens via raw API
    flight_pairs = []
    for selected_flight in results[:top_n]:
        selected_filters = deepcopy(filters)
        selected_filters.flight_segments[0].selected_flight = selected_flight
        return_data = _raw_search(selected_filters, interactive=interactive)
        if return_data is None:
            continue
        for ri in [2, 3]:
            if ri < len(return_data) and isinstance(return_data[ri], list):
                for item in return_data[ri][0]:
                    ret_flight = SearchFlights._parse_flights_data(item)
                    flight_pairs.append(
                        ((selected_flight, ret_flight), _extract_booking_token(item))
                    )

    return flight_pairs, currency or "USD"
