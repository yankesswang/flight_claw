"""Recommend where to stay from the itinerary that already exists.

The model may explain the result, but it does not choose the neighbourhood.
That choice is geometry over verified itinerary coordinates: each day gets the
same vote, late finishes matter more, and excursion coordinates are excluded so
a day in Himeji does not suggest sleeping halfway between Osaka and Himeji.
"""

from __future__ import annotations

try:
    from . import cities, itinerary, stay_api, trips
except ImportError:
    import cities
    import itinerary
    import stay_api
    import trips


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
    return None


def analyse(trip_id: str) -> dict:
    """Rank configured stay areas by the distribution of scheduled city stops."""
    trip = trips.get((trip_id or "").strip())
    plan = itinerary.plan((trip_id or "").strip())
    if not trip or plan is None:
        return {"error": "找不到這趟旅程"}
    if not trip.get("return_date"):
        return {"error": "這趟旅程沒有回程日期，算不出住宿晚數"}

    city_code = _city_code(trip)
    areas = cities.areas_of(city_code or "")
    centre = cities.coords_of(city_code or "")
    if not city_code or not areas or not centre:
        return {"error": "這個城市還沒有可比較的住宿區域資料"}

    usable_days: list[dict] = []
    excursion_days = 0
    total_points = 0
    for day in plan.get("days", []):
        if (day.get("area") or {}).get("kind") == "excursion":
            excursion_days += 1
            continue
        points = []
        for item in day.get("items", []):
            if item.get("lat") is None or item.get("lon") is None:
                continue
            if cities.distance_m(centre[0], centre[1], item["lat"], item["lon"]) \
                    > CITY_STOP_RADIUS_M:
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
        return {"error": "行程裡還沒有足夠的市區景點座標，先排幾個景點再推薦住宿"}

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
        "checkin": trip["depart_date"],
        "checkout": trip["return_date"],
        "nights": trip.get("nights"),
        "adults": trip.get("adults"),
        "rooms": trip.get("rooms"),
        "confidence": confidence,
        "evidence": {"city_days": len(usable_days), "points": total_points,
                     "excursion_days_excluded": excursion_days,
                     "method": "每日等權、晚歸加權、直線距離；不是大眾運輸時間"},
        "areas": ranked,
        "recommended_area": ranked[0],
    }


def recommend(trip_id: str, *, budget_nightly: float | None = None,
              min_rating: float | None = None, limit: int = 5) -> dict:
    """Analyse the itinerary, then use the existing stay search in the best area."""
    analysis = analyse(trip_id)
    if analysis.get("error"):
        return analysis
    request = stay_api.StaySearchRequest(
        city=analysis["city_code"], checkin=analysis["checkin"],
        checkout=analysis["checkout"], adults=analysis["adults"],
        area_id=analysis["recommended_area"]["id"],
        budget_nightly=budget_nightly, min_rating=min_rating,
        limit=max(1, min(int(limit or 5), 9)),
    )
    return {"analysis": analysis, "search": stay_api.stay_search(request)}
