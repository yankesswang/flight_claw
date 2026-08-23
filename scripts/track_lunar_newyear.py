#!/usr/bin/env python3
"""Create 過年 (Lunar New Year) holiday tracking targets for global destinations.

Mirrors track_europe_christmas.py but for the 「過年」board and a global set of
long-haul destinations (歐洲 / 東南亞 / 北美 …), across the same six depart/return
combos already used by the Japan entries on this board.

Default behavior only creates/updates tracked rows in the local DB. Use
--scan-current-prices when you intentionally want to fetch live prices now (heavy:
48 dests × 6 combos ≈ 288 round-trip searches — expect Google rate-limiting).
"""

import argparse
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLIGHTCLAW = os.path.join(ROOT, "flightclaw")
SCRIPTS = os.path.join(FLIGHTCLAW, "scripts")
sys.path.insert(0, FLIGHTCLAW)
sys.path.insert(0, SCRIPTS)

import airports
import settings
from database import PriceHistory, TrackedFlight, get_session, init_db
from helpers import build_filters
from search_utils import cheapest_offer, offer_total, search_with_currency


BOARD = "過年"
ORIGIN = settings.home_origin()
CABIN = "ECONOMY"
STOPS = "ANY"

# Same six leave-window combos the Japan entries on this board already use, so the
# 過年 board stays internally consistent. (depart, return)
DATE_COMBOS = [
    ("2027-01-31", "2027-02-09"),
    ("2027-02-04", "2027-02-10"),
    ("2027-02-04", "2027-02-14"),
    ("2027-02-06", "2027-02-10"),
    ("2027-02-06", "2027-02-14"),
    ("2027-02-10", "2027-02-14"),
]

# Which continents this board covers. Japan is already tracked on this board, so
# it is excluded. Only the continent list is policy -- the airport codes behind
# each one come from the airports table, so this no longer has to be kept in
# sync with scan_fullyear by hand.
BOARD_REGIONS = ["歐洲", "東南亞", "北美"]


def flight_id(dest: str, depart: str, ret: str) -> str:
    return f"{ORIGIN}-{dest}-{depart}-RT-{ret}"


def booking_url(dest: str, depart: str, ret: str, currency: str | None) -> str:
    cur = (currency or "TWD").upper()
    flt = f"{ORIGIN}.{dest}.{depart}*{dest}.{ORIGIN}.{ret}"
    return f"https://www.google.com/travel/flights?hl=zh-TW&curr={cur}#flt={flt}"


def fetch_price(dest: str, depart: str, ret: str):
    filters = build_filters(ORIGIN, dest, depart, ret, CABIN, STOPS)
    results, currency = search_with_currency(filters, top_n=1)
    result, _token = cheapest_offer(results)
    if result is None:
        return None, None, currency
    outbound = result[0] if isinstance(result, tuple) else result
    airline = outbound.legs[0].airline.name if outbound.legs else None
    return offer_total(result), airline, currency


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--regions",
        help="只建立指定洲別，逗號分隔（例如: 歐洲,北美）。預設: " + "、".join(BOARD_REGIONS),
    )
    parser.add_argument(
        "--scan-current-prices",
        action="store_true",
        help="建立的同時抓即時價格（很重，會被 Google 限流）。",
    )
    args = parser.parse_args()

    init_db()

    regions = list(BOARD_REGIONS)
    if args.regions:
        regions = [r.strip() for r in args.regions.split(",") if r.strip()]
    try:
        # scan_default keeps this to the destinations the scan covers, which is
        # exactly the set the hardcoded dict used to list.
        targets = [
            (code, airports.name(code), region)
            for region in regions
            for code in airports.resolve(region, scan_default=True)
        ]
    except airports.UnknownScope as exc:
        raise SystemExit(f"未知洲別「{exc}」，可選: {'、'.join(airports.region_names())}")
    now = datetime.now(timezone.utc)
    added = updated = priced = failed = 0

    with get_session() as session:
        for dest, label, region in targets:
            for depart, ret in DATE_COMBOS:
                fid = flight_id(dest, depart, ret)
                tracked = session.get(TrackedFlight, fid)
                if tracked is None:
                    tracked = TrackedFlight(
                        id=fid,
                        origin=ORIGIN,
                        destination=dest,
                        date=depart,
                        return_date=ret,
                        cabin=CABIN,
                        stops=STOPS,
                        currency="TWD",
                        board=BOARD,
                        added_at=now,
                    )
                    session.add(tracked)
                    added += 1
                else:
                    tracked.board = BOARD
                    tracked.cabin = tracked.cabin or CABIN
                    tracked.stops = tracked.stops or STOPS
                    updated += 1

                if args.scan_current_prices:
                    try:
                        price, airline, currency = fetch_price(dest, depart, ret)
                        tracked.currency = currency or tracked.currency
                        if price is not None and price > 0:
                            session.add(PriceHistory(
                                flight_id=fid,
                                timestamp=now,
                                best_price=price,
                                airline=airline,
                                booking_url=booking_url(dest, depart, ret, currency),
                            ))
                            priced += 1
                            status = f"{price:,.0f} {currency}"
                        else:
                            status = "no valid result"
                    except Exception as exc:
                        failed += 1
                        status = f"error: {exc}"
                    print(f"{region} {label}({dest}) {depart}→{ret}: {status}")

        session.commit()

    print(
        f"board={BOARD} regions={regions} combos={len(DATE_COMBOS)} "
        f"added={added} updated={updated} priced={priced} failed={failed}"
    )


if __name__ == "__main__":
    main()
