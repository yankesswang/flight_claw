"""Places API (New)：找地點。

規則直接繼承 google-maps skill，每一條背後都有一次實測事故：

  * **「附近有什麼」是一次呼叫，區域寫在 query 裡。** 先 geocode 再搜尋是多花一次
    錢走到同一個答案。
  * **使用者指名了一家店就傳 `expected_name`。** 找不到要說找不到，
    絕不可以拿另一家的地址頂替 —— 行程排錯，使用者是到了現場才知道。
  * **名稱逐字照抄 `displayName`，不翻譯也不音譯。** 追問只能用原名查回去，
    而且他到當地要拿這個名字問路。
  * **營業時間有就用，沒有就說沒有。** 不憑印象填，因為排程會拿它去擋公休日。

FieldMask 是成本旋鈕，跟回給模型的 token 修剪是兩件事：這裡修的是 Google 的帳單。
候選只買排程需要的最小集合，真的進了行程才買評論那一級。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

try:
    from .. import usage
    from ..database import get_session
    from . import client, osm
    from .models import MapsCallLog, MapsPhotoCache, MapsPlaceCache
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import usage
    from database import get_session
    from maps import client, osm
    from maps.models import MapsCallLog, MapsPhotoCache, MapsPlaceCache

TEXT_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
DETAILS_URL = "https://places.googleapis.com/v1/places"

# 一份 FieldMask，不是兩份。
#
# 原本設計成兩段式：候選只買排程要的欄位，真的加進行程才買照片與介紹。前提是
# Place Details 拿得到那些欄位 —— **而它拿不到**。實測（2026-08-26）：
#
#   GET /v1/{place_id} 走代理           → 回空物件，FieldMask 走 header 或 query 都一樣
#   GOOGLE_MAPS_GET_PLACE_DETAILS       → 只回 displayName / formattedAddress / id，
#                                          而且是英文（封裝 action 的固定子集）
#   POST /v1/places:searchText 走代理    → 照片、中文介紹、評分全都有
#
# 所以 searchText 是唯一的路，兩段式沒有第二段可分。改成一份完整的 mask，成本改用
# `limit` 控制：使用者在找一個特定地點時本來就只需要三五筆，不需要 20 筆。
SEARCH_FIELDS = ",".join(f"places.{f}" for f in (
    "id", "displayName", "formattedAddress", "location", "types",
    "rating", "userRatingCount", "regularOpeningHours", "primaryTypeDisplayName",
    # 以下是「圖文並茂」的全部內容。editorialSummary 是 Google 自己寫的一句話，
    # 中文的（「這座受人景仰的城堡可追溯至 1597 年…」），比任何自動生成的都準。
    "editorialSummary", "photos", "websiteUri", "priceLevel",
))

PHOTO_MEDIA_URL = "https://places.googleapis.com/v1/{name}/media"

WEEKDAY_FROM_GOOGLE = {0: 6, 1: 0, 2: 1, 3: 2, 4: 3, 5: 4, 6: 5}  # 週日=0 → 週一=0

# 一個「可以去的地方」至少會有這兩種 type 之一。
PLACE_LIKE_TYPES = {"point_of_interest", "establishment"}
# 行政區。它們是地圖上的**範圍**，不是行程的一站。
#
# `route`（街道／步道）曾經在這張表裡，而它擋掉了「哲學之道」「先斗町」——
# 那兩個是真的會去走一小時的地方，不是行政區。一條街跟一座城市的差別是：
# 街走得完，城市走不完。所以 route 移到下面那組「要看情況」的 type 裡：
# 只有在它同時帶著 political（行政意義上的路名／地址）時才擋。
ADMIN_TYPES = {
    "locality", "country", "postal_code", "street_address",
    "administrative_area_level_1", "administrative_area_level_2",
    "administrative_area_level_3", "sublocality", "neighborhood", "plus_code",
}
# 這幾個自己出現不算行政區，跟 political 一起出現才算。
SOFT_ADMIN_TYPES = {"route", "political"}


def is_place_like(place: dict) -> bool:
    """這個結果是「一個可以去的地方」，還是「一塊行政區」？

    問「馬尼拉堡」Google 回**馬尼拉**（types 只有 locality/political）—— 整座城市。
    把它排進行程會變成「09:00–11:00 馬尼拉」，看起來像個景點但不是。

    為什麼用 type 而不是比對名字：**比對名字分不出來。**「Intramuros」跟「古城區」
    零字元重疊卻是同一個地方，「馬尼拉」跟「馬尼拉堡」重疊三個字卻是兩回事。
    語言會變、長短會變，但一個景點永遠帶著 point_of_interest / establishment。
    """
    types = set(place.get("types") or [])
    if not types:
        return True          # 沒給 types 就不擋 —— 缺欄位不是拒絕的理由
    if types & PLACE_LIKE_TYPES:
        return True
    if types & ADMIN_TYPES:
        return False
    # route + political = 一條路名（地址的一部分）；route 自己 = 一條走得完的街。
    return not SOFT_ADMIN_TYPES.issubset(types)


def _utcnow():
    return datetime.now(timezone.utc)


def _log(endpoint: str, trip_id: str | None, ok: bool = True, error: str | None = None):
    """同 routes._log：地圖明細一本，全站花費帳一本（多了「誰叫的」）。"""
    with get_session() as session:
        session.add(MapsCallLog(endpoint=endpoint, elements=1, trip_id=trip_id,
                                ok=1 if ok else 0, error=error, at=_utcnow()))
        session.commit()
    usage.record("composio_maps", endpoint, units=1, ok=ok, error=error,
                 subject=trip_id or None)


ALL_DAY = [["00:00", "23:59"]]


def opening_hours(place: dict) -> str | None:
    """把 Google 的 periods 轉成排程看得懂的形狀，週一 = 0。

    兩個會靜靜出事的地方，都在這裡處理掉：

    **一、星期偏移。** Google 用週日 = 0，Python 的 `date.weekday()` 用週一 = 0。
    這是那種「測試全過、上線之後每家店的公休日都差一天」的錯。轉換只做一次。

    **二、24 小時營業的編碼。** Google 對全天候營業的地方回**一個** period：
    `day: 0`、`hour: 0`、**而且沒有 `close` 欄位**。八坂神社就是這樣。

        {"periods": [{"open": {"day": 0, "hour": 0, "minute": 0}}]}

    照「periods 裡沒出現的日子就是公休」去讀，這會變成「只有週日有開，週一到週六
    公休」—— 然後排程就正確地把使用者指名要去的神社從星期六踢掉，而畫面上完全
    看不出發生過什麼事。實測踩到過（2027-04-10 的京都行程，八坂神社憑空消失）。

    所以：**任何一個沒有 `close` 的 period 都代表連續營業**，直接當七天全開。

    「periods 裡沒出現 = 公休」這個推論本身是對的（真的週二公休的店，Google 回的
    就是六個 period 且缺週二），只是不能套在連續營業的編碼上。
    """
    hours = place.get("regularOpeningHours") or {}
    periods = hours.get("periods") or []
    if not periods:
        return None

    # 連續營業：一個沒有收攤時間的 period 管的是整個禮拜，不是那一天。
    if any(not (period.get("close") or {}) for period in periods):
        return json.dumps({"periods": {str(d): list(ALL_DAY) for d in range(7)},
                           "always_open": True}, ensure_ascii=False)

    out: dict[str, list] = {}
    closed = set(range(7))
    for period in periods:
        start, end = period.get("open") or {}, period.get("close") or {}
        day = start.get("day")
        if day is None:
            continue
        weekday = WEEKDAY_FROM_GOOGLE.get(int(day))
        if weekday is None:
            continue
        closed.discard(weekday)
        opens = f"{int(start.get('hour', 0)):02d}:{int(start.get('minute', 0)):02d}"
        # 跨午夜（18:00–02:00）：收攤日跟開門日不同。對排程來說「那天從 18:00
        # 之後都開著」就夠了，收到隔天幾點不影響這一天塞不塞得下。
        if end.get("day") is not None and int(end["day"]) != int(day):
            shuts = "23:59"
        else:
            shuts = f"{int(end.get('hour', 23)):02d}:{int(end.get('minute', 59)):02d}"
        out.setdefault(str(weekday), []).append([opens, shuts])

    if not out:
        return None
    payload = {"periods": out}
    if closed:
        payload["closed_weekdays"] = sorted(closed)
    return json.dumps(payload, ensure_ascii=False)


def _photo(place: dict) -> dict | None:
    """第一張照片。**attribution 一起帶走** —— Google 的授權條款要求顯示拍攝者，
    而一個沒有出處的欄位，畫面上就不會有人記得補。"""
    photos = place.get("photos") or []
    if not photos:
        return None
    first = photos[0]
    authors = [a.get("displayName") for a in (first.get("authorAttributions") or [])
               if a.get("displayName")]
    return {
        "name": first.get("name"),
        "width": first.get("widthPx"),
        "height": first.get("heightPx"),
        "attribution": authors[0] if authors else None,
        "count": len(photos),
    }


def _summarize(place: dict) -> dict:
    location = place.get("location") or {}
    return {
        "place_id": place.get("id"),
        "name": (place.get("displayName") or {}).get("text"),
        "address": place.get("formattedAddress"),
        "lat": location.get("latitude"),
        "lon": location.get("longitude"),
        "rating": place.get("rating"),
        "review_count": place.get("userRatingCount"),
        "primary_type": (place.get("primaryTypeDisplayName") or {}).get("text"),
        "types": place.get("types") or [],
        "place_like": is_place_like(place),
        "hours_json": opening_hours(place),
        "website": place.get("websiteUri"),
        "phone": place.get("nationalPhoneNumber"),
        "price_level": place.get("priceLevel"),
        # Google 自己寫的一句話介紹。有就用，沒有就沒有 —— 不叫模型生成一句，
        # 因為那會是一句讀起來很像事實的推測。
        "summary": (place.get("editorialSummary") or {}).get("text"),
        "photo": _photo(place),
        "source": place.get("source") or "google",
    }


def _cache(summary: dict, raw: dict, language: str) -> None:
    if not summary.get("place_id"):
        return
    with get_session() as session:
        row = session.get(MapsPlaceCache, summary["place_id"])
        if row is None:
            row = MapsPlaceCache(place_id=summary["place_id"])
            session.add(row)
        row.name = summary.get("name")
        row.address = summary.get("address")
        row.lat, row.lon = summary.get("lat"), summary.get("lon")
        row.language = language
        row.payload_json = json.dumps(raw, ensure_ascii=False)
        row.fetched_at = _utcnow()
        session.commit()


def _search_google(query: str, *, limit: int, language: str, region: str,
                   bias: dict | None, trip_id: str | None) -> list[dict]:
    body: dict = {
        "textQuery": query,
        "maxResultCount": max(1, min(int(limit), 20)),
        "languageCode": language,
        "regionCode": region,
    }
    if bias:
        body["locationBias"] = {"circle": {
            "center": {"latitude": bias["lat"], "longitude": bias["lon"]},
            "radius": float(bias.get("radius_m") or 3000),
        }}
    try:
        data = client.proxy("POST", TEXT_SEARCH_URL, body=body,
                            headers={"X-Goog-FieldMask": SEARCH_FIELDS})
    except (client.MapsError, client.MapsUnconfigured) as exc:
        if client.is_quota_error(exc):
            client.mark_google_quota_exceeded(str(exc))
        _log("places:searchText", trip_id, ok=False, error=str(exc)[:300])
        raise
    _log("places:searchText", trip_id)

    places = []
    for raw in (data.get("places") or []):
        summary = _summarize(raw)
        _cache(summary, raw, language)
        places.append(summary)
    return places


def _search_osm(query: str, *, limit: int, language: str,
                expected_name: str, bias: dict | None) -> list[dict]:
    hits = osm.search(
        query, limit=limit, language=language,
        expected_name=expected_name, bias=bias,
    )
    for summary in hits:
        _cache(summary, {"_osm_summary": summary}, language)
    return hits


def search(query: str, *, limit: int = 8, language: str = "zh-TW",
           region: str = "TW", expected_name: str = "",
           bias: dict | None = None, trip_id: str | None = None) -> dict:
    """一次文字搜尋。雙軌自動切換：優先免費 OSM（方案 B）或直連 Google（方案 A），配額滿自動降級。"""
    query = (query or "").strip()
    if not query:
        return {"query": query, "places": [], "found_count": 0}

    places: list[dict] = []
    source = "google"

    if client.prefer_osm_for_places():
        osm_err = None
        try:
            places = _search_osm(
                query, limit=limit, language=language,
                expected_name=expected_name, bias=bias,
            )
            source = "osm"
        except Exception as exc:  # noqa: BLE001
            osm_err = exc
        if not places and client.can_use_google():
            try:
                places = _search_google(
                    query, limit=limit, language=language, region=region,
                    bias=bias, trip_id=trip_id,
                )
                source = "google"
            except (client.MapsError, client.MapsUnconfigured):
                if osm_err is not None:
                    raise
                places = []
                source = "osm"
        elif osm_err is not None and not places:
            raise client.MapsError(f"OpenStreetMap 地點搜尋失敗：{osm_err}") from osm_err
    else:
        try:
            places = _search_google(
                query, limit=limit, language=language, region=region,
                bias=bias, trip_id=trip_id,
            )
            source = "google"
        except (client.MapsError, client.MapsUnconfigured):
            if client.osm_enabled() and client.provider_mode() != "google_only":
                try:
                    places = _search_osm(
                        query, limit=limit, language=language,
                        expected_name=expected_name, bias=bias,
                    )
                    source = "osm"
                except Exception:
                    raise
            else:
                raise

    result = {"query": query, "places": places, "found_count": len(places), "source": source}
    if expected_name:
        wanted = expected_name.strip().lower()
        # 雙向比對：Google 常常回一個比使用者說法更短的官方名（「聖奧古斯丁教堂」
        # → 「聖奧古斯丁」）。只查單邊會把對的結果判成查無。
        found = any(wanted in (p.get("name") or "").lower()
                    or (p.get("name") or "").lower() in wanted
                    for p in places)
        result["expected_name"] = expected_name
        result["expected_name_found"] = found
        if not found:
            # skill 第 6 條。這句話要原樣傳到畫面上 —— 「找不到」和「找到了別家」
            # 從使用者那邊看起來一模一樣，除非有人講出來。
            result["name_note"] = (
                f"沒有找到「{expected_name}」。下面列的是附近的其他選擇，"
                "不是它 —— 不要把它們的地址或電話當成它的。")
    return result


def details(place_id: str, *, language: str = "zh-TW",
            trip_id: str | None = None) -> dict | None:
    """一個地點的完整資料，**只從快取拿**。

    不打 Place Details：這個連線拿不到（見上面 SEARCH_FIELDS 的註解）。呼叫它會
    得到一個空物件，而空物件經過 `_summarize` 會變成一包欄位齊全、值全是 None 的
    資料 —— 看起來像一個「沒有照片沒有評分的地點」，而不是像一次失敗。這種靜靜的
    降級最難查，所以這裡直接不做那件事。

    地點一定是先被搜尋到才會被加進行程，而搜尋會把整包存進 `MapsPlaceCache`。
    所以快取沒有，就是真的沒有 —— 回 None，讓呼叫端去說「請先搜尋一次」。
    """
    place_id = (place_id or "").strip().removeprefix("places/")
    if not place_id:
        return None
    with get_session() as session:
        row = session.get(MapsPlaceCache, place_id)
        if row is None or not row.payload_json:
            return None
        try:
            payload = json.loads(row.payload_json)
            if isinstance(payload, dict) and isinstance(payload.get("_osm_summary"), dict):
                return dict(payload["_osm_summary"])
            return _summarize(payload)
        except (ValueError, TypeError):
            return None


# photoUri 會過期，但 Google 沒說多久。落地存 6 天，過期的風險交給前端的
# `<img onerror>` 重解一次 —— 最壞是一張圖閃一下就自己好了，換來的是重看同一份
# 行程不用再付一輪錢。詳見 models.MapsPhotoCache。
PHOTO_TTL_SECONDS = 6 * 24 * 3600


def cache_summary(summary: dict, language: str = "zh-TW") -> None:
    """把 OSM／外部候選地點寫入 MapsPlaceCache，供一鍵加入或替換行程使用。"""
    _cache(summary, {"_osm_summary": summary}, language)


def photo_uri(photo_name: str, *, max_width: int = 900,
              trip_id: str | None = None, refresh: bool = False) -> str | None:
    """把 photo 資源名換成瀏覽器可以直接載入的網址。

    Wikimedia Commons 的直連 URL 直接放行（不經 Google）；Google 的 photo 資源名
    則走 Places Media API + 本地 6 天快取。
    """
    from datetime import timedelta

    photo_name = (photo_name or "").strip()
    if not photo_name:
        return None
    if photo_name.startswith((
        "https://upload.wikimedia.org/",
        "https://thumb.wikimedia.org/",
        "https://commons.wikimedia.org/",
    )):
        return photo_name

    if not refresh:
        with get_session() as session:
            row = session.get(MapsPhotoCache, photo_name)
            if (row is not None and row.uri and row.max_width == max_width
                    and row.fetched_at
                    and row.fetched_at.replace(tzinfo=timezone.utc)
                    > _utcnow() - timedelta(seconds=PHOTO_TTL_SECONDS)):
                return row.uri

    try:
        data = client.proxy("GET", PHOTO_MEDIA_URL.format(name=photo_name),
                            query={"maxWidthPx": str(max_width), "skipHttpRedirect": "true"})
    except (client.MapsError, client.MapsUnconfigured) as exc:
        _log("places:photo", trip_id, ok=False, error=str(exc)[:300])
        raise
    _log("places:photo", trip_id)

    uri = data.get("photoUri")
    if uri:
        with get_session() as session:
            row = session.get(MapsPhotoCache, photo_name)
            if row is None:
                row = MapsPhotoCache(photo_name=photo_name)
                session.add(row)
            row.uri, row.max_width, row.fetched_at = uri, max_width, _utcnow()
            session.commit()
    return uri
