"""AirAsia's own low-fare calendar API — the pipeline-facing half.

Same endpoint as scripts/official_fares/airasia.py (full story of the auth
handshake is there); this one adds what a long-running pipeline process
needs that a one-shot CLI call doesn't: the JWT this API wants is only good
for ~15 minutes, and both the nightly full-year scan (~196 routes) and the
daily tracked-flight refresh (183 flights) call this far more often than
that, so `_get_auth()` caches the bootstrap and only re-runs it once the
token is close to expiring. One process, one shared token — safe under
scan_fullyear's ThreadPoolExecutor because the refresh itself is guarded by
a lock and everything after it is a read-only HTTP call with its own params.

IMPORTANT: `fetch_daily_prices()` already filters to `aaFlight: true` rows —
genuine AirAsia-operated fares, not the Kiwi.com resales this calendar pads
thin routes with. A pipeline cross-check comparing "AirAsia's price" against
Google Flights would be comparing against the wrong seller otherwise; see
scripts/official_fares/airasia.py's module docstring for how lopsided that
mix can get on a route AirAsia barely flies.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import urlencode

import httpx
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

LOWFARE_URL = "https://flights.airasia.com/fp/lfc/v1/lowfare"
HOME_URL = "https://www.airasia.com/en/gb"
SEARCH_URL = "https://www.airasia.com/v2/flights/search/"
PROVIDER = "airasia_official"

# The search page ignores a partial query string and quietly falls back to its
# defaults (empty route, today's date, MYR) — it only honours the params when
# the whole set below is present. These are copied verbatim from the links
# AirAsia's own /flights page puts on its promo cards, which is how the
# complete set was found; don't prune them because they look like noise.
_SEARCH_DEFAULTS = {
    "adult": "1", "child": "0", "infant": "0",
    "locale": "en-gb", "currency": "TWD",
    "airlineProfile": "k,d,g", "type": "paired", "cabinClass": "economy",
    "upsellWidget": "true", "upsellPremiumFlatbedWidget": "true",
    "isOC": "true", "isDC": "false", "uce": "true", "ancillaryAbTest": "false",
    # Matches what fetch_daily_prices() filters to, so the page shows the same
    # seller as the price we saved rather than a cheaper Kiwi resale.
    "isAirasiaFlightOnly": "true",
    "providers": "", "taIDs": "", "j": "cds",
}


def booking_url(origin: str, destination: str, depart: date,
                 return_date: date | None = None) -> str:
    """Deep link that lands on the filled-in results page (dates are DD/MM/YYYY).

    Verified end to end for both one-way and round trip: the page comes up on
    the right route and dates with fares priced in TWD.
    """
    params = {
        "origin": origin.upper(), "destination": destination.upper(),
        "departDate": depart.strftime("%d/%m/%Y"),
        "tripType": "R" if return_date is not None else "O",
        **_SEARCH_DEFAULTS,
    }
    if return_date is not None:
        params["returnDate"] = return_date.strftime("%d/%m/%Y")
    return SEARCH_URL + "?" + urlencode(params)


# JWTs observed at ~900s (15 min); refresh a bit early so a query started near
# the edge doesn't fail mid-flight.
_TOKEN_LIFETIME_S = 900
_REFRESH_MARGIN_S = 90


@dataclass
class _Auth:
    bearer_token: str
    channel_hash: str
    user_agent: str
    cookies: dict[str, str]
    fetched_at: float


_auth: _Auth | None = None
_auth_lock = threading.Lock()


def _bootstrap(headless: bool = True, timeout_ms: int = 45000) -> _Auth | None:
    captured: dict[str, str] = {}
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=headless)
            ctx = browser.new_context(locale="en-US", viewport={"width": 1440, "height": 900})
            page = ctx.new_page()

            def on_request(req):
                if "lowfare" in req.url and "authorization" not in captured:
                    captured["authorization"] = req.headers.get("authorization", "")
                    captured["channel_hash"] = req.headers.get("channel_hash", "")
                    captured["user_agent"] = req.headers.get("user-agent", "")

            page.on("request", on_request)
            page.goto(HOME_URL, wait_until="load", timeout=timeout_ms)
            try:
                page.wait_for_load_state("networkidle", timeout=15000)
            except PWTimeout:
                pass
            page.wait_for_timeout(2000)
            try:
                page.get_by_text("OK", exact=False).first.click(timeout=2000, force=True)
            except Exception:
                pass

            # A minimal search triggers a lowfare call (and its channel_hash header).
            from_input = page.locator('input[placeholder="From"]')
            from_input.click(timeout=8000)
            page.wait_for_timeout(500)
            from_input.type("Taipei", delay=60)
            page.wait_for_timeout(1000)
            page.get_by_text("Taipei (All airports)", exact=True).first.click(timeout=5000, force=True)
            page.wait_for_timeout(500)

            to_input = page.locator('input[placeholder="To"]')
            to_input.click(timeout=8000)
            page.wait_for_timeout(500)
            to_input.type("Kuala Lumpur", delay=60)
            page.wait_for_timeout(1200)
            page.get_by_text("Kuala Lumpur (All airports)", exact=True).first.click(timeout=5000, force=True)
            page.wait_for_timeout(2000)

            cookies = {c["name"]: c["value"] for c in ctx.cookies() if "airasia" in c["domain"]}
            ctx.close()
            browser.close()
    except Exception:
        return None

    if "authorization" not in captured:
        return None
    return _Auth(
        bearer_token=captured["authorization"],
        channel_hash=captured["channel_hash"],
        user_agent=captured["user_agent"],
        cookies=cookies,
        fetched_at=time.time(),
    )


def _get_auth() -> _Auth | None:
    """The cached token, bootstrapping (or re-bootstrapping) as needed."""
    global _auth
    with _auth_lock:
        if _auth is not None and (time.time() - _auth.fetched_at) < (_TOKEN_LIFETIME_S - _REFRESH_MARGIN_S):
            return _auth
        _auth = _bootstrap()
        return _auth


def fetch_daily_prices(origin: str, destination: str, since: date, until: date,
                        currency: str = "TWD") -> dict[date, float]:
    """Genuine AirAsia-operated one-way lowest fare per day, `since`..`until`.

    Returns {} on any failure, for a route AirAsia doesn't serve, or for a
    window where every day in it happens to be Kiwi-resold — this is a
    best-effort second opinion, not a required source.
    """
    auth = _get_auth()
    if auth is None:
        return {}
    try:
        resp = httpx.get(
            LOWFARE_URL,
            params={
                "departStation": origin.upper(),
                "arrivalStation": destination.upper(),
                "beginDate": since.strftime("%d/%m/%Y"),
                "endDate": until.strftime("%d/%m/%Y"),
                "currency": currency.upper(),
                "isDestinationCity": "true",
                "isOriginCity": "true",
            },
            headers={
                "authorization": auth.bearer_token,
                "channel_hash": auth.channel_hash,
                "user-agent": auth.user_agent,
                "accept": "application/json, text/plain, */*",
                "referer": "https://www.airasia.com/",
                "user-type": "anonymous",
            },
            cookies=auth.cookies,
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json().get("data", [])
    except Exception:
        return {}

    out = {}
    for row in data:
        if not row.get("aaFlight"):
            continue  # Kiwi.com resale, not AirAsia's own price — see module docstring
        try:
            d = datetime.strptime(row["departureDate"], "%d/%m/%Y").date()
            out[d] = float(row["price"])
        except (KeyError, ValueError, TypeError):
            continue
    return out
