"""Deterministic transit pass (JR Pass / regional pass) break-even calculator.

Reads scheduled `itinerary_legs`, `area_json` day excursions, and airport
transfers for a trip, sums estimated single-ticket baseline fares in JPY/TWD,
and compares against `data/jr_passes.csv` across optimal N-day windows.
"""

from __future__ import annotations

import csv
import os
import threading
from pathlib import Path

try:
    from . import cities, fx, itinerary, restaurant_guides
    from .database import get_session
    from .itinerary_models import ItineraryLeg
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import cities
    import fx
    import itinerary
    import restaurant_guides
    from database import get_session
    from itinerary_models import ItineraryLeg

DATA_PATH = Path(__file__).resolve().parent / "data" / "jr_passes.csv"

_lock = threading.Lock()
_pass_cache: list[dict] | None = None

# Deterministic single-ticket airport transfer fares (one-way JPY).
AIRPORT_TRANSFERS: dict[str, dict] = {
    "KIX": {
        "default_city": "OSA",
        "routes": {
            "UKY": ("KIX-UKY", 3400, "關西機場 → 京都（HARUKA 特急）"),
            "OSA": ("KIX-OSA", 1800, "關西機場 → 大阪市區（南海特急／HARUKA）"),
        },
    },
    "NRT": {
        "default_city": "TYO",
        "routes": {
            "TYO": ("NRT-TYO", 3070, "成田機場 → 東京市區（N'EX 成田特快）"),
        },
    },
    "HND": {
        "default_city": "TYO",
        "routes": {
            "TYO": ("HND-TYO", 650, "羽田機場 → 東京市區（單軌／京急）"),
        },
    },
    "CTS": {
        "default_city": "SPK",
        "routes": {
            "SPK": ("CTS-SPK", 1150, "新千歲機場 → 札幌（JR 快速 Airport）"),
        },
    },
    "FUK": {
        "default_city": "FUK",
        "routes": {
            "FUK": ("FUK-FUK", 260, "福岡機場 → 博多（地下鐵）"),
        },
    },
    "SDJ": {
        "default_city": "SDJ",
        "routes": {
            "SDJ": ("SDJ-SDJ", 660, "仙台機場 → 仙台站"),
        },
    },
}

# Deterministic round-trip corridor fares (JPY) for common Japanese excursions.
CORRIDOR_RT_FARES: dict[tuple[str, str], tuple[str, int]] = {
    ("OSA", "UKY"): ("OSA-UKY", 1160),
    ("UKY", "OSA"): ("OSA-UKY", 1160),
    ("OSA", "NARA"): ("OSA-NARA", 1640),
    ("UKY", "NARA"): ("UKY-NARA", 1440),
    ("OSA", "HYO"): ("OSA-HYO", 840),
    ("UKY", "HYO"): ("OSA-HYO", 2200),
    ("OSA", "HIMEJI"): ("OSA-HIMEJI", 3040),
    ("UKY", "HIMEJI"): ("OSA-HIMEJI", 4620),
    ("OSA", "HIJ"): ("OSA-HIJ", 21000),
    ("UKY", "HIJ"): ("UKY-HIJ", 22500),
    ("OSA", "OKJ"): ("OSA-OKJ", 12400),
    ("UKY", "OKJ"): ("UKY-OKJ", 14200),
    ("UKY", "AMANOHASHIDATE"): ("UKY-AMANOHASHIDATE", 9600),
    ("OSA", "KINOSAKI"): ("OSA-KINOSAKI", 11400),
    ("TYO", "KAWAGUCHIKO"): ("TYO-KAWAGUCHIKO", 8260),
    ("TYO", "NIKKO"): ("TYO-NIKKO", 5600),
    ("TYO", "KARUIZAWA"): ("TYO-KARUIZAWA", 11500),
    ("TYO", "KAMAKURA"): ("TYO-KAMAKURA", 1900),
    ("TYO", "YOKOHAMA"): ("TYO-YOKOHAMA", 960),
    ("TYO", "HAKONE"): ("TYO-HAKONE", 4600),
    ("TYO", "SDJ"): ("TYO-SDJ", 22400),
    ("TYO", "KMQ"): ("TYO-KMQ", 28760),
    ("KMQ", "UKY"): ("KMQ-UKY", 14200),
    ("KMQ", "OSA"): ("KMQ-OSA", 15600),
    ("TYO", "UKY"): ("TYO-UKY", 28340),
    ("TYO", "OSA"): ("TYO-OSA", 29440),
    ("FUK", "YUFUIN"): ("FUK-YUFUIN", 11380),
    ("FUK", "BEPPU"): ("FUK-BEPPU", 12500),
    ("FUK", "NAGASAKI"): ("FUK-NAGASAKI", 12100),
    ("FUK", "KMJ"): ("FUK-KMJ", 10460),
    ("SPK", "OTARU"): ("SPK-OTARU", 1500),
    ("SPK", "HKD"): ("SPK-HKD", 18880),
    ("SPK", "AKJ"): ("SPK-AKJ", 10440),
}

_AREA_TARGET_HINTS: tuple[tuple[str, str], ...] = (
    ("宮島", "HIJ"),
    ("廣島", "HIJ"),
    ("広島", "HIJ"),
    ("姫路", "HIMEJI"),
    ("姬路", "HIMEJI"),
    ("奈良", "NARA"),
    ("神戶", "HYO"),
    ("神戸", "HYO"),
    ("宇治", "UKY"),
    ("天橋立", "AMANOHASHIDATE"),
    ("城崎", "KINOSAKI"),
    ("岡山", "OKJ"),
    ("河口湖", "KAWAGUCHIKO"),
    ("富士", "KAWAGUCHIKO"),
    ("日光", "NIKKO"),
    ("輕井澤", "KARUIZAWA"),
    ("軽井沢", "KARUIZAWA"),
    ("鎌倉", "KAMAKURA"),
    ("橫濱", "YOKOHAMA"),
    ("横浜", "YOKOHAMA"),
    ("箱根", "HAKONE"),
    ("金澤", "KMQ"),
    ("金沢", "KMQ"),
    ("仙台", "SDJ"),
    ("由布院", "YUFUIN"),
    ("別府", "BEPPU"),
    ("長崎", "NAGASAKI"),
    ("熊本", "KMJ"),
    ("小樽", "OTARU"),
    ("函館", "HKD"),
    ("旭川", "AKJ"),
    ("京都", "UKY"),
    ("嵐山", "UKY"),
    ("祇園", "UKY"),
    ("東山", "UKY"),
    ("伏見", "UKY"),
    ("大阪", "OSA"),
    ("難波", "OSA"),
    ("梅田", "OSA"),
    ("東京", "TYO"),
    ("新宿", "TYO"),
    ("澀谷", "TYO"),
    ("銀座", "TYO"),
    ("福岡", "FUK"),
    ("札幌", "SPK"),
)


def _is_test_mode() -> bool:
    return (os.environ.get("FLIGHTCLAW_TEST_MODE") or "").strip() == "1"


def _jpy_to_twd_rate() -> float:
    """Return JPY->TWD rate without hitting network during FLIGHTCLAW_TEST_MODE=1."""
    if _is_test_mode():
        st = fx.status()
        if st.get("source") in ("live", "stale"):
            with fx._lock:
                rate = fx._rates.get("JPY")
                if rate:
                    return float(rate)
        return float(fx.DEFAULT_TWD_RATES["JPY"])
    conv = fx.convert(1000, "JPY")
    return float(conv.rate or fx.DEFAULT_TWD_RATES["JPY"])


def load_passes(*, refresh: bool = False) -> list[dict]:
    """Load JR & regional pass catalog from `data/jr_passes.csv`."""
    global _pass_cache
    with _lock:
        if _pass_cache is not None and not refresh:
            return [dict(p) for p in _pass_cache]
        passes: list[dict] = []
        if DATA_PATH.exists():
            with DATA_PATH.open("r", encoding="utf-8", newline="") as fh:
                for row in csv.DictReader(fh):
                    passes.append({
                        "id": (row.get("id") or "").strip(),
                        "name": (row.get("name") or "").strip(),
                        "name_zh": (row.get("name_zh") or "").strip(),
                        "region": (row.get("region") or "").strip(),
                        "duration_days": int(row.get("duration_days") or 0),
                        "price_jpy": int(row.get("price_jpy") or 0),
                        "price_twd_fallback": int(row.get("price_twd_fallback") or 0),
                        "covered_cities": {
                            c.strip().upper()
                            for c in (row.get("covered_cities") or "").split(";")
                            if c.strip()
                        },
                        "covered_corridors": {
                            c.strip().upper()
                            for c in (row.get("covered_corridors") or "").split(";")
                            if c.strip()
                        },
                        "airport_transfers": {
                            c.strip().upper()
                            for c in (row.get("airport_transfers") or "").split(";")
                            if c.strip()
                        },
                        "intra_city_covered": (row.get("intra_city_covered") or "0").strip() == "1",
                        "notes": (row.get("notes") or "").strip(),
                    })
        _pass_cache = passes
        return [dict(p) for p in passes]


def _target_from_text(text: str | None) -> str | None:
    raw = (text or "").strip()
    if not raw:
        return None
    for hint, code in _AREA_TARGET_HINTS:
        if hint in raw:
            return code
    return restaurant_guides.resolve_city_code(raw)


def _local_transit_fare(distance_m: int | None) -> int:
    dist = int(distance_m or 0)
    if dist <= 3000:
        return 200
    if dist <= 8000:
        return 260
    return 340


def _intercity_fare_from_distance(distance_m: int | None) -> int:
    km = max(15.0, (distance_m or 20000) / 1000.0)
    return max(500, min(15000, int(round(km * 20 / 10) * 10)))


def _read_legs(trip_id: str, plan: dict) -> list[dict]:
    """Read scheduled `itinerary_legs` from SQLite, falling back to `plan` leg_in."""
    rows: list[dict] = []
    try:
        with get_session() as session:
            db_rows = (
                session.query(ItineraryLeg)
                .filter(ItineraryLeg.trip_id == trip_id)
                .order_by(ItineraryLeg.day_index, ItineraryLeg.seq)
                .all()
            )
            for leg in db_rows:
                rows.append({
                    "day_index": leg.day_index,
                    "travel_mode": leg.travel_mode,
                    "distance_meters": leg.distance_meters or 0,
                    "duration_seconds": leg.duration_seconds or 0,
                    "basis": leg.basis,
                })
    except Exception:
        rows = []
    if rows:
        return rows
    for day in plan.get("days") or []:
        for item in day.get("items") or []:
            leg = item.get("leg_in")
            if isinstance(leg, dict):
                rows.append({
                    "day_index": day["day_index"],
                    "travel_mode": leg.get("travel_mode") or "WALK",
                    "distance_meters": leg.get("distance_meters") or 0,
                    "duration_seconds": leg.get("duration_seconds") or 0,
                    "basis": leg.get("basis") or "estimated",
                })
    return rows


def _airport_segments(trip: dict, days: list[dict], base_city: str) -> list[dict]:
    if not days:
        return []
    out: list[dict] = []
    dest_air = (trip.get("destination") or "").upper()
    ret_air = (trip.get("open_jaw_return_origin") or dest_air).upper()

    def add_transfer(airport: str, day_idx: int, day_city: str, direction: str):
        spec = AIRPORT_TRANSFERS.get(airport)
        if not spec:
            return
        routes = spec["routes"]
        chosen = routes.get(day_city) or routes.get(base_city) or routes.get(spec["default_city"])
        if not chosen:
            return
        corridor, fare_jpy, label = chosen
        out.append({
            "day_index": day_idx,
            "kind": "airport_transfer",
            "airport": airport,
            "corridor": corridor,
            "city_code": day_city or spec["default_city"],
            "label": f"{label}（{direction}）",
            "fare_jpy": fare_jpy,
        })

    first_day = days[0]
    first_city = _target_from_text((first_day.get("area") or {}).get("name")) or base_city
    add_transfer(dest_air, first_day["day_index"], first_city, "去程入境")

    if trip.get("return_date") and len(days) >= 1:
        last_day = days[-1]
        last_city = _target_from_text((last_day.get("area") or {}).get("name")) or base_city
        add_transfer(ret_air, last_day["day_index"], last_city, "回程離境")
    return out


def _best_window_coverage(
    covered_segments: list[dict],
    duration_days: int,
    total_days: int,
) -> tuple[int, int, int]:
    if duration_days <= 0 or total_days <= 0:
        total = sum(s["fare_jpy"] for s in covered_segments)
        return total, 1, max(1, total_days)
    span = min(duration_days, total_days)
    daily: dict[int, int] = {}
    for seg in covered_segments:
        d = int(seg["day_index"])
        daily[d] = daily.get(d, 0) + int(seg["fare_jpy"])
    best_sum = -1
    best_start = 1
    for start in range(1, max(1, total_days - span + 1) + 1):
        end = start + span - 1
        total = sum(daily.get(d, 0) for d in range(start, end + 1))
        if total > best_sum:
            best_sum = total
            best_start = start
    return max(0, best_sum), best_start, min(total_days, best_start + span - 1)


def _segment_covered_by_pass(seg: dict, p: dict, base_city: str) -> bool:
    kind = seg.get("kind")
    if kind == "airport_transfer":
        air = (seg.get("airport") or "").upper()
        corridor = (seg.get("corridor") or "").upper()
        return (
            air in p["airport_transfers"]
            and (corridor in p["covered_corridors"] or "ALL" in p["covered_corridors"])
        )
    if kind == "excursion":
        corridor = (seg.get("corridor") or "").upper()
        target = (seg.get("target_city") or "").upper()
        if corridor and corridor in p["covered_corridors"]:
            return True
        if target and target in p["covered_cities"] and base_city in p["covered_cities"]:
            return True
        return False
    if kind == "local_transit":
        if not p["intra_city_covered"]:
            return False
        city = (seg.get("city_code") or "").upper()
        return city in p["covered_cities"] or "ALL" in p["covered_cities"]
    return False


def calculate(trip_id: str) -> dict:
    """Calculate single-ticket baseline fares vs JR / regional transit passes for `trip_id`."""
    plan = itinerary.plan(trip_id)
    if plan is None:
        return {"error": "找不到這趟旅程", "passes": []}

    trip = plan["trip"]
    days = plan.get("days") or []
    total_days = len(days)

    dest = trip.get("destination") or trip.get("city_code")
    base_city = (
        restaurant_guides.resolve_city_code(dest)
        or cities.for_airport((dest or "").upper())
        or (dest or "").upper()
    )
    # If most day areas are in Kyoto while flight airport was KIX (OSA), reflect UKY as base city.
    day_cities = []
    for d in days:
        dc = _target_from_text((d.get("area") or {}).get("name"))
        if dc:
            day_cities.append(dc)
    if day_cities and base_city == "OSA":
        if day_cities.count("UKY") > len(day_cities) / 2:
            base_city = "UKY"

    trip_cities = {base_city} | set(day_cities)
    if (trip.get("destination") or "").upper() == "KIX":
        trip_cities.add("OSA")

    segments: list[dict] = []
    segments.extend(_airport_segments(trip, days, base_city))

    excursion_days: set[int] = set()
    day_city_map: dict[int, str] = {}
    for d in days:
        d_idx = d["day_index"]
        area = d.get("area") or {}
        area_name = area.get("name")
        target = _target_from_text(area_name) or base_city
        day_city_map[d_idx] = target

        is_excursion = area.get("kind") == "excursion" or (target and target != base_city)
        if is_excursion and target:
            pair = (base_city, target)
            if pair in CORRIDOR_RT_FARES:
                corridor, fare_jpy = CORRIDOR_RT_FARES[pair]
            else:
                one_way = float(area.get("one_way_min") or 45)
                fare_jpy = max(800, int(round(one_way * 40 / 100) * 100 * 2))
                corridor = f"{base_city}-{target}"
            excursion_days.add(d_idx)
            segments.append({
                "day_index": d_idx,
                "kind": "excursion",
                "corridor": corridor,
                "target_city": target,
                "city_code": target,
                "label": f"Day {d_idx} {area_name or target} 來回交通",
                "fare_jpy": fare_jpy,
            })

    for leg in _read_legs(trip_id, plan):
        mode = (leg.get("travel_mode") or "WALK").upper()
        dist = int(leg.get("distance_meters") or 0)
        if mode == "WALK" or dist <= 1200:
            continue
        d_idx = leg["day_index"]
        d_city = day_city_map.get(d_idx, base_city)
        if dist <= 15000:
            fare_jpy = _local_transit_fare(dist)
            segments.append({
                "day_index": d_idx,
                "kind": "local_transit",
                "corridor": f"{d_city}-INTRA",
                "city_code": d_city,
                "label": f"Day {d_idx} 市區移動（{dist / 1000:.1f} km）",
                "fare_jpy": fare_jpy,
            })
        elif d_idx not in excursion_days:
            fare_jpy = _intercity_fare_from_distance(dist)
            segments.append({
                "day_index": d_idx,
                "kind": "excursion",
                "corridor": f"{base_city}-{d_city}",
                "target_city": d_city,
                "city_code": d_city,
                "label": f"Day {d_idx} 城際移動（{dist / 1000:.1f} km）",
                "fare_jpy": fare_jpy,
            })

    fx_rate = _jpy_to_twd_rate()
    baseline_total_jpy = sum(s["fare_jpy"] for s in segments)
    baseline_total_twd = round(baseline_total_jpy * fx_rate)

    all_passes = load_passes()
    evaluated: list[dict] = []
    dest_airport = (trip.get("destination") or "").upper()
    ret_airport = (trip.get("open_jaw_return_origin") or dest_airport).upper()

    for p in all_passes:
        if p["id"] == "icoca_suica_payg" or p["price_jpy"] <= 0:
            continue
        relevant = (
            bool(trip_cities & p["covered_cities"])
            or dest_airport in p["airport_transfers"]
            or ret_airport in p["airport_transfers"]
            or any(s.get("corridor") in p["covered_corridors"] for s in segments)
        )
        if not relevant:
            continue

        covered_segs = [s for s in segments if _segment_covered_by_pass(s, p, base_city)]
        covered_jpy, win_start, win_end = _best_window_coverage(
            covered_segs, p["duration_days"], max(1, total_days),
        )
        pass_price_jpy = p["price_jpy"]
        pass_price_twd = round(pass_price_jpy * fx_rate)
        net_savings_jpy = covered_jpy - pass_price_jpy
        net_savings_twd = round(net_savings_jpy * fx_rate)
        break_even = net_savings_jpy > 0

        if net_savings_jpy >= 500:
            verdict = "buy"
            verdict_label = f"建議購買（省 ¥{net_savings_jpy:,} / 約 NT${net_savings_twd:,}）"
        elif net_savings_jpy >= -300:
            verdict = "borderline"
            diff = abs(net_savings_jpy)
            verdict_label = (
                f"接近回本（省 ¥{diff:,}）" if net_savings_jpy >= 0
                else f"接近回本（差 ¥{diff:,}）"
            )
        else:
            verdict = "skip"
            verdict_label = f"單買更划算（買券多花 ¥{abs(net_savings_jpy):,}）"

        evaluated.append({
            "id": p["id"],
            "name": p["name"],
            "name_zh": p["name_zh"],
            "region": p["region"],
            "duration_days": p["duration_days"],
            "price_jpy": pass_price_jpy,
            "price_twd": pass_price_twd,
            "covered_baseline_jpy": covered_jpy,
            "covered_baseline_twd": round(covered_jpy * fx_rate),
            "net_savings_jpy": net_savings_jpy,
            "net_savings_twd": net_savings_twd,
            "break_even": break_even,
            "coverage_ratio": round(covered_jpy / pass_price_jpy, 2) if pass_price_jpy else 0.0,
            "verdict": verdict,
            "verdict_label": verdict_label,
            "best_window": {"start_day": win_start, "end_day": win_end},
            "covered_segments_count": len(covered_segs),
            "notes": p["notes"],
        })

    evaluated.sort(key=lambda row: (-row["net_savings_jpy"], row["price_jpy"]))
    recommended = next((row for row in evaluated if row["verdict"] == "buy"), None)

    if not evaluated:
        verdict_summary = "此目的地目前沒有適用的日本交通周遊券，建議依實際單程車資刷卡或購票。"
    elif recommended:
        verdict_summary = (
            f"最推薦「{recommended['name_zh']}」：涵蓋 Day {recommended['best_window']['start_day']}–"
            f"{recommended['best_window']['end_day']} 交通費 ¥{recommended['covered_baseline_jpy']:,}，"
            f"票價 ¥{recommended['price_jpy']:,}，可淨省 ¥{recommended['net_savings_jpy']:,}"
            f"（約 NT${recommended['net_savings_twd']:,}）。"
        )
    else:
        verdict_summary = (
            f"目前預估單程總交通費 ¥{baseline_total_jpy:,}（約 NT${baseline_total_twd:,}），"
            "各周遊券皆未達回本門檻，建議刷 ICOCA／Suica 單程扣款更省。"
        )

    return {
        "trip_id": trip_id,
        "destination": dest,
        "base_city": base_city,
        "days_count": total_days,
        "fx_rate_jpy_twd": round(fx_rate, 4),
        "baseline_total_jpy": baseline_total_jpy,
        "baseline_total_twd": baseline_total_twd,
        "segments": segments,
        "passes": evaluated,
        "recommended_pass": recommended,
        "verdict_summary": verdict_summary,
    }


TOOL_SPECS = [
    {
        "schema": {
            "type": "function",
            "function": {
                "name": "compare_transit_passes",
                "description": (
                    "讀取旅程已排好的行程移動段、外縣市一日遊與機場接送，"
                    "加總單程預估交通費並比對 JR Pass／關西周遊卡等周遊券價格，計算淨省金額與是否回本。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "trip_id": {"type": "string", "description": "旅程 ID"},
                    },
                    "required": ["trip_id"],
                },
            },
        },
        "impl": lambda trip_id: calculate(trip_id),
        "label": lambda a: f"試算交通周遊券 {a.get('trip_id', '')}",
        "mutating": False,
    },
]
