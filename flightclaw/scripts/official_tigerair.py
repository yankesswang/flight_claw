"""Tigerair Taiwan's own daily-fare API — the pipeline-facing half.

Same endpoint as scripts/official_fares/tigerair.py (that file has the full
story of how this was found); this one is deliberately smaller — just the
fetch function scan_ops/scan_fullyear need, no argparse/CLI. No auth, no
browser, so there is nothing here to cache or bootstrap.
"""
from __future__ import annotations

from datetime import date, datetime
from urllib.parse import urlencode

import httpx

API_URL = "https://api-cms.tigerairtw.com/api/app/book/daily-prices"
PROVIDER = "tigerair_official"
BOOKING_URL = "https://booking.tigerairtw.com/"
HOMEPAGE_URL = "https://www.tigerairtw.com/zh-tw"


def booking_url(origin: str, destination: str, depart: date,
                 return_date: date | None = None) -> str:
    """Deep link that lands on the filled-in flight-selection page.

    Not a guessed format: Tigerair's own homepage links its promo routes this
    way (?outbound=TPE-KIJ&departureDate=...&type=oneWay), so it is the site's
    own contract with itself. Verified end to end — TPE-NRT lands on the
    fare list showing the same number this module's API reports.
    """
    o, d = origin.upper(), destination.upper()
    params = {
        "outbound": f"{o}-{d}",
        "departureDate": depart.isoformat(),
        "adult": "1",
        "type": "oneWay",
        "language": "zh-TW",
    }
    if return_date is not None:
        params["inbound"] = f"{d}-{o}"
        params["returnDate"] = return_date.isoformat()
        params["type"] = "roundTrip"
    return BOOKING_URL + "?" + urlencode(params)


def fetch_daily_prices(origin: str, destination: str, since: date, until: date,
                        currency: str = "TWD") -> dict[date, float]:
    """One-way lowest fare per day, `since`..`until` inclusive.

    Returns {} on any failure or for a route Tigerair doesn't fly — this is a
    best-effort second opinion, not a required source, so callers should never
    need a try/except around this.
    """
    try:
        resp = httpx.get(
            API_URL,
            params={
                "origin": origin.upper(),
                "destination": destination.upper(),
                "userCurrency": currency.upper(),
                "pricingCurrency": currency.upper(),
                "since": since.isoformat(),
                "until": until.isoformat(),
            },
            headers={"Accept": "application/json"},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json().get("data", [])
    except Exception:
        return {}

    out = {}
    for row in data:
        try:
            d = datetime.strptime(row["date"], "%Y-%m-%d").date()
            out[d] = float(row["amount"])
        except (KeyError, ValueError, TypeError):
            continue
    return out
