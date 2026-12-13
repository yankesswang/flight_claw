"""Routes API v2：兩點之間要多久。

## 省錢的地方只有一個：全部命中就完全不呼叫

`computeRouteMatrix` 收的是一個矩形（origins × destinations），不是任意的配對集合。
所以做法是：算出還缺哪些配對 → 取這些配對用到的 origin 與 destination 集合 →
請求那一塊矩形。多要到的格子也一起進快取，不浪費。

**但別指望這個矩形會比整張小。** 加一個點之後缺的是 2n 對散在四處的配對，推導出來
的矩形通常就是整張。而且我們走的是 Composio，**它按呼叫次數計價，不是按 element**
—— 一次 9 格比兩次 6 格便宜，拆小反而虧。矩形推導留著是為了將來換直連 Google key
（那邊按 element 計價）時它才開始有意義，現在它只是不礙事。

真正省錢的是快取：使用者調順序、改停留時間、砍一個點，全部命中，**一次呼叫都不送**。
那才是這一層存在的理由。

## 大眾運輸這裡拿不到

實測（2026-08-24，auth config `ac_JK0AdrGp2g5_`，OAUTH2）：TRANSIT 回空 routes 與
ROUTE_NOT_FOUND，舊版 Distance Matrix 回 REQUEST_DENIED「You must use an API key」。

所以 `best_mode()` 只在 WALK 與 DRIVE 之間選，而且**開車時間絕不假裝成搭車時間** ——
京都的公車常常比開車慢，把 DRIVE 講成轉乘會讓人趕不上。走不到的距離回 DRIVE 並
標 `mode_note`，讓畫面說得出「這是開車時間，搭車通常更久」。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

try:
    from .. import cities, usage
    from ..database import get_session
    from . import client, osm
    from .models import MapsCallLog, MapsRouteCache
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import cities
    import usage
    from database import get_session
    from maps import client, osm
    from maps.models import MapsCallLog, MapsRouteCache

MATRIX_URL = "https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix"
ROUTE_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
MATRIX_FIELDS = "originIndex,destinationIndex,duration,distanceMeters,condition"
ROUTE_FIELDS = "routes.duration,routes.distanceMeters,routes.polyline.encodedPolyline"

# 走得到就用走的。這條線跟 itinerary.WALK_MAX_M 是同一個判斷，只是那邊估、這邊查。
WALK_MAX_M = 1200.0
# 一次矩陣最多幾個點。Google 的上限是 625 個 element，但成本是按 element 算的 ——
# 12×12 = 144 已經是一天行程的合理上限，再多就該拆天而不是多付錢。
MAX_MATRIX_POINTS = 12


def _utcnow():
    return datetime.now(timezone.utc)


def _round(value: float) -> float:
    return round(float(value), 5)


def _key(a: tuple, b: tuple, mode: str) -> str:
    return f"{_round(a[0])},{_round(a[1])}|{_round(b[0])},{_round(b[1])}|{mode}"


def _osm_key(a: tuple, b: tuple, mode: str) -> str:
    return f"osm|{_key(a, b, mode)}"


def best_mode(a: tuple, b: tuple) -> str:
    return "WALK" if cities.distance_m(a[0], a[1], b[0], b[1]) <= WALK_MAX_M else "DRIVE"


def _log(endpoint: str, elements: int, trip_id: str | None,
         ok: bool = True, error: str | None = None) -> None:
    """兩本帳：`maps_call_log` 是地圖自己的明細，`api_usage` 是全站的花費帳。

    後者多的那一欄是 `actor` —— 同一次 computeRouteMatrix，是使用者按了「重排
    這天」還是排程在背景重算，帳單上長得一模一樣，只有這裡分得出來。
    """
    with get_session() as session:
        session.add(MapsCallLog(endpoint=endpoint, elements=elements, trip_id=trip_id,
                                ok=1 if ok else 0, error=error, at=_utcnow()))
        session.commit()
    usage.record("composio_maps", endpoint, units=max(1, elements), ok=ok,
                 error=error, subject=trip_id or None)


def _cached(keys: list[str]) -> dict[str, dict]:
    if not keys:
        return {}
    with get_session() as session:
        rows = session.query(MapsRouteCache).filter(MapsRouteCache.key.in_(keys)).all()
        return {r.key: {
            "duration_seconds": r.duration_seconds,
            "distance_meters": r.distance_meters,
            "condition": r.condition,
            "travel_mode": r.travel_mode,
            "polyline": r.polyline,
            "basis": "osm" if r.key.startswith("osm|") else "google",
        } for r in rows}


def _store(key: str, mode: str, cell: dict) -> None:
    with get_session() as session:
        row = session.get(MapsRouteCache, key)
        if row is None:
            row = MapsRouteCache(key=key, travel_mode=mode)
            session.add(row)
        row.duration_seconds = cell.get("duration_seconds")
        row.distance_meters = cell.get("distance_meters")
        row.condition = cell.get("condition")
        row.polyline = cell.get("polyline")
        row.fetched_at = _utcnow()
        session.commit()


def _seconds(value) -> int | None:
    """Routes 回的是 "650s" 這種字串。"""
    if value is None:
        return None
    text = str(value).strip()
    if text.endswith("s"):
        text = text[:-1]
    try:
        return int(float(text))
    except ValueError:
        return None


def matrix(points: list[tuple], mode: str, *, pairs: list[tuple] | None = None,
           trip_id: str | None = None) -> dict:
    """指定配對的時間與距離。回傳 {(i, j): leg}，查不到的配對就不在裡面。

    `pairs` 留空代表全部配對。傳進來的話只算那些 —— 一天的行程裡近距離的用走的、
    遠距離的要搭車，兩種 mode 各自只需要自己那一半，全算就是付兩倍。

    命中快取的配對不會進請求；全部命中就一次呼叫都不花。
    """
    n = len(points)
    if n < 2:
        return {}
    if n > MAX_MATRIX_POINTS:
        raise client.MapsError(
            f"一次矩陣最多 {MAX_MATRIX_POINTS} 個點，收到 {n} 個 —— 這一天該拆，不是多付錢。")

    wanted = [p for p in (pairs if pairs is not None
                          else [(i, j) for i in range(n) for j in range(n)]) if p[0] != p[1]]
    if not wanted:
        return {}
    keys = {(i, j): _key(points[i], points[j], mode) for i, j in wanted}
    osm_keys = {(i, j): _osm_key(points[i], points[j], mode) for i, j in wanted}
    all_keys = list(keys.values()) + (list(osm_keys.values()) if client.osm_enabled() else [])
    hits = _cached(all_keys)

    out: dict = {}
    missing: list[tuple] = []
    for pair in wanted:
        cell = hits.get(keys[pair])
        if cell is None and client.osm_enabled():
            cell = hits.get(osm_keys[pair])
        if cell is not None:
            if cell.get("condition") == "ROUTE_EXISTS":
                out[pair] = cell
        else:
            missing.append(pair)

    if not missing:
        return out

    # 雙軌策略：WALK / DRIVE 優先使用免費 OSRM（方案 B），失敗再降級補打 Google（方案 A）。
    use_osm_first = mode in ("WALK", "DRIVE") and client.prefer_osm_for_routes()
    if use_osm_first:
        osm_cells = osm.matrix(points, mode, pairs=missing)
        if osm_cells:
            for pair, cell in osm_cells.items():
                _store(_osm_key(points[pair[0]], points[pair[1]], mode), mode, cell)
                out[pair] = cell
            return out
        if not client.can_use_google():
            return out

    # 缺的配對用到哪些 origin / destination，就只請求那一塊矩形。
    origins = sorted({i for i, _ in missing})
    destinations = sorted({j for _, j in missing})
    body = {
        "origins": [{"waypoint": {"location": {"latLng": {
            "latitude": points[i][0], "longitude": points[i][1]}}}} for i in origins],
        "destinations": [{"waypoint": {"location": {"latLng": {
            "latitude": points[j][0], "longitude": points[j][1]}}}} for j in destinations],
        "travelMode": mode,
    }
    elements = len(origins) * len(destinations)
    try:
        data = client.proxy("POST", MATRIX_URL, body=body,
                            headers={"X-Goog-FieldMask": MATRIX_FIELDS})
    except (client.MapsError, client.MapsUnconfigured) as exc:
        if client.is_quota_error(exc):
            client.mark_google_quota_exceeded(str(exc))
        _log("computeRouteMatrix", elements, trip_id, ok=False, error=str(exc)[:300])
        if not use_osm_first and mode in ("WALK", "DRIVE") and client.osm_enabled() and client.provider_mode() != "google_only":
            osm_cells = osm.matrix(points, mode, pairs=missing)
            for pair, cell in osm_cells.items():
                _store(_osm_key(points[pair[0]], points[pair[1]], mode), mode, cell)
                out[pair] = cell
            if osm_cells:
                return out
        raise
    _log("computeRouteMatrix", elements, trip_id)

    for cell in (data.get("items") or data.get("data") or []):
        try:
            i = origins[int(cell.get("originIndex"))]
            j = destinations[int(cell.get("destinationIndex"))]
        except (TypeError, ValueError, IndexError):
            continue
        if i == j:
            continue
        leg = {
            "duration_seconds": _seconds(cell.get("duration")),
            "distance_meters": cell.get("distanceMeters"),
            "condition": cell.get("condition") or "ROUTE_NOT_FOUND",
            "travel_mode": mode,
            "polyline": None,
            "basis": "google",
        }
        # 查不到也存：不存的話每次重排都為了同一個「沒有路」再付一次錢。
        _store(_key(points[i], points[j], mode), mode, leg)
        if leg["condition"] == "ROUTE_EXISTS":
            out[(i, j)] = leg
    return out


def leg(a: tuple, b: tuple, mode: str | None = None, *,
        trip_id: str | None = None, want_polyline: bool = False) -> dict | None:
    """單一起訖。**一對起訖絕不用 1×1 的矩陣去問** —— 一樣計費，但拿不到 polyline。"""
    mode = mode or best_mode(a, b)
    key = _key(a, b, mode)
    okey = _osm_key(a, b, mode)
    lookup = [key, okey] if client.osm_enabled() else [key]
    cached_map = _cached(lookup)
    hit = cached_map.get(key) or cached_map.get(okey)
    if hit is not None and (hit.get("polyline") or not want_polyline):
        return hit if hit.get("condition") == "ROUTE_EXISTS" else None

    use_osm_first = mode in ("WALK", "DRIVE") and client.prefer_osm_for_routes()
    if use_osm_first:
        cell = osm.leg(a, b, mode, want_polyline=want_polyline)
        if cell is not None:
            _store(okey, mode, cell)
            return cell
        if not client.can_use_google():
            return None

    body = {
        "origin": {"location": {"latLng": {"latitude": a[0], "longitude": a[1]}}},
        "destination": {"location": {"latLng": {"latitude": b[0], "longitude": b[1]}}},
        "travelMode": mode,
        "languageCode": "zh-TW",
    }
    try:
        data = client.proxy("POST", ROUTE_URL, body=body,
                            headers={"X-Goog-FieldMask": ROUTE_FIELDS})
    except (client.MapsError, client.MapsUnconfigured) as exc:
        if client.is_quota_error(exc):
            client.mark_google_quota_exceeded(str(exc))
        _log("computeRoutes", 1, trip_id, ok=False, error=str(exc)[:300])
        if not use_osm_first and mode in ("WALK", "DRIVE") and client.osm_enabled() and client.provider_mode() != "google_only":
            cell = osm.leg(a, b, mode, want_polyline=want_polyline)
            if cell is not None:
                _store(okey, mode, cell)
                return cell
        raise
    _log("computeRoutes", 1, trip_id)

    routes = data.get("routes") or []
    if not routes:
        _store(key, mode, {"condition": "ROUTE_NOT_FOUND", "travel_mode": mode})
        return None
    route = routes[0]
    cell = {
        "duration_seconds": _seconds(route.get("duration")),
        "distance_meters": route.get("distanceMeters"),
        "condition": "ROUTE_EXISTS",
        "travel_mode": mode,
        "polyline": (route.get("polyline") or {}).get("encodedPolyline"),
        "basis": "google",
    }
    _store(key, mode, cell)
    return cell


def cached_leg(a: tuple, b: tuple, mode: str | None = None) -> dict | None:
    """只查快取，**絕不打網路**。

    地圖畫線的時候用。畫一張圖不該產生帳單 —— 而如果這個函式會在快取沒中的時候
    去查，那麼「開一次行程分頁」的成本就變成了「當天的路段數」，而使用者按下的
    只是一個分頁。沒有的那幾段前端畫虛線並註明是直線示意。
    """
    mode = mode or best_mode(a, b)
    key = _key(a, b, mode)
    okey = _osm_key(a, b, mode)
    cached_map = _cached([key, okey])
    hit = cached_map.get(key) or cached_map.get(okey)
    if hit is None or hit.get("condition") != "ROUTE_EXISTS":
        return None
    return hit


def spend_summary(trip_id: str | None = None, days: int = 30) -> dict:
    """花了多少。給畫面用 —— 改需求的成本要看得見。"""
    from datetime import timedelta
    since = _utcnow() - timedelta(days=days)
    with get_session() as session:
        query = session.query(MapsCallLog).filter(MapsCallLog.at >= since)
        if trip_id:
            query = query.filter(MapsCallLog.trip_id == trip_id)
        rows = query.all()
    return {
        "calls": len(rows),
        "elements": sum(r.elements or 0 for r in rows),
        "failed": sum(1 for r in rows if not r.ok),
        "days": days,
    }
