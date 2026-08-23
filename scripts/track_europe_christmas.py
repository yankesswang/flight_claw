#!/usr/bin/env python3
"""Create Europe Christmas holiday tracking targets.

Default behavior only creates/updates tracked rows in the local DB. Use
--scan-current-prices when you intentionally want to fetch live prices now.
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

import settings
from database import PriceHistory, TrackedFlight, get_session, init_db
from helpers import build_filters
from search_utils import cheapest_offer, offer_total, search_with_currency


BOARD = "聖殿節追蹤"
ORIGIN = settings.home_origin()
DEPART = "2026-12-19"
RETURN = "2027-01-03"
CABIN = "ECONOMY"
STOPS = "ANY"


EUROPE_DESTINATIONS = [
    ("LHR", "英國", "倫敦 Heathrow"),
    ("LGW", "英國", "倫敦 Gatwick"),
    ("MAN", "英國", "曼徹斯特"),
    ("EDI", "英國", "愛丁堡"),
    ("DUB", "愛爾蘭", "都柏林"),
    ("CDG", "法國", "巴黎 Charles de Gaulle"),
    ("ORY", "法國", "巴黎 Orly"),
    ("NCE", "法國", "尼斯"),
    ("LYS", "法國", "里昂"),
    ("AMS", "荷蘭", "阿姆斯特丹"),
    ("BRU", "比利時", "布魯塞爾"),
    ("LUX", "盧森堡", "盧森堡"),
    ("FRA", "德國", "法蘭克福"),
    ("MUC", "德國", "慕尼黑"),
    ("BER", "德國", "柏林"),
    ("DUS", "德國", "杜塞道夫"),
    ("HAM", "德國", "漢堡"),
    ("STR", "德國", "斯圖加特"),
    ("NUE", "德國", "紐倫堡"),
    ("ZRH", "瑞士", "蘇黎世"),
    ("GVA", "瑞士", "日內瓦"),
    ("VIE", "奧地利", "維也納"),
    ("PRG", "捷克", "布拉格"),
    ("BUD", "匈牙利", "布達佩斯"),
    ("WAW", "波蘭", "華沙"),
    ("KRK", "波蘭", "克拉科夫"),
    ("CPH", "丹麥", "哥本哈根"),
    ("BLL", "丹麥", "比隆"),
    ("ARN", "瑞典", "斯德哥爾摩"),
    ("GOT", "瑞典", "哥德堡"),
    ("OSL", "挪威", "奧斯陸"),
    ("BGO", "挪威", "卑爾根"),
    ("SVG", "挪威", "斯塔萬格"),
    ("TRD", "挪威", "特隆赫姆"),
    ("TOS", "挪威", "特羅姆瑟"),
    ("HEL", "芬蘭", "赫爾辛基"),
    ("KEF", "冰島", "雷克雅維克"),
    ("MAD", "西班牙", "馬德里"),
    ("BCN", "西班牙", "巴塞隆納"),
    ("PMI", "西班牙", "馬略卡"),
    ("LIS", "葡萄牙", "里斯本"),
    ("OPO", "葡萄牙", "波多"),
    ("FCO", "義大利", "羅馬"),
    ("MXP", "義大利", "米蘭 Malpensa"),
    ("VCE", "義大利", "威尼斯"),
    ("ATH", "希臘", "雅典"),
    ("SKG", "希臘", "塞薩洛尼基"),
    ("HER", "希臘", "克里特"),
    ("RHO", "希臘", "羅德島"),
    ("IST", "土耳其", "伊斯坦堡"),
    ("SAW", "土耳其", "伊斯坦堡 Sabiha"),
    ("OTP", "羅馬尼亞", "布加勒斯特"),
    ("SOF", "保加利亞", "索菲亞"),
    ("BEG", "塞爾維亞", "貝爾格勒"),
    ("ZAG", "克羅埃西亞", "札格雷布"),
    ("LJU", "斯洛維尼亞", "盧比安納"),
    ("SKP", "北馬其頓", "斯科普里"),
    ("TIA", "阿爾巴尼亞", "地拉那"),
    ("SJJ", "波士尼亞", "塞拉耶佛"),
    ("TGD", "蒙特內哥羅", "波德戈里察"),
    ("PRN", "科索沃", "普里什蒂納"),
    ("RIX", "拉脫維亞", "里加"),
    ("TLL", "愛沙尼亞", "塔林"),
    ("VNO", "立陶宛", "維爾紐斯"),
    ("MLA", "馬爾他", "馬爾他"),
    ("LCA", "賽普勒斯", "拉納卡"),
]


def flight_id(dest: str) -> str:
    return f"{ORIGIN}-{dest}-{DEPART}-RT-{RETURN}"


def booking_url(dest: str, currency: str | None) -> str:
    cur = (currency or "TWD").upper()
    flt = f"{ORIGIN}.{dest}.{DEPART}*{dest}.{ORIGIN}.{RETURN}"
    return f"https://www.google.com/travel/flights?hl=zh-TW&curr={cur}#flt={flt}"


def fetch_price(dest: str):
    filters = build_filters(ORIGIN, dest, DEPART, RETURN, CABIN, STOPS)
    results, currency = search_with_currency(filters, top_n=1)
    result, _token = cheapest_offer(results)
    if result is None:
        return None, None, currency
    outbound = result[0] if isinstance(result, tuple) else result
    airline = outbound.legs[0].airline.name if outbound.legs else None
    return offer_total(result), airline, currency


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--scan-current-prices", action="store_true", help="Fetch live prices while creating rows.")
    args = parser.parse_args()

    init_db()
    now = datetime.now(timezone.utc)
    added = 0
    updated = 0
    priced = 0
    failed = 0

    with get_session() as session:
        for dest, country, city in EUROPE_DESTINATIONS:
            fid = flight_id(dest)
            tracked = session.get(TrackedFlight, fid)
            if tracked is None:
                tracked = TrackedFlight(
                    id=fid,
                    origin=ORIGIN,
                    destination=dest,
                    date=DEPART,
                    return_date=RETURN,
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
                    price, airline, currency = fetch_price(dest)
                    tracked.currency = currency or tracked.currency
                    if price is not None and price > 0:
                        session.add(PriceHistory(
                            flight_id=fid,
                            timestamp=now,
                            best_price=price,
                            airline=airline,
                            booking_url=booking_url(dest, currency),
                        ))
                        priced += 1
                        status = f"{price:,.0f} {currency}"
                    else:
                        status = "no valid result"
                except Exception as exc:
                    failed += 1
                    status = f"error: {exc}"
                print(f"{dest:>3} {country} {city}: {status}")

        session.commit()

    print(f"board={BOARD} added={added} updated={updated} priced={priced} failed={failed}")


if __name__ == "__main__":
    main()
