"""Recommend where to stay from the itinerary that already exists.

The model may explain the result, but it does not choose the neighbourhood.
That choice is geometry over verified itinerary coordinates: each day gets the
same vote, late finishes matter more, and excursion coordinates are excluded so
a day in Himeji does not suggest sleeping halfway between Osaka and Himeji.
"""

from __future__ import annotations

import csv
from pathlib import Path
from urllib.parse import urlencode

from fastapi import HTTPException

try:
    from . import cities, itinerary, stay_api, trips
    from .maps import osm as maps_osm
except ImportError:
    import cities
    import itinerary
    import stay_api
    import trips
    from maps import osm as maps_osm

_BRANDS_CACHE: list[dict] | None = None
_TIER_LABEL = {
    "luxury": "頂級奢華",
    "upscale": "高階飯店",
    "upper_midscale": "中高階連鎖",
    "midscale": "口碑商旅",
    "budget": "平價商旅",
}


def _load_brands() -> list[dict]:
    global _BRANDS_CACHE
    if _BRANDS_CACHE is not None:
        return _BRANDS_CACHE
    path = Path(__file__).resolve().parent / "data" / "stay_brands.csv"
    rows: list[dict] = []
    if path.exists():
        with open(path, encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                aliases = [a.strip() for a in (row.get("aliases") or "").split("|") if a.strip()]
                if row.get("brand_name"):
                    aliases.insert(0, row["brand_name"].strip())
                rows.append({
                    "brand_id": row.get("brand_id"),
                    "brand_name": row.get("brand_name"),
                    "aliases": aliases,
                    "brand_tier": row.get("brand_tier"),
                    "tier_label": _TIER_LABEL.get(row.get("brand_tier") or "", ""),
                    "perk_value_twd": int(row.get("perk_value_twd") or 0),
                    "note": row.get("note") or "",
                })
    _BRANDS_CACHE = rows
    return rows


def _match_brand(name: str) -> dict | None:
    import re
    low = (name or "").strip().lower()
    if not low:
        return None
    # 常見 OSM 拼寫小錯容錯（例如 "doemy inn" → "dormy inn"）
    normalized = low.replace("doemy inn", "dormy inn")
    for b in _load_brands():
        for alias in b["aliases"]:
            al = alias.lower()
            # 純拉丁短詞用單字邊界比對，避免 "APA" 誤配到 "Apartment"、"OMO" 誤配到 "Komorebi"
            if re.fullmatch(r"[a-z0-9\s\-]+", al):
                if re.search(r"(?<![a-z0-9])" + re.escape(al) + r"(?![a-z0-9])", normalized):
                    return b
            elif al in normalized:
                return b
    return None


def _booking_links(name: str, city_name: str, checkin: str, checkout: str,
                   adults: int, rooms: int, nights: int) -> dict:
    q = f"{name} {city_name}".strip()
    return {
        "booking": "https://www.booking.com/searchresults.zh-tw.html?" + urlencode({
            "ss": q, "checkin": checkin, "checkout": checkout,
            "group_adults": adults, "no_rooms": rooms,
        }),
        "google_hotels": "https://www.google.com/travel/hotels?" + urlencode({
            "q": q, "checkin": checkin, "checkout": checkout,
        }),
        "agoda": "https://www.agoda.com/zh-tw/search?" + urlencode({
            "textToSearch": q, "checkIn": checkin, "los": max(1, nights),
            "rooms": rooms, "adults": adults,
        }),
    }


def _free_osm_stay_search(analysis: dict, area: dict, *, limit: int = 6) -> dict:
    """無付費住宿 API 時，改以免費 OpenStreetMap 抓取該區車站周邊真實飯店＋品牌特色＋比價連結。"""
    city_name = analysis.get("city_name") or analysis.get("city_code") or ""
    checkin = analysis.get("checkin") or ""
    checkout = analysis.get("checkout") or ""
    adults = int(analysis.get("adults") or 2)
    rooms = int(analysis.get("rooms") or 1)
    nights = int(analysis.get("nights") or 1)
    hub = area.get("hub_station") or area.get("name") or city_name

    hotels = maps_osm.nearby_hotels(
        float(area["lat"]), float(area["lon"]),
        radius_m=max(float(area.get("radius_m") or 1200), 1500.0),
        limit=max(6, limit),
    )

    results = []
    for h in hotels[:limit]:
        brand = _match_brand(h["name"])
        walk_min = h.get("walk_min") or 5
        reasons = [
            f"距離 {hub} 步行約 {walk_min} 分鐘（{h.get('distance_m', 0)} 公尺）",
        ]
        if brand:
            tier_txt = f"【{brand['tier_label']}】" if brand.get("tier_label") else ""
            if brand.get("note"):
                reasons.append(f"{tier_txt}{brand['note']}")
            if brand.get("perk_value_twd", 0) >= 300:
                reasons.append(f"品牌附加價值（溫泉／早餐／備品）估約 NT${brand['perk_value_twd']}/晚")
        if h.get("summary"):
            reasons.append(h["summary"])
        links = _booking_links(h["name"], city_name, checkin, checkout, adults, rooms, nights)
        photo = h.get("photo") or {}
        results.append({
            "property": {
                "id": h["place_id"],
                "name": h["name"],
                "area_id": area.get("id"),
                "area_name": area.get("name"),
                "address": h.get("address"),
                "lat": h.get("lat"),
                "lon": h.get("lon"),
                "walk_min": walk_min,
                "distance_m": h.get("distance_m"),
                "website": h.get("website"),
                "photo_name": photo.get("name"),
                "photo_attribution": photo.get("attribution"),
                "source": "osm_free",
            },
            "quote": {
                "price_twd": None,
                "total_twd": None,
                "unpriced": True,
                "deep_link": links["booking"],
            },
            "brand": brand,
            "booking_links": links,
            "reasons": reasons,
        })

    return {
        "city_code": analysis.get("city_code"),
        "city_name": city_name,
        "nights": nights,
        "area": area,
        "source": "osm_free",
        "note": "未設定即時房價 API（SerpAPI／Amadeus），以下為車站周邊真實飯店清單，附品牌特色與帶入日期的即時比價連結；點「設為這趟住宿」即可更新每日起訖飯店。",
        "results": results,
    }


CITY_STOP_RADIUS_M = 30000.0
DISTANCE_CAP_M = 20000.0
LATE_FINISH_MIN = 19 * 60 + 30


def _minutes(value: str | None) -> int | None:
    if not value or ":" not in value:
        return None
    try:
        hour, minute = value[:5].split(":", 1)
        return int(hour) * 60 + int(minute)
    except (TypeError, ValueError):
        return None


def _city_code(trip: dict) -> str | None:
    if trip.get("city_code") and cities.areas_of(trip["city_code"]):
        return trip["city_code"]
    for raw in (trip.get("destination"), trip.get("destination_label")):
        for code in cities.resolve(raw or ""):
            if cities.areas_of(code):
                return code
    # 即使該城市尚未預建 stay_areas，仍回傳標準城市代碼以啟用動態行程重心分析。
    if trip.get("city_code"):
        return trip["city_code"]
    dest = (trip.get("destination") or "").strip().upper()
    if dest:
        mapped = cities.for_airport(dest)
        if mapped:
            return mapped
    for raw in (trip.get("destination"), trip.get("destination_label")):
        codes = cities.resolve(raw or "")
        if codes:
            return codes[0]
    return dest or None


def _dynamic_areas_from_days(city_code: str, city_name: str, days: list[dict],
                             centre: tuple[float, float] | None) -> list[dict]:
    """為沒有預建 stay_areas 的全球城市，依已排景點座標自動算出 1–2 個住宿聚落中心。"""
    pts: list[tuple[float, float, str]] = []
    day_centroids: list[tuple[int, float, float, str]] = []
    for day in days:
        if (day.get("area") or {}).get("kind") == "excursion":
            continue
        d_pts = []
        for item in day.get("items", []):
            lat, lon = item.get("lat"), item.get("lon")
            if lat is None or lon is None:
                continue
            if centre and cities.distance_m(centre[0], centre[1], lat, lon) > CITY_STOP_RADIUS_M:
                continue
            d_pts.append((float(lat), float(lon)))
            pts.append((float(lat), float(lon), item.get("name") or ""))
        if d_pts:
            clat = sum(p[0] for p in d_pts) / len(d_pts)
            clon = sum(p[1] for p in d_pts) / len(d_pts)
            label = (day.get("area") or {}).get("name") or f"第 {day['day_index']} 天活動區"
            day_centroids.append((len(d_pts), clat, clon, label))
    if not pts:
        if not centre:
            return []
        return [{
            "id": f"{city_code}:center",
            "city_code": city_code,
            "name": f"{city_name}市中心",
            "name_en": f"{city_name} Center",
            "lat": centre[0],
            "lon": centre[1],
            "radius_m": 1500,
            "hub_station": f"{city_name}市中心",
            "sort_order": 10,
        }]

    avg_lat = sum(p[0] for p in pts) / len(pts)
    avg_lon = sum(p[1] for p in pts) / len(pts)
    out = [{
        "id": f"{city_code}:itinerary-center",
        "city_code": city_code,
        "name": f"{city_name}行程核心區",
        "name_en": f"{city_name} Core",
        "lat": round(avg_lat, 5),
        "lon": round(avg_lon, 5),
        "radius_m": 1500,
        "hub_station": f"{city_name}核心區",
        "sort_order": 10,
    }]
    # 若有另一個距離核心區 >= 1.5 公里的熱門活動區，一併提供作備選
    day_centroids.sort(key=lambda r: -r[0])
    for _, clat, clon, label in day_centroids:
        if cities.distance_m(avg_lat, avg_lon, clat, clon) >= 1500.0:
            out.append({
                "id": f"{city_code}:cluster-2",
                "city_code": city_code,
                "name": f"{label}周邊",
                "name_en": label,
                "lat": round(clat, 5),
                "lon": round(clon, 5),
                "radius_m": 1500,
                "hub_station": label,
                "sort_order": 20,
            })
            break
    return out


def _resolve_city_code(raw: str | None) -> str | None:
    if not raw:
        return None
    up = raw.strip().upper()
    if cities.areas_of(up):
        return up
    mapped = cities.for_airport(up)
    if mapped and cities.areas_of(mapped):
        return mapped
    for code in cities.resolve(raw):
        if cities.areas_of(code):
            return code
    return None


def _analyse_city_days(city_code: str, days: list[dict], checkin: str, checkout: str,
                       adults: int | None, rooms: int | None, trip_id: str) -> dict | None:
    areas = cities.areas_of(city_code)
    centre = cities.coords_of(city_code)
    city_label = cities.name(city_code) or city_code
    if not areas:
        areas = _dynamic_areas_from_days(city_code, city_label, days, centre)
    if not areas:
        return None
    if centre is None:
        centre = (areas[0]["lat"], areas[0]["lon"])
    usable_days: list[dict] = []
    excursion_days = 0
    total_points = 0
    for day in days:
        if (day.get("area") or {}).get("kind") == "excursion":
            excursion_days += 1
            continue
        points = []
        for item in day.get("items", []):
            if item.get("lat") is None or item.get("lon") is None:
                continue
            if cities.distance_m(centre[0], centre[1], item["lat"], item["lon"]) > CITY_STOP_RADIUS_M:
                continue
            finish = _minutes(item.get("planned_end"))
            weight = 1.35 if finish is not None and finish >= LATE_FINISH_MIN else 1.0
            if item.get("kind") == "food":
                weight *= 0.85
            points.append({"lat": item["lat"], "lon": item["lon"],
                           "name": item.get("name"), "weight": weight,
                           "late": finish is not None and finish >= LATE_FINISH_MIN})
        if points:
            usable_days.append({"day_index": day["day_index"], "points": points})
            total_points += len(points)
    if not usable_days:
        return None

    ranked = []
    for area in areas:
        day_distances = []
        late_distances = []
        for day in usable_days:
            weighted = 0.0
            weights = 0.0
            for point in day["points"]:
                distance = min(DISTANCE_CAP_M, cities.distance_m(
                    area["lat"], area["lon"], point["lat"], point["lon"]))
                weighted += distance * point["weight"]
                weights += point["weight"]
                if point["late"]:
                    late_distances.append(distance)
            day_distances.append(weighted / max(weights, 1.0))
        average = sum(day_distances) / len(day_distances)
        late_average = (sum(late_distances) / len(late_distances)
                        if late_distances else None)
        ranked.append({
            **area,
            "average_distance_km": round(average / 1000, 1),
            "late_distance_km": (round(late_average / 1000, 1)
                                 if late_average is not None else None),
            "score": average + (late_average or average) * 0.18,
        })
    ranked.sort(key=lambda row: (row["score"], row.get("sort_order") or 999))
    for rank, area in enumerate(ranked, start=1):
        area["rank"] = rank
        area.pop("score", None)
        reasons = [
            f"按每天等權計算，與市區行程點的直線距離平均約 {area['average_distance_km']} km",
            f"以 {area.get('hub_station') or area['name']} 作為住宿搜尋中心",
        ]
        if area["late_distance_km"] is not None:
            reasons.append(f"晚間 19:30 後結束的地點平均約 {area['late_distance_km']} km")
        area["reasons"] = reasons

    confidence = "high" if len(usable_days) >= 5 and total_points >= 15 else \
        "medium" if len(usable_days) >= 2 and total_points >= 5 else "low"
    return {
        "trip_id": trip_id,
        "city_code": city_code,
        "city_name": cities.name(city_code),
        "checkin": checkin,
        "checkout": checkout,
        "adults": adults,
        "rooms": rooms,
        "confidence": confidence,
        "evidence": {"city_days": len(usable_days), "points": total_points,
                     "excursion_days_excluded": excursion_days,
                     "method": "每日等權、晚歸加權、直線距離；不是大眾運輸時間"},
        "areas": ranked,
        "recommended_area": ranked[0],
    }


def analyse(trip_id: str) -> dict:
    """Rank configured stay areas by the distribution of scheduled city stops."""
    trip = trips.get((trip_id or "").strip())
    plan = itinerary.plan((trip_id or "").strip())
    if not trip or plan is None:
        return {"error": "找不到這趟旅程"}
    if not trip.get("return_date"):
        return {"error": "這趟旅程沒有回程日期，算不出住宿晚數"}

    # Multi-city segments if trip has multi_city entries
    mc_segments = [s for s in (trip.get("multi_city") or []) if isinstance(s, dict)]
    if len(mc_segments) >= 2:
        seg_results = []
        for seg in mc_segments:
            sc = _resolve_city_code(seg.get("city_code") or seg.get("airport") or seg.get("city"))
            ci = seg.get("checkin") or seg.get("start_date") or trip["depart_date"]
            co = seg.get("checkout") or seg.get("end_date") or trip["return_date"]
            seg_days = [
                d for d in plan.get("days", [])
                if (seg.get("days") and d["day_index"] in seg["days"])
                or (d.get("date") and ci <= d["date"] <= co)
            ]
            if sc and seg_days:
                res = _analyse_city_days(
                    sc, seg_days, ci, co,
                    trip.get("adults"), trip.get("rooms"), trip_id,
                )
                if res:
                    seg_results.append(res)
        if seg_results:
            primary = seg_results[0]
            return {
                **primary,
                "nights": trip.get("nights"),
                "multi_city": True,
                "segments": seg_results,
            }

    city_code = _city_code(trip)
    if not city_code:
        return {"error": "無法辨識目的地城市，請先確認旅程目的地"}

    res = _analyse_city_days(
        city_code, plan.get("days", []),
        trip["depart_date"], trip["return_date"],
        trip.get("adults"), trip.get("rooms"), trip_id,
    )
    if res is None:
        return {"error": "行程裡還沒有足夠的市區景點座標，先排幾個景點再推薦住宿"}
    res["nights"] = trip.get("nights")
    return res


def recommend(trip_id: str, *, area_id: str | None = None,
              budget_nightly: float | None = None,
              min_rating: float | None = None, limit: int = 6) -> dict:
    """Analyse the itinerary, then search stays in the selected (or top-ranked) area.

    Falls back to free OpenStreetMap real hotel discovery + brand insights + live
    booking comparison links when no paid stay price provider is configured.
    """
    analysis = analyse(trip_id)
    if analysis.get("error"):
        return analysis
    areas = analysis.get("areas") or []
    target_area = next((a for a in areas if area_id and a.get("id") == area_id), None) or analysis["recommended_area"]
    lim = max(1, min(int(limit or 6), 9))
    request = stay_api.StaySearchRequest(
        city=analysis["city_code"], checkin=analysis["checkin"],
        checkout=analysis["checkout"], adults=analysis["adults"],
        area_id=target_area["id"],
        budget_nightly=budget_nightly, min_rating=min_rating,
        limit=lim,
    )
    try:
        search_res = stay_api.stay_search(request)
        return {"analysis": analysis, "selected_area": target_area, "search": search_res}
    except HTTPException as exc:
        if exc.status_code == 503 and maps_osm.enabled():
            return {
                "analysis": analysis,
                "selected_area": target_area,
                "search": _free_osm_stay_search(analysis, target_area, limit=lim),
            }
        raise
