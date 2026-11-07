#!/usr/bin/env python3
"""Daily fares straight off Tigerair Taiwan's own booking site — no browser needed.

api-cms.tigerairtw.com/api/app/book/daily-prices is a plain, unauthenticated
JSON endpoint (no Akamai/Cloudflare in front of it, unlike every other carrier
in this directory) that returns up to a year of one-way daily lowest fares in
a single call. Found by watching network traffic while driving the real
booking form once; verified to also answer to a bare `curl`.

Usage:
    python3 tigerair.py TPE KIX 2026-10-01 2026-10-31
    python3 tigerair.py TPE KIX 2026-10-01 2026-10-31 --json
"""
import argparse
import json
import sys
from datetime import date, datetime

import httpx

API_URL = "https://api-cms.tigerairtw.com/api/app/book/daily-prices"


def fetch_daily_prices(origin: str, destination: str, since: date, until: date,
                        currency: str = "TWD") -> list[dict]:
    """One-way lowest fare per day, `since`..`until` inclusive.

    Returns a list of {"date": date, "amount": float}, sorted by date.
    Raises httpx.HTTPStatusError if the endpoint ever starts requiring auth.
    """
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
        timeout=20,
    )
    resp.raise_for_status()
    out = []
    for row in resp.json().get("data", []):
        out.append({
            "date": datetime.strptime(row["date"], "%Y-%m-%d").date(),
            "amount": row["amount"],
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
    ap.add_argument("--json", action="store_true", help="emit JSON instead of a table")
    args = ap.parse_args()

    since = datetime.strptime(args.since, "%Y-%m-%d").date()
    until = datetime.strptime(args.until, "%Y-%m-%d").date()
    rows = fetch_daily_prices(args.origin, args.destination, since, until, args.currency)

    if not rows:
        print("no fares returned — check the airport codes / date range", file=sys.stderr)
        sys.exit(1)

    if args.json:
        print(json.dumps([{"date": r["date"].isoformat(), "amount": r["amount"]} for r in rows],
                          ensure_ascii=False, indent=2))
    else:
        for r in rows:
            print(f"{r['date'].isoformat()}  {r['amount']:>10,.0f} {args.currency}")


if __name__ == "__main__":
    main()
