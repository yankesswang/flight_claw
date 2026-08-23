#!/usr/bin/env python3
"""Search TPE->NRT (or TYO) on 2026-05-20, one-way, all flights with times."""

import json
from fli.models import Airport, FlightSearchFilters, FlightSegment, MaxStops, PassengerInfo, SeatType
from fli.models.google_flights.base import TripType
from playwright.sync_api import sync_playwright

BASE_URL = (
    "https://www.google.com/_/FlightsFrontendUi/data/"
    "travel.frontend.flights.FlightsFrontendService/GetShoppingResults"
)


def build_filters(origin, dest, date):
    return FlightSearchFilters(
        trip_type=TripType.ONE_WAY,
        passenger_info=PassengerInfo(adults=1),
        flight_segments=[FlightSegment(
            departure_airport=[[Airport[origin], 0]],
            arrival_airport=[[Airport[dest], 0]],
            travel_date=date,
        )],
        seat_type=SeatType.ECONOMY,
        stops=MaxStops.ANY,
    )


def fetch_raw(filters):
    encoded = filters.encode()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(locale="en-US", timezone_id="Asia/Taipei")
        page = ctx.new_page()
        page.goto("https://www.google.com/travel/flights?hl=en", wait_until="domcontentloaded")
        page.wait_for_timeout(1500)
        resp = ctx.request.post(
            BASE_URL,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Referer": "https://www.google.com/travel/flights",
            },
            data=f"f.req={encoded}",
        )
        body = resp.text()
        browser.close()
    return body


def parse_body(body):
    """Extract raw flight entries from response body."""
    flights = []
    chunks = []
    for line in body.lstrip(")]}'\n").strip().split("\n"):
        if line.strip():
            try:
                chunks.append(json.loads(line))
            except Exception:
                pass

    for chunk in chunks:
        if not isinstance(chunk, list):
            continue
        for item in chunk:
            if not (isinstance(item, list) and len(item) >= 3 and item[0] == "wrb.fr"):
                continue
            if not isinstance(item[2], str):
                continue
            try:
                inner = json.loads(item[2])
                for idx in [2, 3]:
                    if idx >= len(inner) or not isinstance(inner[idx], list):
                        continue
                    bucket = inner[idx]
                    if not bucket or not isinstance(bucket[0], list):
                        continue
                    flights.extend(bucket[0])
            except Exception:
                pass
    return flights


def fmt_time(t):
    if isinstance(t, list) and len(t) >= 2:
        return f"{t[0]:02d}:{t[1]:02d}"
    return "??"


def fmt_duration(mins):
    if not isinstance(mins, int):
        return "?h?m"
    return f"{mins//60}h{mins%60:02d}m"


def parse_flight(f):
    """
    Parse a raw flight entry. Structure:
      f[0]  = top-level flight info (single itinerary "leg"):
                [0] airline_code, [1] [airline_name],
                [2] [sub_segments...],  <- actual flight segments
                [3] origin, [4] dep_date, [5] dep_time,
                [6] dest,   [7] arr_date, [8] arr_time,
                [9] total_duration_mins
      f[1]  = [[None, price_int], booking_token]
    """
    try:
        leg = f[0]
        if not isinstance(leg, list) or len(leg) < 9:
            return None

        price_raw = None
        if isinstance(f[1], list) and isinstance(f[1][0], list) and len(f[1][0]) >= 2:
            price_raw = f[1][0][1]

        airline_name = leg[1][0] if isinstance(leg[1], list) and leg[1] else str(leg[0])
        origin      = leg[3] if isinstance(leg[3], str) else "?"
        dep_time    = fmt_time(leg[5])
        dest        = leg[6] if isinstance(leg[6], str) else "?"
        arr_time    = fmt_time(leg[8])
        duration    = fmt_duration(leg[9]) if isinstance(leg[9], int) else "?"

        # Sub-segments (each actual flight hop)
        sub_segs = leg[2] if isinstance(leg[2], list) else []
        segments = []
        for sub in sub_segs:
            if not isinstance(sub, list) or len(sub) < 22:
                continue
            fn_info = sub[22] if len(sub) > 22 else (sub[21] if len(sub) > 21 else None)
            fn = f"{fn_info[0]}{fn_info[1]}" if isinstance(fn_info, list) and len(fn_info) >= 2 and isinstance(fn_info[0], str) else "?"
            seg_dep = sub[3] if isinstance(sub[3], str) else "?"
            seg_dep_t = fmt_time(sub[8])
            seg_arr = sub[6] if isinstance(sub[6], str) else "?"
            seg_arr_t = fmt_time(sub[10])
            seg_dur = fmt_duration(sub[11]) if isinstance(sub[11], int) else "?"
            segments.append({
                "flight": fn,
                "dep": seg_dep, "dep_time": seg_dep_t,
                "arr": seg_arr, "arr_time": seg_arr_t,
                "duration": seg_dur,
            })

        stops = len(segments) - 1 if segments else 0

        return {
            "price": price_raw,
            "airline": airline_name,
            "origin": origin,
            "dep_time": dep_time,
            "dest": dest,
            "arr_time": arr_time,
            "duration": duration,
            "stops": stops,
            "segments": segments,
        }
    except Exception:
        return None


def main():
    # Search TPE -> NRT (Narita) AND TPE -> HND (Haneda) - both Tokyo
    routes = [
        ("TPE", "NRT", "Tokyo Narita"),
        ("TPE", "HND", "Tokyo Haneda"),
    ]

    all_flights = []

    for origin, dest, label in routes:
        print(f"Searching {origin} -> {dest} ({label}) on 2026-05-20...")
        filters = build_filters(origin, dest, "2026-05-20")
        try:
            body = fetch_raw(filters)
            raw_flights = parse_body(body)
            for f in raw_flights:
                parsed = parse_flight(f)
                if parsed and parsed["price"]:
                    parsed["dest_label"] = label
                    all_flights.append(parsed)
            print(f"  Got {len(raw_flights)} raw entries, {sum(1 for f in raw_flights if parse_flight(f) and parse_flight(f)['price'])} valid")
        except Exception as e:
            print(f"  Error: {e}")

    # Sort by price
    all_flights.sort(key=lambda x: x["price"] or 999999999)

    print(f"\n{'='*75}")
    print(f"台北 -> 東京  |  2026-05-20  |  單程經濟艙  |  共 {len(all_flights)} 個航班")
    print(f"{'='*75}")
    print(f"{'#':>3} {'航空公司':<20} {'航班號':<12} {'出發':>5} {'抵達':>5} {'飛行時間':>8} {'轉機':>4}  {'目的地':<14} {'價格(TWD)':>12}")
    print(f"{'-'*75}")

    seen = set()
    rank = 0
    for f in all_flights:
        key = (f["airline"], f["dep_time"], f["arr_time"], f["dest_label"])
        if key in seen:
            continue
        seen.add(key)
        rank += 1

        stops_str = "直飛" if f["stops"] == 0 else f"{f['stops']}轉"
        airline = f["airline"][:18]
        flight_str = "/".join(s["flight"] for s in f["segments"])[:10] if f["segments"] else "-"

        print(f"{rank:>3} {airline:<20} {flight_str:<12} {f['dep_time']:>5} {f['arr_time']:>5} "
              f"{f['duration']:>8} {stops_str:>4}  {f['dest_label']:<14} {f['price']:>12,}")

        if f["stops"] > 0 and f["segments"]:
            for i, seg in enumerate(f["segments"]):
                prefix = "  ├" if i < len(f["segments"]) - 1 else "  └"
                print(f"{prefix} {seg['flight']}: {seg['dep']} {seg['dep_time']} → {seg['arr']} {seg['arr_time']} ({seg['duration']})")

    print(f"\n共 {rank} 個不重複航班")


if __name__ == "__main__":
    main()
