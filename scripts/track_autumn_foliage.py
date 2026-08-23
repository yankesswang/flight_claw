#!/usr/bin/env python3
"""Create 2026 Japan/Korea autumn-foliage flight tracking targets.

Windows are seeded from the 2025 official foliage forecasts and deliberately
span several days around the reported peak. The normal 09:00 daily_check.py job
refreshes these exact round trips; rerunning this script is idempotent.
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

# (airport, viewing area, 2025 reference peak, 2026 tracking date pairs)
FOLIAGE_WINDOWS = {
    "日本": [
        ("CTS", "札幌／定山溪", "2025-11-05", [
            ("2026-10-23", "2026-10-29"),
            ("2026-10-30", "2026-11-05"),
            ("2026-11-01", "2026-11-07"),
            ("2026-11-08", "2026-11-14"),
        ]),
        ("SDJ", "仙台／宮城", "2025-11-27", [
            ("2026-11-13", "2026-11-19"),
            ("2026-11-20", "2026-11-26"),
            ("2026-11-21", "2026-11-27"),
            ("2026-11-24", "2026-11-30"),
            ("2026-11-30", "2026-12-06"),
        ]),
        ("NRT", "東京／關東", "2025-11-27~12-02", [
            ("2026-11-13", "2026-11-19"),
            ("2026-11-20", "2026-11-26"),
            ("2026-11-25", "2026-12-01"),
            ("2026-11-27", "2026-12-03"),
            ("2026-12-04", "2026-12-10"),
        ]),
        ("HND", "東京／關東", "2025-11-27~12-02", [
            ("2026-11-13", "2026-11-19"),
            ("2026-11-20", "2026-11-26"),
            ("2026-11-25", "2026-12-01"),
            ("2026-11-27", "2026-12-03"),
            ("2026-12-04", "2026-12-10"),
        ]),
        ("NGO", "名古屋／愛知", "2025-11-20~12-05", [
            ("2026-11-10", "2026-11-16"),
            ("2026-11-18", "2026-11-24"),
            ("2026-11-29", "2026-12-05"),
            ("2026-12-06", "2026-12-12"),
        ]),
        ("KIX", "京都／大阪", "2025-11-26~12-15", [
            ("2026-11-14", "2026-11-20"),
            ("2026-11-21", "2026-11-27"),
            ("2026-11-27", "2026-12-03"),
            ("2026-12-03", "2026-12-09"),
            ("2026-12-10", "2026-12-16"),
            ("2026-12-13", "2026-12-19"),
        ]),
        ("HIJ", "廣島／宮島", "2025-11-22~11-30", [
            ("2026-11-13", "2026-11-19"),
            ("2026-11-20", "2026-11-26"),
            ("2026-11-26", "2026-12-02"),
            ("2026-12-03", "2026-12-09"),
        ]),
        ("FUK", "福岡／九州", "2025-12-01~12-12", [
            ("2026-11-21", "2026-11-27"),
            ("2026-11-28", "2026-12-04"),
            ("2026-12-05", "2026-12-11"),
            ("2026-12-12", "2026-12-18"),
        ]),
    ],
    "韓國": [
        ("PUS", "智異山", "2025-10-23", [
            ("2026-10-13", "2026-10-19"),
            ("2026-10-20", "2026-10-26"),
            ("2026-10-22", "2026-10-28"),
            ("2026-10-29", "2026-11-04"),
        ]),
        ("PUS", "釜山／慶州", "2025-10月下旬~11月上旬", [
            ("2026-11-02", "2026-11-08"),
            ("2026-11-09", "2026-11-15"),
        ]),
        ("CJU", "濟州／漢拏山", "2025-10-30", [
            ("2026-10-19", "2026-10-25"),
            ("2026-10-26", "2026-11-01"),
            ("2026-10-28", "2026-11-03"),
            ("2026-11-04", "2026-11-10"),
        ]),
    ],
}


def flight_id(destination: str, depart: str, return_date: str) -> str:
    return f"{ORIGIN}-{destination}-{depart}-RT-{return_date}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--countries",
        default="日本,韓國",
        help="建立指定國家的賞楓追蹤，逗號分隔；可選：日本、韓國",
    )
    args = parser.parse_args()

    countries = [value.strip() for value in args.countries.split(",") if value.strip()]
    unknown = [value for value in countries if value not in FOLIAGE_WINDOWS]
    if unknown:
        raise SystemExit(f"未知國家 {unknown}，可選：{list(FOLIAGE_WINDOWS)}")

    init_db()
    now = datetime.now(timezone.utc)
    added = updated = 0
    board = "秋季賞楓"
    target_count = 0

    with get_session() as session:
        for country in countries:
            for destination, area, reference_peak, date_pairs in FOLIAGE_WINDOWS[country]:
                for depart, return_date in date_pairs:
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
                    target_count += 1
                    print(
                        f"{country} {area}({destination}) {depart}→{return_date} "
                        f"[2025參考見頃 {reference_peak}]"
                    )
        session.commit()

    print(f"board={board} targets={target_count}")
    print(f"added={added} updated={updated}")


if __name__ == "__main__":
    main()
