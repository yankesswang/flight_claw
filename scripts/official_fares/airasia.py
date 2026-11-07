#!/usr/bin/env python3
"""Daily fares off AirAsia's own low-fare calendar API.

flights.airasia.com/fp/lfc/v1/lowfare returns up to ~6 months of daily lowest
fares in one call, but it needs a short-lived (~15 min) JWT + a `channel_hash`
header + a Cloudflare `cf_clearance` cookie. All three come for free just from
loading airasia.com in a plain (headless is fine — no Akamai/Imperva-grade
protection here) Playwright browser for a few seconds; no login, no form
interaction required. `bootstrap()` does that once, `fetch_daily_prices()`
replays the captured credentials as plain HTTP for as many queries as you want
within the token's lifetime.

IMPORTANT caveat baked into `fetch_daily_prices()`'s output: this calendar
mixes genuine AirAsia-operated fares (`aa_flight: True`) with third-party
Kiwi.com resold fares (`aa_flight: False`) to keep every day populated with
*some* price. On thin routes the Kiwi rows can be the large majority — e.g.
TPE-KUL was ~84% Kiwi across a 6-month window when this was last checked.
Comparing "AirAsia's price" against anything else should filter to
`aa_flight: True`, or the comparison is silently against a different seller.

Usage:
    python3 airasia.py TPE KUL 2026-10-01 2026-10-31
    python3 airasia.py TPE KUL 2026-10-01 2026-10-31 --all      # include Kiwi rows
    python3 airasia.py TPE KUL 2026-10-01 2026-10-31 --json
"""
import argparse
import json
import sys
from dataclasses import dataclass
from datetime import date, datetime

import httpx
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

LOWFARE_URL = "https://flights.airasia.com/fp/lfc/v1/lowfare"
HOME_URL = "https://www.airasia.com/en/gb"


@dataclass
class AirAsiaAuth:
    bearer_token: str
    channel_hash: str
    user_agent: str
    cookies: dict[str, str]


def bootstrap(headless: bool = True, timeout_ms: int = 45000) -> AirAsiaAuth:
    """Launch a throwaway browser, load the homepage, and harvest the JWT +
    channel_hash + Cloudflare clearance cookie that every lowfare call needs.

    The site fires its own /api/auth call unprompted on page load (no search
    needed) but channel_hash only appears as a *request* header on a search
    call, so we trigger one minimal TPE->KUL lookup to observe it.
    """
    captured: dict[str, str] = {}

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

        # Trigger one search so a lowfare request (and its channel_hash header) fires.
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

        cookies = {c["name"]: c["value"] for c in ctx.cookies()
                   if "airasia" in c["domain"]}
        ctx.close()
        browser.close()

    if "authorization" not in captured:
        raise RuntimeError("never saw a lowfare request — AirAsia may have changed its search flow")

    return AirAsiaAuth(
        bearer_token=captured["authorization"],
        channel_hash=captured["channel_hash"],
        user_agent=captured["user_agent"],
        cookies=cookies,
    )


def fetch_daily_prices(auth: AirAsiaAuth, origin: str, destination: str,
                        since: date, until: date, currency: str = "TWD") -> list[dict]:
    """Daily lowest fares `since`..`until` (max ~6 months per call in practice).

    Each row: {"date": date, "amount": float, "aa_flight": bool, "source": str}.
    `aa_flight=False` rows are Kiwi.com resales, not AirAsia's own inventory —
    see the module docstring before comparing these against another source.
    """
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
        timeout=20,
    )
    resp.raise_for_status()
    out = []
    for row in resp.json().get("data", []):
        out.append({
            "date": datetime.strptime(row["departureDate"], "%d/%m/%Y").date(),
            "amount": row["price"],
            "aa_flight": bool(row.get("aaFlight")),
            "source": row.get("airlineProfile", "?"),
        })
    out.sort(key=lambda r: r["date"])
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("origin")
    ap.add_argument("destination")
    ap.add_argument("since", help="YYYY-MM-DD")
    ap.add_argument("until", help="YYYY-MM-DD")
    ap.add_argument("--currency", default="TWD")
    ap.add_argument("--all", action="store_true", help="include Kiwi-resold rows, not just genuine AirAsia flights")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--headed", action="store_true", help="show the bootstrap browser window (debugging)")
    args = ap.parse_args()

    since = datetime.strptime(args.since, "%Y-%m-%d").date()
    until = datetime.strptime(args.until, "%Y-%m-%d").date()

    print("bootstrapping auth token...", file=sys.stderr)
    auth = bootstrap(headless=not args.headed)

    rows = fetch_daily_prices(auth, args.origin, args.destination, since, until, args.currency)
    if not args.all:
        rows = [r for r in rows if r["aa_flight"]]
        if not rows:
            print("no genuine AirAsia-operated fares in this window (route may be thin/seasonal) "
                  "— rerun with --all to see Kiwi-resold prices too", file=sys.stderr)
            sys.exit(1)

    if args.json:
        print(json.dumps(
            [{**r, "date": r["date"].isoformat()} for r in rows],
            ensure_ascii=False, indent=2,
        ))
    else:
        for r in rows:
            tag = "AirAsia" if r["aa_flight"] else f"resold/{r['source']}"
            print(f"{r['date'].isoformat()}  {r['amount']:>10,.0f} {args.currency}  ({tag})")


if __name__ == "__main__":
    main()
