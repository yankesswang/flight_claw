#!/usr/bin/env python3
"""Full-year price scan: TPE ↔ NRT/HND/KIX/ICN (both directions), 2026-04-20 to 2027-04-19.
Saves cheapest one-way price per route/date into flights.db.
Run analyze_vacations() after scan to find cheapest trip windows.
"""

import sys
import os
import random
import time
from datetime import date, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "flightclaw"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "flightclaw", "scripts"))

from database import TrackedFlight, PriceHistory, get_session, init_db
from sqlalchemy.orm import Session

from fli.models import (
    Airport, FlightSearchFilters, FlightSegment, MaxStops, PassengerInfo, SeatType, TripType,
)
from search_utils import search_with_currency

# TPE ⇄ each destination (both directions) scanned daily over a rolling year.
# 東京 NRT/HND, 大阪 KIX, 首爾 ICN, plus extended Japan coverage.
DESTINATIONS = [
    "NRT", "HND", "KIX", "ICN",
    "FUK", "OKA", "CTS", "NGO", "KOJ", "HIJ", "KMJ",
    "OIT", "TAK", "MYJ", "FSZ", "SDJ", "KMQ", "TOY",
]
DEST_LABELS = {
    "NRT": "東京成田", "HND": "東京羽田", "KIX": "大阪", "ICN": "首爾",
    "FUK": "福岡", "OKA": "沖繩那霸", "CTS": "札幌新千歲", "NGO": "名古屋",
    "KOJ": "鹿兒島", "HIJ": "廣島", "KMJ": "熊本", "OIT": "大分",
    "TAK": "高松", "MYJ": "松山", "FSZ": "靜岡", "SDJ": "仙台",
    "KMQ": "小松", "TOY": "富山",
}
# Rolling one-year window starting tomorrow. A fixed past START caused pydantic
# "Travel date cannot be in the past" errors once the calendar moved past it.
START = date.today() + timedelta(days=1)
END   = START + timedelta(days=364)
# Google Flights rate-limits aggressively (HTTP 429). 10 concurrent workers
# tripped it constantly; 3 keeps throughput while staying under the limit.
WORKERS = 3
KRW_TO_TWD = 0.0215
TRIP_DURATIONS = [3, 4, 5, 6, 7, 10]  # nights to evaluate


def all_dates(start: date, end: date):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def build_filters(origin: str, dest: str, travel_date: str) -> FlightSearchFilters:
    return FlightSearchFilters(
        trip_type=TripType.ONE_WAY,
        passenger_info=PassengerInfo(adults=1),
        flight_segments=[FlightSegment(
            departure_airport=[[Airport[origin], 0]],
            arrival_airport=[[Airport[dest], 0]],
            travel_date=travel_date,
        )],
        seat_type=SeatType.ECONOMY,
        stops=MaxStops.ANY,
    )


def fetch_cheapest(origin: str, dest: str, travel_date: str):
    # Stagger concurrent requests so the worker pool doesn't burst against
    # Google's endpoint all at once (helps avoid HTTP 429).
    time.sleep(random.uniform(0.2, 1.0))
    filters = build_filters(origin, dest, travel_date)
    try:
        results, currency = search_with_currency(filters, top_n=1)
        if not results:
            return origin, dest, travel_date, None, None, currency
        item = results[0]
        flight = item[0] if isinstance(item, tuple) else item
        if isinstance(flight, tuple):
            flight = flight[0]
        price = getattr(flight, "price", None)
        airline = None
        if hasattr(flight, "legs") and flight.legs:
            airline = getattr(flight.legs[0].airline, "name", None) or getattr(flight.legs[0].airline, "value", None)
        return origin, dest, travel_date, price, airline, currency
    except Exception:
        return origin, dest, travel_date, None, None, "KRW"


def flight_id_for(origin: str, dest: str, date_str: str) -> str:
    return f"{origin}-{dest}-{date_str}-OW"


def upsert_result(session: Session, origin, dest, date_str, price, airline, currency):
    fid = flight_id_for(origin, dest, date_str)
    tf = session.get(TrackedFlight, fid)
    if tf is None:
        tf = TrackedFlight(
            id=fid,
            origin=origin,
            destination=dest,
            date=date_str,
            cabin="ECONOMY",
            stops="ANY",
            currency=currency or "KRW",
            added_at=datetime.now(timezone.utc),
        )
        session.add(tf)
        session.flush()

    ph = PriceHistory(
        flight_id=fid,
        timestamp=datetime.now(timezone.utc),
        best_price=price,
        airline=airline,
    )
    session.add(ph)
    session.commit()


def to_twd(price, currency):
    if price is None:
        return None
    if currency == "KRW":
        return round(price * KRW_TO_TWD)
    return round(price)


def analyze_vacations(session: Session, top_n: int = 20):
    """Find cheapest round-trip vacation windows by pairing outbound + return prices."""

    # Load all one-way prices into memory: {(origin, dest, date_str) -> (price, currency, airline)}
    rows = (
        session.query(TrackedFlight, PriceHistory)
        .join(PriceHistory, PriceHistory.flight_id == TrackedFlight.id)
        .filter(TrackedFlight.id.like("%-OW"))
        .filter(PriceHistory.best_price.isnot(None))
        .all()
    )

    prices: dict[tuple, tuple] = {}
    for tf, ph in rows:
        key = (tf.origin, tf.destination, tf.date)
        # Keep the most recently recorded price
        if key not in prices or ph.timestamp > prices[key][3]:
            prices[key] = (ph.best_price, tf.currency, ph.airline, ph.timestamp)

    results = []
    for dest in DESTINATIONS:
        for d in all_dates(START, END):
            out_key = ("TPE", dest, d.isoformat())
            if out_key not in prices:
                continue
            out_price, out_cur, out_airline, _ = prices[out_key]
            out_twd = to_twd(out_price, out_cur)
            if out_twd is None:
                continue

            for nights in TRIP_DURATIONS:
                ret_date = d + timedelta(days=nights)
                if ret_date > END:
                    break
                ret_key = (dest, "TPE", ret_date.isoformat())
                if ret_key not in prices:
                    continue
                ret_price, ret_cur, ret_airline, _ = prices[ret_key]
                ret_twd = to_twd(ret_price, ret_cur)
                if ret_twd is None:
                    continue

                total = out_twd + ret_twd
                results.append({
                    "dest": dest,
                    "depart": d.isoformat(),
                    "return": ret_date.isoformat(),
                    "nights": nights,
                    "out_twd": out_twd,
                    "ret_twd": ret_twd,
                    "total_twd": total,
                    "out_airline": out_airline,
                    "ret_airline": ret_airline,
                })

    results.sort(key=lambda x: x["total_twd"])

    dest_labels = DEST_LABELS

    print(f"\n{'='*80}")
    print(f"最便宜假期組合 TOP {top_n}  （單程+單程，台幣）")
    print(f"{'='*80}")
    print(f"{'#':>3} {'目的地':<8} {'出發':>10} {'回程':>10} {'天數':>4} {'去程':>8} {'回程':>8} {'總計':>8}  航空")
    print(f"{'-'*80}")

    seen = set()
    rank = 0
    for r in results:
        # Deduplicate same dest+depart+return combos (different nights already unique)
        key = (r["dest"], r["depart"], r["return"])
        if key in seen:
            continue
        seen.add(key)
        rank += 1
        if rank > top_n:
            break
        label = dest_labels.get(r["dest"], r["dest"])
        airlines = f"{r['out_airline'] or '?'} / {r['ret_airline'] or '?'}"
        print(f"{rank:>3} {label:<8} {r['depart']:>10} {r['return']:>10} {r['nights']:>3}晚 "
              f"{r['out_twd']:>7,} {r['ret_twd']:>7,} {r['total_twd']:>7,}  {airlines}")

    # Per-destination summary
    print(f"\n{'='*80}")
    print("各目的地最便宜來回（最佳天數）")
    print(f"{'='*80}")
    for dest in DESTINATIONS:
        dest_results = [r for r in results if r["dest"] == dest]
        if not dest_results:
            continue
        best = dest_results[0]
        label = dest_labels.get(dest, dest)
        print(f"  {label:<8} {best['depart']} → {best['return']} ({best['nights']}晚)  "
              f"NT${best['total_twd']:,}  ({best['out_airline'] or '?'} / {best['ret_airline'] or '?'})")

    # Monthly cheapest summary
    print(f"\n{'='*80}")
    print("每月最便宜來回（任意目的地）")
    print(f"{'='*80}")
    monthly: dict[str, dict] = {}
    for r in results:
        m = r["depart"][:7]
        if m not in monthly or r["total_twd"] < monthly[m]["total_twd"]:
            monthly[m] = r
    for m in sorted(monthly):
        r = monthly[m]
        label = dest_labels.get(r["dest"], r["dest"])
        print(f"  {m}  {label:<8} {r['depart']} ~ {r['return']} ({r['nights']}晚)  NT${r['total_twd']:,}")


def scan(session: Session):
    """Scan both outbound (TPE→dest) and return (dest→TPE) for all dates."""
    today_str = date.today().isoformat()
    already_scanned = set()
    existing = session.query(PriceHistory.flight_id, PriceHistory.timestamp).all()
    for fid, ts in existing:
        if ts and ts.date().isoformat() == today_str:
            already_scanned.add(fid)

    tasks = []
    for d in all_dates(START, END):
        ds = d.isoformat()
        for dest in DESTINATIONS:
            # Outbound: TPE → dest
            if flight_id_for("TPE", dest, ds) not in already_scanned:
                tasks.append(("TPE", dest, ds))
            # Return: dest → TPE
            if flight_id_for(dest, "TPE", ds) not in already_scanned:
                tasks.append((dest, "TPE", ds))

    total = len(tasks)
    print(f"Tasks to run: {total} (already done today: {len(already_scanned)})")
    if total == 0:
        return

    done = 0
    failed = 0

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(fetch_cheapest, orig, dest, ds): (orig, dest, ds) for orig, dest, ds in tasks}
        for future in as_completed(futures):
            orig, dest, ds, price, airline, currency = future.result()
            done += 1
            twd = to_twd(price, currency)
            status = f"NT${twd:,}" if twd else "N/A"
            if price is None:
                failed += 1
            upsert_result(session, orig, dest, ds, price, airline, currency)
            if done % 100 == 0 or done == total:
                print(f"  [{done}/{total}] {orig}→{dest} {ds} → {status}  (failed: {failed})")

    print(f"\nScan done. {done} routes, {failed} failed.")


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--analyze-only", action="store_true", help="Skip scan, just analyze existing data")
    parser.add_argument("--top", type=int, default=20, help="Top N vacation combos to show")
    args = parser.parse_args()

    init_db()
    session = get_session()

    if not args.analyze_only:
        scan(session)

    analyze_vacations(session, top_n=args.top)
    session.close()


if __name__ == "__main__":
    main()
