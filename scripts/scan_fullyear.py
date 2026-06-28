#!/usr/bin/env python3
"""Holiday-window price scan: TPE ↔ destinations, both directions.

Uses the Google Flights price-graph API (SearchDates) to get every date's
cheapest one-way price in a focused date window, then saves them into flights.db.
Run analyze_vacations() to find cheapest trip windows.
"""

import sys
import os
import json as _json
import random
import time
import urllib.request
from datetime import date, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "flightclaw"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "flightclaw", "scripts"))

from database import TrackedFlight, PriceHistory, get_session, init_db
from sqlalchemy.orm import Session

from fli.models import (
    Airport, DateSearchFilters, FlightSearchFilters, FlightSegment,
    MaxStops, PassengerInfo, SeatType, TripType,
)
from fli.search import SearchDates
from search_utils import search_with_currency

# Destinations scanned daily (TPE ⇄ each, both directions) over a rolling year,
# organised by region. Scan one region at a time with --region to spread load and
# survive Google's rate-limiting (47 dests = ~34k requests/day is too heavy for a
# single back-to-back run). Edit a city by adding/removing it from its region.
REGIONS = {
    "東北亞": {
        "NRT": "東京成田", "HND": "東京羽田", "KIX": "大阪", "ICN": "首爾",
        "FUK": "福岡", "OKA": "沖繩那霸", "CTS": "札幌新千歲", "NGO": "名古屋",
        "KOJ": "鹿兒島", "HIJ": "廣島", "KMJ": "熊本", "OIT": "大分",
        "TAK": "高松", "MYJ": "松山", "FSZ": "靜岡", "SDJ": "仙台",
        "KMQ": "小松", "TOY": "富山",
    },
    "東南亞": {
        "BKK": "曼谷", "SIN": "新加坡", "KUL": "吉隆坡", "HAN": "河內",
        "SGN": "胡志明", "MNL": "馬尼拉", "DPS": "峇里島", "HKT": "普吉",
    },
    "南亞中東": {
        "DEL": "德里", "BOM": "孟買", "CMB": "可倫坡", "MLE": "馬爾地夫",
        "KTM": "加德滿都", "DXB": "杜拜", "DOH": "多哈", "AUH": "阿布達比",
        "IST": "伊斯坦堡", "TLV": "特拉維夫",
    },
    "北美": {
        "LAX": "洛杉磯", "SFO": "舊金山", "JFK": "紐約", "SEA": "西雅圖",
        "YVR": "溫哥華", "YYZ": "多倫多", "HNL": "檀香山",
    },
    "大洋洲": {
        "SYD": "雪梨", "MEL": "墨爾本", "BNE": "布里斯本", "AKL": "奧克蘭",
    },
}
DEST_LABELS = {code: lbl for cities in REGIONS.values() for code, lbl in cities.items()}
REGION_OF = {code: reg for reg, cities in REGIONS.items() for code in cities}
DESTINATIONS = list(DEST_LABELS.keys())
# 2027 Lunar New Year + leave window from the uploaded calendar.
# User can travel as early as 1/29 and return as late as 2/14.
START = date(2027, 1, 29)
END   = date(2027, 2, 14)
# Google Flights rate-limits aggressively (HTTP 429). 10 concurrent workers
# tripped it constantly; 3 keeps throughput while staying under the limit.
WORKERS = 3
KRW_TO_TWD = 0.0215
TRIP_DURATIONS = list(range(3, 17))  # 3-16 nights, capped by START/END


def all_dates(start: date, end: date):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def _parse_date(value: str) -> date:
    return date.fromisoformat(value)


def _valid_price(price) -> bool:
    return price is not None and price > 0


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


def build_date_filters(origin: str, dest: str, from_date: str, to_date: str) -> DateSearchFilters:
    return DateSearchFilters(
        trip_type=TripType.ONE_WAY,
        passenger_info=PassengerInfo(adults=1),
        flight_segments=[FlightSegment(
            departure_airport=[[Airport[origin], 0]],
            arrival_airport=[[Airport[dest], 0]],
            travel_date=from_date,
        )],
        stops=MaxStops.ANY,
        seat_type=SeatType.ECONOMY,
        from_date=from_date,
        to_date=to_date,
    )


_DATE_CHUNK = 60  # days per price-graph call (Google caps at 61)


def _dateprice_to_iso(dp_date):
    """fli's DatePrice.date is a 1-tuple of datetime; normalise to 'YYYY-MM-DD'."""
    raw = dp_date[0] if isinstance(dp_date, (tuple, list)) else dp_date
    d = raw.date() if hasattr(raw, "date") else raw
    return d.isoformat() if hasattr(d, "isoformat") else str(d)[:10]


def fetch_date_prices(origin: str, dest: str):
    """Fetch the cheapest one-way price for every date in the selected window.

    Chunks the year manually into ≤61-day windows and tolerates individual chunk
    failures, so one rate-limited chunk doesn't lose the whole year. Returns
    (origin, dest, prices) with prices = list of (date_str, price, currency), or
    None only if every chunk failed. The price graph gives date+price only (no
    airline); airline/times are fetched on demand by the portal detail endpoint.
    """
    time.sleep(random.uniform(0.2, 1.0))  # stagger workers
    searcher = SearchDates()
    prices = []
    got_any = False
    chunk_start = START
    while chunk_start <= END:
        chunk_end = min(chunk_start + timedelta(days=_DATE_CHUNK), END)
        try:
            filters = build_date_filters(origin, dest, chunk_start.isoformat(), chunk_end.isoformat())
            results = searcher.search(filters)
            got_any = True
            for dp in (results or []):
                if _valid_price(dp.price):
                    prices.append((_dateprice_to_iso(dp.date), dp.price, getattr(dp, "currency", None)))
        except Exception:
            pass  # tolerate a failed chunk; keep the rest
        chunk_start = chunk_end + timedelta(days=1)
    if not got_any:
        return origin, dest, None
    return origin, dest, prices


def flight_id_for(origin: str, dest: str, date_str: str) -> str:
    return f"{origin}-{dest}-{date_str}-OW"


def upsert_result(session: Session, origin, dest, date_str, price, airline, currency):
    if not _valid_price(price):
        return False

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
            currency=currency or "TWD",
            added_at=datetime.now(timezone.utc),
        )
        session.add(tf)
        session.flush()
    else:
        tf.currency = currency or "TWD"

    ph = PriceHistory(
        flight_id=fid,
        timestamp=datetime.now(timezone.utc),
        best_price=price,
        airline=airline,
    )
    session.add(ph)
    session.commit()
    return True


# 1 foreign unit = X TWD. Static fallback used only when the live fetch fails.
_TWD_RATES_FALLBACK = {
    "TWD": 1.0, "USD": 32.0, "EUR": 35.0, "GBP": 41.0, "JPY": 0.21,
    "KRW": 0.024, "CNY": 4.4, "HKD": 4.1, "SGD": 23.6, "THB": 0.88,
    "AUD": 21.0, "NZD": 19.0, "CAD": 23.0, "INR": 0.38, "VND": 0.0013,
    "IDR": 0.0020, "MYR": 6.8, "PHP": 0.55, "AED": 8.7, "QAR": 8.8,
    "LKR": 0.11, "NPR": 0.24, "TRY": 0.95, "ILS": 8.6,
}

_fx_cache: dict = {}
_fx_fetched_at: float = 0.0
_FX_TTL = 3600  # refresh live rates hourly


def get_twd_rates() -> dict:
    """Live exchange rates where 1 foreign unit = X TWD (1h cache).

    Fetches from open.er-api.com; falls back to the static table only if the
    network call fails or hasn't populated the cache yet.
    """
    global _fx_cache, _fx_fetched_at
    if _fx_cache and (time.time() - _fx_fetched_at) < _FX_TTL:
        return _fx_cache
    try:
        req = urllib.request.Request(
            "https://open.er-api.com/v6/latest/TWD",
            headers={"User-Agent": "flightclaw/1.0"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = _json.loads(resp.read())
        if data.get("result") == "success":
            # rates give 1 TWD = X foreign → invert to 1 foreign = X TWD
            _fx_cache = {k: 1 / v for k, v in data["rates"].items() if v}
            _fx_fetched_at = time.time()
    except Exception:
        pass  # keep stale cache or fall back below
    if not _fx_cache:
        _fx_cache = dict(_TWD_RATES_FALLBACK)
        _fx_fetched_at = time.time()
    return _fx_cache


def to_twd(price, currency):
    if not _valid_price(price):
        return None
    currency = (currency or "TWD").upper()
    # Google's price-graph sometimes mislabels small TWD values as KRW; a genuine
    # KRW fare is ≥100k, so treat small "KRW" amounts as TWD already. (Mirrors api.py.)
    if currency == "TWD" or (currency == "KRW" and price < 100000):
        return round(price)
    rate = get_twd_rates().get(currency)
    if not rate:
        return round(price)  # unknown currency: assume already TWD-ish
    return round(price * rate)


def analyze_vacations(session: Session, top_n: int = 20):
    """Find cheapest round-trip vacation windows by pairing outbound + return prices."""

    # Load all one-way prices into memory: {(origin, dest, date_str) -> (price, currency, airline)}
    rows = (
        session.query(TrackedFlight, PriceHistory)
        .join(PriceHistory, PriceHistory.flight_id == TrackedFlight.id)
        .filter(TrackedFlight.id.like("%-OW"))
        .filter(PriceHistory.best_price.isnot(None))
        .filter(PriceHistory.best_price > 0)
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


def scan(session: Session, destinations=None):
    """Scan both directions (TPE↔dest) for the whole year using the price-graph API.

    Each route is ONE fetch_date_prices() call covering all 365 days (~6 internal
    requests), instead of 365 separate per-date searches. 47 dests × 2 directions
    ≈ 94 routes ≈ 564 requests/day total (vs ~34k with per-date scanning).

    destinations: optional subset of DESTINATIONS (e.g. one region's airports).
    """
    dests = destinations or DESTINATIONS
    routes = []
    for dest in dests:
        routes.append(("TPE", dest))   # outbound
        routes.append((dest, "TPE"))   # return

    total = len(routes)
    print(f"Routes to scan: {total} (price-graph mode, ~6 calls each)")

    done = 0
    failed_routes = 0
    stored = 0

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(fetch_date_prices, o, d): (o, d) for o, d in routes}
        for future in as_completed(futures):
            orig, dest, prices = future.result()
            done += 1
            if prices is None:
                failed_routes += 1
                print(f"  [{done}/{total}] {orig}→{dest} → ERROR")
                continue
            for date_str, price, currency in prices:
                if upsert_result(session, orig, dest, date_str, price, None, currency):
                    stored += 1
            twd_lo = min((to_twd(p, c) for _, p, c in prices if _valid_price(p)), default=None)
            cheapest = f"最低 NT${twd_lo:,}" if twd_lo else "無價格"
            print(f"  [{done}/{total}] {orig}→{dest} → {len(prices)} 天 ({cheapest})")

    print(f"\nScan done. {done} routes, {failed_routes} failed, {stored:,} date-prices stored.")


def main():
    import argparse
    global START, END, TRIP_DURATIONS

    parser = argparse.ArgumentParser()
    parser.add_argument("--analyze-only", action="store_true", help="Skip scan, just analyze existing data")
    parser.add_argument("--top", type=int, default=20, help="Top N vacation combos to show")
    parser.add_argument("--region", help="只掃描指定區域，逗號分隔 (例如: 東南亞,北美)。可選: " + "、".join(REGIONS))
    parser.add_argument("--scan-only", action="store_true", help="只掃描不分析 (分區批次掃描時用)")
    parser.add_argument("--start", default=START.isoformat(), help="掃描開始日期 YYYY-MM-DD，預設 2027 春節特休 1/29")
    parser.add_argument("--end", default=END.isoformat(), help="掃描結束日期 YYYY-MM-DD，預設 2027 春節特休 2/14")
    parser.add_argument("--nights", default=",".join(str(n) for n in TRIP_DURATIONS), help="分析晚數，逗號分隔；預設 3-16")
    args = parser.parse_args()

    START = _parse_date(args.start)
    END = _parse_date(args.end)
    if END < START:
        raise SystemExit("--end 不能早於 --start")
    try:
        TRIP_DURATIONS = sorted({int(n) for n in args.nights.split(",") if n.strip()})
    except ValueError as exc:
        raise SystemExit("--nights 必須是逗號分隔數字，例如 3,4,5") from exc
    print(f"掃描區間：{START.isoformat()} → {END.isoformat()}；分析晚數：{TRIP_DURATIONS[0]}-{TRIP_DURATIONS[-1]} 晚")

    init_db()
    session = get_session()

    dests = None
    if args.region:
        regs = [r.strip() for r in args.region.split(",") if r.strip()]
        unknown = [r for r in regs if r not in REGIONS]
        if unknown:
            print(f"未知區域 {unknown}，可選: {list(REGIONS)}")
            session.close()
            return
        dests = [code for r in regs for code in REGIONS[r]]
        print(f"只掃描區域 {regs} → {len(dests)} 個目的地")

    if not args.analyze_only:
        scan(session, destinations=dests)

    if not args.scan_only:
        analyze_vacations(session, top_n=args.top)
    session.close()


if __name__ == "__main__":
    main()
