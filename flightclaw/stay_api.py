"""HTTP surface for stays. A router, not more lines in api.py.

api.py is already 2,300 lines; the frontend refactor split ui/index.html for
the same reason this is separate — a change to stays should not be able to
break the flight endpoints, and a syntax error should name the feature it
belongs to.

Every route degrades rather than 500s when no provider is configured, because
「尚未設定住宿來源」 is the expected state of a fresh install and it is a
different problem from 「來源壞了」.
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

try:
    from . import cities, settings
    from .stays import advice as stay_advice
    from .stays import entity_match, opportunities, providers, scan, scoring, store
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import cities
    import settings
    from stays import advice as stay_advice
    from stays import entity_match, opportunities, providers, scan, scoring, store

router = APIRouter(prefix="/api/stays", tags=["stays"])


# ---------- request models ----------

class StaySearchRequest(BaseModel):
    city: str
    checkin: str
    checkout: Optional[str] = None
    nights: Optional[int] = None
    adults: Optional[int] = None
    area_id: Optional[str] = None
    profile: Optional[str] = None
    budget_nightly: Optional[float] = None
    min_rating: Optional[float] = None
    min_stars: Optional[float] = None
    free_cancel: Optional[bool] = None
    breakfast: Optional[bool] = None
    non_smoking: Optional[bool] = None
    twin_beds: Optional[bool] = None
    onsen: Optional[bool] = None
    elevator_access: Optional[bool] = None
    min_sqm: Optional[bool] = None
    limit: int = 12
    # A preview does not write. Used by the agent's "just tell me roughly"
    # path, where storing a band the user never looked at would pollute the
    # seasonal baseline with searches nobody acted on.
    persist: bool = True


class StayNameSearchRequest(BaseModel):
    """「我要找這間」。城市仍然必填，而且不是為了方便。

    住宿的價格歷史掛在 stay_properties 上，那張表的 city_code 是 NOT NULL 外鍵
    （DESIGN-stay.md §1.2 / §2.1）：沒有城市就存不進去，存不進去就追蹤不了，
    追蹤不了的搜尋只是一次性的網頁查價。城市同時也讓「東橫INN」這種名字有辦法
    收斂到一間。
    """

    query: str
    city: str
    checkin: str
    checkout: Optional[str] = None
    nights: Optional[int] = None
    adults: Optional[int] = None
    profile: Optional[str] = None
    limit: int = 9
    persist: bool = True


class StayTrackRequest(BaseModel):
    kind: str = "property"
    city: str
    checkin: str
    checkout: str
    adults: Optional[int] = None
    rooms: Optional[int] = None
    property_id: Optional[str] = None
    area_id: Optional[str] = None
    tier_key: Optional[str] = None
    profile: Optional[str] = None
    target_nightly: Optional[float] = None
    board: str = "住宿"
    flight_id: Optional[str] = None


class StayBookingRequest(BaseModel):
    """What you booked. Deliberately two required fields and nothing else.

    This competes with 「訂完就把分頁關掉」, so anything that can be inherited
    from the pinned property is inherited rather than asked for.
    """

    booked_price: float
    currency: Optional[str] = None
    free_cancel_until: Optional[str] = None
    property_id: Optional[str] = None
    room_type: Optional[str] = None
    tax_included: Optional[bool] = None
    breakfast: Optional[bool] = None
    confirmation_ref: Optional[str] = None
    platform: Optional[str] = None


class StayAlertRuleRequest(BaseModel):
    on_target: Optional[bool] = None
    on_drop_pct: Optional[float] = None
    on_new_low: Optional[bool] = None
    on_rebook: Optional[bool] = None
    on_cancel_deadline: Optional[bool] = None
    max_per_day: Optional[int] = None
    paused: Optional[bool] = None
    auto_archive: Optional[bool] = None


class StayFillRequest(BaseModel):
    """補齊畫面上這些組合的住宿價格帶。

    Explicit rather than automatic: switching the cost toggle must not silently
    spend the day's crawl budget. The user sees how many lookups it costs and
    asks for them.
    """

    cells: list[dict]


class StayProfileRequest(BaseModel):
    spec: dict
    is_default: bool = False


# ---------- helpers ----------

def _resolve_city(raw: str) -> str:
    """Accept a city code, an airport code, or a name — one entry point.

    The UI sends city codes, the agent sends whatever the user said, and the
    calendar sends airport codes because that is what a flight row carries.
    Guessing separately in three places is how they drift.
    """
    matches = cities.resolve(raw)
    if not matches:
        raise HTTPException(404, f"找不到城市：{raw}")
    return matches[0]


def _nights(req) -> int:
    if req.nights:
        return max(1, int(req.nights))
    if req.checkout:
        return store.nights_between(req.checkin, req.checkout)
    return 1


def _require_provider(capability: str):
    if not providers.for_capability(capability):
        raise HTTPException(503, {
            "error": "尚未設定住宿來源",
            "capability": capability,
            "providers": providers.status(),
            "hint": "在 .env 設定 AMADEUS_CLIENT_ID / TRAVELPAYOUTS_TOKEN，"
                    "或用 FLIGHTCLAW_STAY_PROVIDERS=demo 先看示範資料。",
        })


# ---------- config & reference ----------

@router.get("/config")
def stay_config():
    return {
        "enabled": settings.stay_enabled(),
        "adults": settings.stay_adults(),
        "rooms": settings.stay_rooms(),
        "min_band_samples": settings.stay_min_band_samples(),
        "rebook_pct": settings.stay_rebook_threshold_pct(),
        "final_call_days": settings.stay_final_call_days(),
        "daily_call_budget": settings.stay_daily_call_budget(),
        "providers": providers.status(),
        "ready": bool(providers.for_capability(providers.PROPERTY_QUOTE)),
        "actions": stay_advice.ACTION_LABELS,
        "known_attributes": sorted(scoring.KNOWN_ATTRS),
        "attribute_labels": scoring.ATTR_LABELS,
    }


@router.get("/cities")
def stay_cities(q: str = Query("", description="模糊查詢；空的話回全部")):
    rows = cities.search(q, limit=40) if q else cities.all_cities()
    return {
        "cities": [
            {**city,
             "airports": cities.airports_of(city["code"]),
             "areas": cities.areas_of(city["code"])}
            for city in rows
        ]
    }


@router.get("/areas/{city_code}")
def stay_areas(city_code: str):
    code = _resolve_city(city_code)
    return {"city_code": code, "city_name": cities.name(code),
            "areas": cities.areas_of(code)}


# ---------- search ----------

@router.post("/search")
def stay_search(req: StaySearchRequest):
    _require_provider(providers.PROPERTY_QUOTE)
    code = _resolve_city(req.city)
    try:
        overrides = {
            "budget_nightly": req.budget_nightly,
            "min_rating": req.min_rating,
            "min_stars": req.min_stars,
        }
        extra_attr_flags = (
            ("free_cancel", req.free_cancel),
            ("breakfast", req.breakfast),
            ("non_smoking", req.non_smoking),
            ("twin_beds", req.twin_beds),
            ("onsen", req.onsen),
            ("elevator_access", req.elevator_access),
            ("min_sqm", req.min_sqm),
        )
        if any(val is not None for _, val in extra_attr_flags):
            overrides["must"] = [
                attr for attr, enabled in extra_attr_flags if enabled
            ]
        return scan.search(
            code, req.checkin, _nights(req),
            adults=req.adults or settings.stay_adults(),
            area_id=req.area_id, profile_name=req.profile,
            limit=req.limit, persist=req.persist,
            overrides=overrides,
        )
    except providers.ProviderUnconfigured as exc:
        raise HTTPException(503, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/search/by-name")
def stay_search_by_name(req: StayNameSearchRequest):
    """指名搜尋。與 /search 分開的路由，因為它們回答的是不同問題。

    /search 是「這個城市這幾天，哪幾間適合我」——偏好是篩選器。
    這裡是「我說的這間，現在多少、能不能免費取消」——偏好只排序不排除。
    合成一個端點就得靠一個 optional 欄位在函式裡分岔，兩種語意共用一組參數，
    是之後有人加篩選條件時最容易改錯的地方。
    """
    # 這裡只要求「查得到一間的價格」。用名字去搜是其中一條路（scan 會在需要時
    # 自己要求 NAME_SEARCH），已經在庫裡的那間直接開房價頁就夠了。
    _require_provider(providers.PROPERTY_QUOTE)
    code = _resolve_city(req.city)
    try:
        return scan.search_by_name(
            req.query, code, req.checkin, _nights(req),
            adults=req.adults or settings.stay_adults(),
            profile_name=req.profile, limit=req.limit, persist=req.persist,
        )
    except providers.ProviderUnconfigured as exc:
        raise HTTPException(503, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


# ---------- tracks ----------

@router.get("/tracks")
def list_stay_tracks(board: Optional[str] = None, flight_id: Optional[str] = None,
                     kind: Optional[str] = None):
    rows = []
    for track in store.list_tracks(kind=kind, board=board, flight_id=flight_id):
        entry = {"track": track, "rule": store.get_rule(track["id"]),
                 "booking": store.active_booking(track["id"])}
        if track["kind"] == "property" and track.get("property_id"):
            entry["property"] = store.get_property(track["property_id"])
            entry["latest"] = store.latest_quote(track["property_id"], track["checkin"],
                                                 track["nights"], track["adults"])
            entry["advice"] = opportunities.advice_for(track)
        else:
            entry["band"] = store.latest_band(track["city_code"], track["checkin"],
                                              track["nights"], track["adults"],
                                              area_id=track["area_id"])
        rows.append(entry)
    return {"tracks": rows, "total": len(rows)}


@router.post("/tracks", status_code=201)
def create_stay_track(req: StayTrackRequest):
    code = _resolve_city(req.city)
    if req.kind == "property" and not req.property_id:
        raise HTTPException(400, "釘選追蹤需要 property_id")
    payload = store.create_track(
        kind=req.kind, city_code=code, checkin=req.checkin, checkout=req.checkout,
        adults=req.adults or settings.stay_adults(),
        rooms=req.rooms or settings.stay_rooms(),
        property_id=req.property_id, area_id=req.area_id, tier=req.tier_key,
        profile_name=req.profile, target_nightly=req.target_nightly,
        board=req.board, flight_id=req.flight_id,
    )
    return payload


@router.get("/tracks/{track_id:path}/history")
def stay_track_history(track_id: str):
    track = store.get_track(track_id)
    if not track:
        raise HTTPException(404, "找不到這個住宿追蹤")
    if track["kind"] != "property" or not track.get("property_id"):
        raise HTTPException(400, "價格帶追蹤沒有單一物件的歷史")
    latest = store.latest_quote(track["property_id"], track["checkin"],
                                track["nights"], track["adults"])
    everything = store.quote_history(track["property_id"], track["checkin"],
                                     track["nights"], track["adults"])
    comparable = store.comparable_history(track["property_id"], track["checkin"],
                                          track["nights"], track["adults"], latest)
    return {
        "track": track,
        "property": store.get_property(track["property_id"]),
        "advice": opportunities.advice_for(track),
        "history": comparable,
        # Surfaced rather than silently dropped: 「有 6 筆報價因為條件不同沒有
        # 列入比較」 is information, and hiding it looks like missing data.
        "excluded_count": len(everything) - len(comparable),
        "booking": store.active_booking(track["id"]),
    }


@router.get("/cross-match")
def stay_cross_match(
    city: str = Query(..., description="城市代碼、機場代碼或名稱"),
    checkin: str = Query(..., description="入住日期 YYYY-MM-DD"),
    nights: int = Query(1, ge=1, le=30),
    adults: Optional[int] = Query(None, ge=1, le=12),
):
    """Cross-provider same-property price comparison restricted to identical terms_hash."""
    code = _resolve_city(city)
    occ = adults or settings.stay_adults()
    return entity_match.cross_match(code, checkin, nights, occ)


@router.get("/properties/{property_id:path}/content")
def stay_property_content(property_id: str, refresh: bool = False,
                          enrich_vlm: bool = False):
    """介紹內容（照片牆／住客評語／描述／地址）— 在 app 裡看，不用跳去訂房網站.

    First hit fetches the hotel document through the current browser session
    and caches it; later hits are instant. `refresh=1` forces a re-fetch.
    Content ages well, so the cache is considered fresh for 30 days.
    """
    from datetime import datetime as _dt

    prop = store.get_property(property_id)
    if not prop:
        raise HTTPException(404, "找不到這個住宿物件")
    cached = store.get_property_content(property_id)
    if cached and not refresh:
        fresh = True
        try:
            fresh = (_dt.now() - _dt.fromisoformat(cached["fetched_at"])).days <= 30
        except (TypeError, ValueError):
            pass
        # Old parser versions mistook Booking translation placeholders for
        # guest reviews. Treat an all-rejected review cache as stale so it
        # repairs itself the next time the user opens the property.
        if cached.get("reviews_rejected") and not cached.get("reviews"):
            fresh = False
        if fresh:
            if enrich_vlm and not cached.get("vlm_interior"):
                diag = scoring.enrich_property_quality(prop, cached, use_vlm=True)
                cached = store.save_property_content(property_id, {
                    "aspect_scores": diag["aspect_scores"],
                    "red_flags": diag["red_flags"],
                    "vlm_interior": diag["vlm_interior"],
                })
            quality = scoring.enrich_property_quality(prop, cached, use_vlm=False)
            return {**cached, "cached": True, "property": prop, "quality": quality}

    provider = providers.get(prop["provider"])
    fetch = getattr(provider, "property_content", None)
    if not callable(fetch):
        if cached:
            quality = scoring.enrich_property_quality(prop, cached, use_vlm=False)
            return {**cached, "cached": True, "property": prop, "quality": quality,
                    "note": "這個來源不支援抓取介紹內容，顯示的是既有資料。"}
        raise HTTPException(400, {"error": f"來源 {prop['provider']} 不支援介紹內容"})
    content = fetch(prop["provider_id"])
    if not content or not (content.get("images") or content.get("reviews")
                           or content.get("description")):
        if cached:
            quality = scoring.enrich_property_quality(prop, cached, use_vlm=False)
            return {**cached, "cached": True, "property": prop, "quality": quality,
                    "note": "這次更新失敗，顯示的是上次抓到的內容。"}
        raise HTTPException(502, {"error": "抓不到這間的介紹內容，稍後再試一次。"})
    saved = store.save_property_content(property_id, content)
    if enrich_vlm:
        diag = scoring.enrich_property_quality(prop, saved, use_vlm=True)
        saved = store.save_property_content(property_id, {
            "aspect_scores": diag["aspect_scores"],
            "red_flags": diag["red_flags"],
            "vlm_interior": diag["vlm_interior"],
        })
    if content.get("lat") is not None and content.get("lon") is not None:
        store.update_property_coordinates(property_id, content["lat"], content["lon"])
        prop = store.get_property(property_id) or prop
    quality = scoring.enrich_property_quality(prop, saved, use_vlm=False)
    return {**saved, "cached": False, "property": prop, "quality": quality}


@router.get("/tracks/{track_id:path}/alerts")
def get_stay_alerts(track_id: str):
    if not store.get_track(track_id):
        raise HTTPException(404, "找不到這個住宿追蹤")
    return store.get_rule(track_id)


@router.put("/tracks/{track_id:path}/alerts")
def set_stay_alerts(track_id: str, req: StayAlertRuleRequest):
    if not store.get_track(track_id):
        raise HTTPException(404, "找不到這個住宿追蹤")
    return store.set_rule(track_id, **req.model_dump(exclude_none=True))


@router.post("/tracks/{track_id:path}/booking", status_code=201)
def record_stay_booking(track_id: str, req: StayBookingRequest):
    track = store.get_track(track_id)
    if not track:
        raise HTTPException(404, "找不到這個住宿追蹤")
    latest = None
    if track.get("property_id"):
        latest = store.latest_quote(track["property_id"], track["checkin"],
                                    track["nights"], track["adults"])
    payload = store.record_booking(
        track_id,
        booked_price=req.booked_price,
        currency=req.currency or (latest or {}).get("currency") or settings.currency(),
        free_cancel_until=req.free_cancel_until or (latest or {}).get("free_cancel_until"),
        property_id=req.property_id or track.get("property_id"),
        room_type=req.room_type or (latest or {}).get("room_type"),
        # Inherited from the quote when not stated, because these three decide
        # whether a future price is even comparable — an unknown here silences
        # the rebook path entirely, which is worse than an inherited guess
        # from the very listing the user booked from.
        tax_included=req.tax_included if req.tax_included is not None
        else (latest or {}).get("tax_included"),
        breakfast=req.breakfast if req.breakfast is not None
        else (latest or {}).get("breakfast"),
        confirmation_ref=req.confirmation_ref,
        platform=req.platform,
    )
    return {"booking": payload, "advice": opportunities.advice_for(track)}


@router.delete("/tracks/{track_id:path}/booking")
def cancel_stay_booking(track_id: str):
    if not store.cancel_booking(track_id):
        raise HTTPException(404, "這個追蹤沒有進行中的訂房紀錄")
    return {"ok": True}


@router.delete("/tracks/{track_id:path}")
def delete_stay_track(track_id: str):
    if not store.delete_track(track_id):
        raise HTTPException(404, "找不到這個住宿追蹤")
    return {"ok": True}


# ---------- bands (calendar cost mode) ----------

@router.get("/bands")
def stay_bands(cities_csv: str = Query("", alias="cities"),
               adults: Optional[int] = None,
               nights: Optional[int] = None):
    """Every stored band for these cities, for the calendar's 總成本 mode.

    One request for the whole view rather than one per cell: the calendar draws
    31 cells and the tracked list hundreds of rows, and the cost toggle has to
    repaint all four views at once or they contradict each other.
    """
    try:
        from .database import StayQuote, get_session
    except ImportError:
        from database import StayQuote, get_session

    codes = [c for c in (_safe_city(x) for x in cities_csv.split(",") if x.strip()) if c]
    if not codes:
        return {"bands": [], "cities": []}
    adults = adults or settings.stay_adults()
    with get_session() as session:
        query = (session.query(StayQuote)
                 .filter(StayQuote.city_code.in_(codes),
                         StayQuote.adults == adults,
                         StayQuote.area_id.is_(None)))
        if nights:
            query = query.filter(StayQuote.nights == nights)
        rows = query.order_by(StayQuote.fetched_at.desc()).all()
    seen: dict[tuple, dict] = {}
    for row in rows:
        key = (row.city_code, row.checkin, row.nights)
        if key not in seen:
            seen[key] = store.serialize_band(row)
    return {"bands": list(seen.values()), "cities": codes, "adults": adults}


def _safe_city(raw: str) -> str | None:
    matches = cities.resolve(raw.strip())
    return matches[0] if matches else None


@router.post("/bands/fill", status_code=202)
def fill_stay_bands(req: StayFillRequest):
    """Queue band lookups for the combos currently on screen.

    Goes through the shared scan_jobs worker so it inherits duplicate
    protection and cancellation, and so a fill running while the nightly scan
    is running does not double the request rate against the same source.
    """
    try:
        from . import jobs
    except ImportError:
        import jobs
    _require_provider(providers.CITY_BAND)
    cells = scan.cells_from_specs(req.cells)
    if not cells:
        raise HTTPException(400, "沒有可查詢的城市／日期組合")
    dropped = max(0, len(cells) - scan.MAX_FILL_CELLS)
    job, created = jobs.enqueue("refresh_stays",
                                {"cells": [
                                    {"city": c.city_code, "checkin": c.checkin,
                                     "nights": c.nights, "adults": c.adults}
                                    for c in cells[:scan.MAX_FILL_CELLS]]})
    return {"job": job, "created": created,
            "queued": min(len(cells), scan.MAX_FILL_CELLS),
            # Never a silent truncation: the UI says so out loud.
            "dropped": dropped, "cap": scan.MAX_FILL_CELLS}


# ---------- profiles ----------

@router.get("/profiles")
def list_stay_profiles():
    return {
        "profiles": store.list_profiles(),
        # Which must/nice/avoid keys this install can actually check. The
        # editor greys out the rest instead of offering conditions that would
        # silently pass — a filter that cannot be enforced is worse than one
        # that is not offered.
        "known_attributes": sorted(scoring.KNOWN_ATTRS),
        "attribute_labels": scoring.ATTR_LABELS,
    }


@router.put("/profiles/{name}")
def save_stay_profile(name: str, req: StayProfileRequest):
    return store.save_profile(name, req.spec, req.is_default)


@router.delete("/profiles/{name}")
def delete_stay_profile(name: str):
    if not store.delete_profile(name):
        raise HTTPException(400, "預設偏好不能刪除")
    return {"ok": True}


# ---------- opportunities & scheduling ----------

@router.get("/today")
def stay_today(limit: int = 20):
    return opportunities.cards(limit=limit)


@router.get("/plan")
def stay_plan():
    """What tonight's run would do — and what the budget would leave out.

    Exposed because a budgeted scan that quietly does less is the failure mode
    this design most wants to avoid: fewer prices on screen looks exactly like
    a broken source.
    """
    planned = scan.plan()
    return {
        "budget": planned["budget"],
        "due_total": planned["due_total"],
        "queue": [{"cell": c.label(), "kind": c.kind, "checkin": c.checkin,
                   "booked": c.booked, "source": c.source} for c in planned["queue"]],
        "skipped_for_budget": [c.label() for c in planned["skipped_for_budget"]],
        "not_due": planned["not_due"][:40],
    }


@router.post("/scan", status_code=202)
def queue_stay_scan(budget: Optional[int] = None):
    """Queue tonight's stay refresh through the shared scan_jobs worker.

    Returns the *running* job when one already exists rather than starting a
    second — the same duplicate protection the flight refresh has, and for the
    same reason: a second scan doubles requests against the source that rate
    limits hardest.
    """
    try:
        from . import jobs
    except ImportError:
        import jobs
    _require_provider(providers.CITY_BAND)
    job, created = jobs.enqueue("refresh_stays", {"budget": budget})
    return {"job": job, "created": created}
