"""Cross-check a one-way Google Flights price against airlines' own sites.

Google Flights aggregates GDS fares and sometimes misses an airline's own
limited-inventory promo/flash-sale fare buckets — that gap is the entire
reason this module exists (see scripts/official_fares/README.md for how it
was found: a Facebook post advertising a China Airlines fare Google Flights
had no trace of). Tigerair and AirAsia both expose their own daily-fare data
cheaply enough to check on every route; China Airlines does not — its own
official-site checker (scripts/official_fares/china_airlines.py) needs a
visible browser window and 30-90s per query, which is fine for an ad-hoc
"is this promo real" check but not for something called on every tracked
flight and every scanned route, so it is deliberately NOT wired in here.

Both remaining sources are best-effort and independent: a failure or a route
either doesn't serve just means "no opinion", never an error the caller has
to handle. `PROVIDERS` is the order they're tried in; extend it if a third
cheap-and-reliable source ever turns up.
"""
from __future__ import annotations

from datetime import date, datetime

import official_airasia
import official_tigerair

PROVIDERS = (
    (official_tigerair.PROVIDER, official_tigerair.fetch_daily_prices),
    (official_airasia.PROVIDER, official_airasia.fetch_daily_prices),
)

# Cosmetic label for the `airline` column when an official-site check ends up
# being the number actually saved — saying "this is Tigerair's own site's
# price" is more honest than leaving Google's (possibly different, possibly
# absent) attribution on a price Google didn't produce.
PROVIDER_LABELS = {
    "tigerair_official": "台灣虎航（官網直查）",
    "airasia_official": "AirAsia（官網直查）",
}

# Both sites take a query string that lands on the filled-in search, so a
# price won here can link to the page that actually shows it. Without this the
# booking button would still point at Google Flights — the one place that,
# by definition, does not have the fare we just saved.
_BOOKING_URL_BUILDERS = {
    "tigerair_official": official_tigerair.booking_url,
    "airasia_official": official_airasia.booking_url,
}


def _as_date(value) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(str(value), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def official_booking_url(provider: str | None, origin: str, destination: str,
                          depart, return_date=None) -> str | None:
    """Link straight to `provider`'s own filled-in search, or None.

    None means "no opinion — keep the link you already have", which is what a
    caller wants for an unknown provider or an unparseable date: a booking
    button that goes somewhere sane beats one built out of guesses.
    """
    build = _BOOKING_URL_BUILDERS.get(provider or "")
    depart_date = _as_date(depart)
    if build is None or depart_date is None:
        return None
    try:
        return build(origin, destination, depart_date, _as_date(return_date))
    except Exception:
        return None


def cheaper_official_price(
    origin: str, destination: str, travel_date: date,
    current_price_twd: float | None,
) -> tuple[float, str] | None:
    """Best official-site TWD price for this exact date, if it beats
    `current_price_twd` (or there simply wasn't one to beat).

    Returns (price_twd, provider) for whichever source wins, or None to mean
    "no change — keep the number the caller already has".
    """
    best: tuple[float, str] | None = None
    for provider, fetch in PROVIDERS:
        try:
            prices = fetch(origin, destination, travel_date, travel_date)
        except Exception:
            continue
        price = prices.get(travel_date)
        if price is None or price <= 0:
            continue
        if best is None or price < best[0]:
            best = (price, provider)

    if best is None:
        return None
    if current_price_twd is not None and current_price_twd <= best[0]:
        return None
    return best


def official_range(
    origin: str, destination: str, since: date, until: date,
) -> dict[date, tuple[float, str]]:
    """Cheapest official (price, provider) per day across the whole window,
    in one call per provider instead of one per day — what scan_fullyear
    wants, since it already prices a whole route's year in one pass.
    """
    merged: dict[date, tuple[float, str]] = {}
    for provider, fetch in PROVIDERS:
        try:
            prices = fetch(origin, destination, since, until)
        except Exception:
            continue
        for d, price in prices.items():
            if price is None or price <= 0:
                continue
            if d not in merged or price < merged[d][0]:
                merged[d] = (price, provider)
    return merged
