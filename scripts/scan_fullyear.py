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
from datetime import date, datetime, time as datetime_time, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "flightclaw"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "flightclaw", "scripts"))

import airports
import fx
import settings
from database import TrackedFlight, PriceHistory, get_session, init_db
from sqlalchemy import func
from sqlalchemy.orm import Session

from fli.models import (
    Airport, DateSearchFilters, FlightSearchFilters, FlightSegment,
    MaxStops, PassengerInfo, SeatType, TripType,
)
from fli.search import SearchDates
from helpers import build_filters as build_roundtrip_filters
from flight_links import search_results_url
from official_price_check import official_booking_url, official_range
from search_utils import cheapest_offer, offer_total, search_with_currency

import oneway_sources
from env_config import env_int
from fetchers import install_fli_proxy_rotation

# fli's SearchDates (the price-graph call below) goes straight to fli's own HTTP
# client instead of through FetcherChain, and that is the bulk of scan traffic.
# Route it through the proxy pool too. No-op unless FLIGHTCLAW_PROXIES is set.
install_fli_proxy_rotation()

# Destinations scanned daily (TPE ⇄ each, both directions) over a rolling year.
# Names, regions and countries all come from the airports table (seeded from
# data/airports.csv) instead of a dict duplicated across five files; the
# `scan_default` flag marks the 98 destinations this scan has always covered.
# Scan one region at a time with --region to spread load and survive Google's
# rate-limiting -- 98 dests back-to-back is too heavy for a single run.
#
# These are looked up per call rather than at import: the airports table may not
# exist yet when this module loads, and init_db() runs in main().

# 2027 Lunar New Year + leave window from the uploaded calendar.
# User can travel as early as 1/29 and return as late as 2/14.
START = date(2027, 1, 29)
END   = date(2027, 2, 14)
# Google Flights rate-limits aggressively (HTTP 429). 10 concurrent workers
# tripped it constantly from a single IP; 3 keeps throughput while staying under
# the limit. That ceiling is per-exit-IP, so once FLIGHTCLAW_PROXIES spreads
# requests across a pool it can rise — set FLIGHTCLAW_SCAN_WORKERS to roughly
# 3 x (pool size) and watch for empty-response streaks in the log.
WORKERS = env_int("FLIGHTCLAW_SCAN_WORKERS", 3)
KRW_TO_TWD = 0.0215
TRIP_DURATIONS = list(range(9, 13))  # main long-holiday board: 9-12 nights
BACKUP_DURATIONS = [7, 8]
EXTENDED_DURATIONS = list(range(13, 17))
TAIPEI_TZ = ZoneInfo("Asia/Taipei")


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


# Currency requested from the fallback source. Deliberately NOT inherited from
# search_with_currency(): that returns "USD" both when it genuinely detected USD
# and when it simply had no data to decode a currency from, and the fallback only
# ever runs in the second case. Asking Google for TWD directly also skips a
# to_twd() conversion and the rate error that comes with it.
SCAN_CURRENCY = os.environ.get("FLIGHTCLAW_SCAN_CURRENCY", "TWD").upper()


def _oneway_fallback(origin: str, dest: str, travel_date: str):
    """Second opinion from fast-flights when fli comes back empty.

    fli and fast-flights hit different Google endpoints, so an empty answer from
    one is not an empty answer from the other — that is the whole reason this
    exists. Only safe for one-way rows; see oneway_sources for why round trips
    must not use it. Off unless FLIGHTCLAW_ONEWAY_FALLBACK=1.
    """
    if not oneway_sources.available():
        return None
    quote = oneway_sources.fetch_oneway_cheapest(
        origin, dest, travel_date, currency=SCAN_CURRENCY
    )
    if quote is None:
        return None
    return origin, dest, travel_date, quote.price, quote.airline, quote.currency


def fetch_cheapest(origin: str, dest: str, travel_date: str):
    # Stagger concurrent requests so the worker pool doesn't burst against
    # Google's endpoint all at once (helps avoid HTTP 429).
    time.sleep(random.uniform(0.2, 1.0))
    filters = build_filters(origin, dest, travel_date)
    try:
        results, currency = search_with_currency(filters, top_n=1)
        if not results:
            return (_oneway_fallback(origin, dest, travel_date)
                    or (origin, dest, travel_date, None, None, currency))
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
        return (_oneway_fallback(origin, dest, travel_date)
                or (origin, dest, travel_date, None, None, "KRW"))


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


def upsert_result(session: Session, origin, dest, date_str, price, airline, currency, provider=None):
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

    # An official-price win links to that airline's own filled-in search; the
    # Google Flights link would show a different price than the one saved.
    booking_url = (official_booking_url(provider, origin, dest, date_str)
                   or search_results_url(origin, dest, date_str, None, currency))
    # Freeze the observed currency and conversion on each quote. Dashboard
    # comparisons cannot safely use the route's mutable current currency.
    conversion = fx.convert(price, currency) if currency else None
    trusted_conversion = conversion is not None and conversion.fx_source != "unknown"
    ph = PriceHistory(
        flight_id=fid,
        timestamp=datetime.now(timezone.utc),
        best_price=price,
        airline=airline,
        booking_url=booking_url,
        price_provider=provider,
        currency=currency,
        price_twd=conversion.twd if trusted_conversion else None,
        fx_rate=conversion.rate if trusted_conversion else None,
        fx_source=conversion.fx_source if conversion else "unknown",
        source="rolling_scan",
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


def _latest_scan_start(session: Session) -> datetime | None:
    """Return midnight UTC for the latest OW scan's Taipei-local calendar day."""
    latest = (
        session.query(func.max(PriceHistory.timestamp))
        .join(TrackedFlight, PriceHistory.flight_id == TrackedFlight.id)
        .filter(TrackedFlight.id.like("%-OW"))
        .scalar()
    )
    if latest is None:
        return None
    latest_utc = latest.replace(tzinfo=timezone.utc) if latest.tzinfo is None else latest.astimezone(timezone.utc)
    local_day = latest_utc.astimezone(TAIPEI_TZ).date()
    local_midnight = datetime.combine(local_day, datetime_time.min, tzinfo=TAIPEI_TZ)
    return local_midnight.astimezone(timezone.utc).replace(tzinfo=None)


def _load_fresh_prices(session: Session, fresh_since: datetime | None = None):
    """Load only prices from one scan day so missing routes cannot reuse stale fares."""
    fresh_since = fresh_since or _latest_scan_start(session)
    if fresh_since is None:
        return {}, None

    rows = (
        session.query(TrackedFlight, PriceHistory)
        .join(PriceHistory, PriceHistory.flight_id == TrackedFlight.id)
        .filter(TrackedFlight.id.like("%-OW"))
        .filter(PriceHistory.timestamp >= fresh_since)
        .filter(PriceHistory.best_price.isnot(None))
        .filter(PriceHistory.best_price > 0)
        .all()
    )

    prices: dict[tuple, tuple] = {}
    for tf, ph in rows:
        key = (tf.origin, tf.destination, tf.date)
        if key not in prices or ph.timestamp > prices[key][3]:
            prices[key] = (ph.best_price, tf.currency, ph.airline, ph.timestamp)
    return prices, fresh_since


def _build_vacation_results(prices: dict, destinations: list[str], durations: list[int]):
    home = settings.home_origin()
    results = []
    for dest in destinations:
        for depart in all_dates(START, END):
            out_key = (home, dest, depart.isoformat())
            if out_key not in prices:
                continue
            out_price, out_cur, out_airline, _ = prices[out_key]
            out_twd = to_twd(out_price, out_cur)
            if out_twd is None:
                continue

            for nights in durations:
                return_date = depart + timedelta(days=nights)
                if return_date > END:
                    break
                ret_key = (dest, home, return_date.isoformat())
                if ret_key not in prices:
                    continue
                ret_price, ret_cur, ret_airline, _ = prices[ret_key]
                ret_twd = to_twd(ret_price, ret_cur)
                if ret_twd is None:
                    continue
                results.append({
                    "dest": dest,
                    "country": airports.country_of(dest) or airports.region_of(dest) or "其他",
                    "depart": depart.isoformat(),
                    "return": return_date.isoformat(),
                    "nights": nights,
                    "out_twd": out_twd,
                    "ret_twd": ret_twd,
                    "total_twd": out_twd + ret_twd,
                    "out_airline": out_airline,
                    "ret_airline": ret_airline,
                })
    return sorted(results, key=lambda item: (item["total_twd"], item["depart"], item["return"]))


def _best_per_destination(results: list[dict], top_n: int) -> list[dict]:
    best = []
    seen_destinations = set()
    for result in results:
        if result["dest"] in seen_destinations:
            continue
        seen_destinations.add(result["dest"])
        best.append(result)
        if len(best) >= top_n:
            break
    return best


def _print_board(title: str, results: list[dict], top_n: int) -> list[dict]:
    selected = _best_per_destination(results, top_n)
    print(f"\n{'='*88}")
    print(f"{title} TOP {top_n}（每個目的地一組；單程價格圖參考價）")
    print(f"{'='*88}")
    print(f"{'#':>3} {'目的地':<10} {'出發':>10} {'回程':>10} {'晚數':>4} {'去程':>9} {'回程':>9} {'合計':>9}")
    if not selected:
        print("  本次掃描沒有同日、雙向完整的新鮮資料。")
        return []
    for rank, result in enumerate(selected, 1):
        label = airports.name(result["dest"])
        print(
            f"{rank:>3} {label:<10} {result['depart']:>10} {result['return']:>10} "
            f"{result['nights']:>3}晚 {result['out_twd']:>8,} {result['ret_twd']:>8,} "
            f"{result['total_twd']:>8,}"
        )
    return selected


def _validate_round_trip(result: dict) -> dict:
    """Validate a price-graph candidate with an exact round-trip flight search."""
    filters = build_roundtrip_filters(
        settings.home_origin(), result["dest"], result["depart"], result["return"],
        "ECONOMY", "ANY",
    )
    offers, currency = search_with_currency(filters, top_n=1)
    offer, _token = cheapest_offer(offers)
    if offer is None:
        return {**result, "validated": False, "validation_error": "查無可訂來回票"}
    outbound = offer[0] if isinstance(offer, tuple) else offer
    price = offer_total(offer)
    airline = outbound.legs[0].airline.name if outbound.legs else None
    return {
        **result,
        "validated": True,
        "validated_twd": to_twd(price, currency),
        "validated_currency": currency,
        "validated_airline": airline,
    }


def _print_validated_candidates(country: str, candidates: list[dict], validate_top: int):
    if validate_top <= 0 or not candidates:
        return []
    candidates = candidates[:validate_top]
    validated_results = []
    failures = []
    print(f"\n正在驗證 {country}主榜前 {len(candidates)} 名的真正來回票…")
    for index, candidate in enumerate(candidates):
        try:
            validated = _validate_round_trip(candidate)
            if validated["validated"]:
                validated_results.append(validated)
            else:
                failures.append((candidate, validated["validation_error"]))
        except Exception as exc:
            failures.append((candidate, str(exc)))
        if index < len(candidates) - 1:
            time.sleep(random.uniform(0.8, 1.5))

    validated_results.sort(key=lambda item: item["validated_twd"])
    print(f"\n{country}正式主榜（真正來回票驗證價）")
    print("-" * 88)
    for rank, result in enumerate(validated_results, 1):
        print(
            f"{rank:>3} {airports.name(result['dest']):<10} "
            f"{result['depart']}→{result['return']} {result['nights']:>2}晚  "
            f"NT${result['validated_twd']:,} ({result['validated_airline'] or '?'})"
        )
    if not validated_results:
        print("  本次沒有成功驗證的可訂來回票。")
    for candidate, error in failures:
        print(f"  ⚠ {airports.name(candidate['dest'])} 未列榜：{error}")
    return validated_results


def analyze_vacations(
    session: Session,
    top_n: int = 10,
    destinations: list[str] | None = None,
    fresh_since: datetime | None = None,
    validate_top: int = 0,
):
    """Build fresh, destination-deduplicated long-holiday boards."""
    destinations = airports.codes(scan_default=True) if destinations is None else destinations
    prices, fresh_since = _load_fresh_prices(session, fresh_since=fresh_since)
    if fresh_since is None:
        print("沒有單程掃描資料可分析。")
        return
    local_day = fresh_since.replace(tzinfo=timezone.utc).astimezone(TAIPEI_TZ).date()
    print(f"\n榜單資料日：{local_day.isoformat()}（去回程都必須為本日新資料）")

    duration_groups = [
        ("主榜 9-12 晚", TRIP_DURATIONS),
        ("短版備選 7-8 晚", BACKUP_DURATIONS),
        ("特長假備選 13-16 晚", EXTENDED_DURATIONS),
    ]
    destination_set = set(destinations)
    japan = set(airports.resolve("日本", scan_default=True))
    korea = set(airports.resolve("韓國", scan_default=True))
    if destination_set == japan:
        scope_label = "日本"
    elif destination_set == korea:
        scope_label = "韓國"
    elif destination_set == japan | korea:
        scope_label = "日本＋韓國"
    else:
        scope_label = "全球"

    main_candidates = []
    for title, durations in duration_groups:
        results = _build_vacation_results(prices, destinations, durations)
        selected = _print_board(f"{scope_label} {title}", results, top_n)
        if durations == TRIP_DURATIONS:
            main_candidates = selected

    _print_validated_candidates(scope_label, main_candidates, validate_top)


def scan(session: Session, destinations=None):
    """Scan both directions (TPE↔dest) for the selected holiday window.

    Each route is ONE fetch_date_prices() call covering the window (~6 internal
    requests), instead of N separate per-date searches. ~85 global dests × 2
    directions ≈ 170 routes ≈ ~1k requests/day total (vs ~60k with per-date
    scanning). Use --region to scan one continent at a time if rate-limited.

    destinations: optional subset of the scanned set (e.g. one region's airports).
    """
    dests = airports.codes(scan_default=True) if destinations is None else destinations
    home = settings.home_origin()
    routes = []
    for dest in dests:
        routes.append((home, dest))   # outbound
        routes.append((dest, home))   # return

    total = len(routes)
    print(f"Routes to scan: {total} (price-graph mode, ~6 calls each)")

    done = 0
    failed_routes = 0
    stored = 0

    won_official = 0

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(fetch_date_prices, o, d): (o, d) for o, d in routes}
        for future in as_completed(futures):
            orig, dest, prices = future.result()
            done += 1
            if prices is None:
                failed_routes += 1
                print(f"  [{done}/{total}] {orig}→{dest} → ERROR")
                continue

            # One extra call per route (not per date) for Tigerair/AirAsia's own
            # daily-fare data over the same window — cheap, best-effort, and the
            # whole reason it exists is that Google's price-graph sometimes
            # misses an airline's own promo fare buckets. China Airlines is
            # deliberately not here; see official_price_check's module docstring.
            official = official_range(orig, dest, START, END)

            for date_str, price, currency in prices:
                write_price, write_currency, provider = price, currency, None
                official_hit = official.get(_parse_date(date_str))
                if official_hit is not None and (not _valid_price(price) or official_hit[0] < to_twd(price, currency)):
                    write_price, write_currency, provider = official_hit[0], "TWD", official_hit[1]
                    won_official += 1
                if upsert_result(session, orig, dest, date_str, write_price, None, write_currency, provider):
                    stored += 1
            twd_lo = min((to_twd(p, c) for _, p, c in prices if _valid_price(p)), default=None)
            cheapest = f"最低 NT${twd_lo:,}" if twd_lo else "無價格"
            print(f"  [{done}/{total}] {orig}→{dest} → {len(prices)} 天 ({cheapest})")

    if won_official:
        print(f"官網直查（虎航/AirAsia）比 Google 便宜並勝出：{won_official} 筆")

    print(f"\nScan done. {done} routes, {failed_routes} failed, {stored:,} date-prices stored.")


def main():
    import argparse
    global START, END, TRIP_DURATIONS

    parser = argparse.ArgumentParser()
    parser.add_argument("--analyze-only", action="store_true", help="Skip scan, just analyze existing data")
    parser.add_argument("--top", type=int, default=10, help="每個國家榜單最多顯示幾個目的地")
    # Scope values are validated against the airports table after init_db(); the
    # help text stays static so --help works before the DB exists.
    parser.add_argument("--countries", default="全球",
                        help="掃描範圍，逗號分隔。可用 全球／區域／國家／自訂群組／IATA 代碼（例：日本、東北亞,泰國）")
    parser.add_argument("--region", help="進階覆寫：只掃描指定區域，逗號分隔（例：東北亞,歐洲）")
    parser.add_argument("--scan-only", action="store_true", help="只掃描不分析 (分區批次掃描時用)")
    parser.add_argument("--validate-top", type=int, default=10, help="主榜前 N 名再查真正來回票；設 0 可停用")
    parser.add_argument("--start", default=START.isoformat(), help="掃描開始日期 YYYY-MM-DD，預設 2027 春節特休 1/29")
    parser.add_argument("--end", default=END.isoformat(), help="掃描結束日期 YYYY-MM-DD，預設 2027 春節特休 2/14")
    parser.add_argument("--nights", default=",".join(str(n) for n in TRIP_DURATIONS), help="主榜晚數，逗號分隔；預設 9-12")
    args = parser.parse_args()

    START = _parse_date(args.start)
    END = _parse_date(args.end)
    if END < START:
        raise SystemExit("--end 不能早於 --start")
    try:
        TRIP_DURATIONS = sorted({int(n) for n in args.nights.split(",") if n.strip()})
    except ValueError as exc:
        raise SystemExit("--nights 必須是逗號分隔數字，例如 9,10,11,12") from exc
    if not TRIP_DURATIONS or any(nights < 1 or nights > 16 for nights in TRIP_DURATIONS):
        raise SystemExit("--nights 必須包含 1-16 之間的晚數")
    if args.validate_top < 0:
        raise SystemExit("--validate-top 不能小於 0")
    print(
        f"掃描區間：{START.isoformat()} → {END.isoformat()}；"
        f"主榜晚數：{TRIP_DURATIONS}；短版：{BACKUP_DURATIONS}；特長假：{EXTENDED_DURATIONS}"
    )

    init_db()
    session = get_session()

    # scan_default keeps the scanned set identical to the hardcoded list this
    # replaced, even though the airports table now knows about more airports.
    scopes = [scope.strip() for scope in args.countries.split(",") if scope.strip()]
    try:
        dests = airports.resolve(*scopes, scan_default=True)
    except airports.UnknownScope as exc:
        session.close()
        raise SystemExit(f"未知範圍「{exc}」，可選: {airports.scope_help()}")
    if not dests:
        session.close()
        raise SystemExit(f"範圍 {scopes} 沒有對應到任何掃描目的地")
    if airports.ALL in scopes:
        scopes = [airports.ALL]
    print(f"掃描範圍：{scopes} → {len(dests)} 個目的地、{len(dests) * 2} 條方向航線")

    if args.region:
        regs = [r.strip() for r in args.region.split(",") if r.strip()]
        try:
            dests = airports.resolve(*regs, scan_default=True)
        except airports.UnknownScope as exc:
            print(f"未知區域「{exc}」，可選: {'、'.join(airports.region_names())}")
            session.close()
            return
        print(f"區域參數覆寫國家設定：{regs} → {len(dests)} 個目的地")

    scan_started_at = None
    if not args.analyze_only:
        scan_started_at = datetime.now(timezone.utc).replace(tzinfo=None)
        scan(session, destinations=dests)

    if not args.scan_only:
        analyze_vacations(
            session,
            top_n=args.top,
            destinations=dests,
            fresh_since=scan_started_at,
            validate_top=args.validate_top,
        )
    session.close()


if __name__ == "__main__":
    main()
