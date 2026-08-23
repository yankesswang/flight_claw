#!/usr/bin/env python3
"""Create 2026 Mid-Autumn and Double Ten Japan/Korea tracking targets.

The normal 09:00 ``daily_check.py`` job owns price refreshes for these rows.
By default this script only creates or updates the targets, so seeding a board
does not suddenly burst Google Flights with requests.
"""

import argparse
import os
import sys
from datetime import datetime, timezone


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLIGHTCLAW = os.path.join(ROOT, "flightclaw")
sys.path.insert(0, FLIGHTCLAW)

import settings
from database import TrackedFlight, get_session, init_db


ORIGIN = settings.home_origin()
CABIN = "ECONOMY"
STOPS = "ANY"

# Official 2026 Taiwan holiday periods are 9/25-9/28 (Mid-Autumn plus
# Teachers' Day) and 10/9-10/11 (Double Ten). Track the exact long weekend,
# plus practical one-day-before / one-day-after combinations.
HOLIDAYS = {
    "中秋": [
        ("2026-09-24", "2026-09-28"),
        ("2026-09-25", "2026-09-28"),
        ("2026-09-24", "2026-09-29"),
        ("2026-09-25", "2026-09-29"),
    ],
    "雙十": [
        ("2026-10-08", "2026-10-11"),
        ("2026-10-09", "2026-10-11"),
        ("2026-10-08", "2026-10-12"),
        ("2026-10-09", "2026-10-12"),
    ],
}

COUNTRIES = {
    "日本": {
        "NRT": "東京成田", "HND": "東京羽田", "KIX": "大阪", "FUK": "福岡",
        "OKA": "沖繩那霸", "CTS": "札幌新千歲", "NGO": "名古屋",
        "KOJ": "鹿兒島", "HIJ": "廣島", "KMJ": "熊本", "OIT": "大分",
        "TAK": "高松", "MYJ": "松山", "FSZ": "靜岡", "SDJ": "仙台",
        "KMQ": "小松", "TOY": "富山",
    },
    "韓國": {
        "ICN": "首爾仁川", "PUS": "釜山", "CJU": "濟州",
    },
}


def flight_id(destination: str, depart: str, return_date: str) -> str:
    return f"{ORIGIN}-{destination}-{depart}-RT-{return_date}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--holidays",
        default=",".join(HOLIDAYS),
        help="要建立的假期，逗號分隔。可選：" + "、".join(HOLIDAYS),
    )
    parser.add_argument(
        "--countries",
        default=",".join(COUNTRIES),
        help="要追蹤的國家，逗號分隔。可選：" + "、".join(COUNTRIES),
    )
    args = parser.parse_args()

    holidays = [value.strip() for value in args.holidays.split(",") if value.strip()]
    countries = [value.strip() for value in args.countries.split(",") if value.strip()]
    unknown_holidays = [value for value in holidays if value not in HOLIDAYS]
    unknown_countries = [value for value in countries if value not in COUNTRIES]
    if unknown_holidays:
        raise SystemExit(f"未知假期 {unknown_holidays}，可選：{list(HOLIDAYS)}")
    if unknown_countries:
        raise SystemExit(f"未知國家 {unknown_countries}，可選：{list(COUNTRIES)}")

    destinations = [
        (code, label, country)
        for country in countries
        for code, label in COUNTRIES[country].items()
    ]

    init_db()
    now = datetime.now(timezone.utc)
    added = updated = 0
    board_counts: dict[str, int] = {}

    with get_session() as session:
        for holiday in holidays:
            board = f"2026{holiday}日韓"
            board_counts[board] = 0
            for destination, _label, _country in destinations:
                for depart, return_date in HOLIDAYS[holiday]:
                    fid = flight_id(destination, depart, return_date)
                    tracked = session.get(TrackedFlight, fid)
                    if tracked is None:
                        tracked = TrackedFlight(
                            id=fid,
                            origin=ORIGIN,
                            destination=destination,
                            date=depart,
                            return_date=return_date,
                            cabin=CABIN,
                            stops=STOPS,
                            currency="TWD",
                            board=board,
                            added_at=now,
                        )
                        session.add(tracked)
                        added += 1
                    else:
                        tracked.board = board
                        tracked.cabin = tracked.cabin or CABIN
                        tracked.stops = tracked.stops or STOPS
                        updated += 1
                    board_counts[board] += 1
        session.commit()

    print(f"holidays={holidays} countries={countries} destinations={len(destinations)}")
    for board, count in board_counts.items():
        print(f"board={board} targets={count}")
    print(f"added={added} updated={updated}")


if __name__ == "__main__":
    main()
