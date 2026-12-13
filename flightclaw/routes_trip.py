"""HTTP surface for 旅程：總成本、訂票前檢查、我的旅程、氣候、當地活動、訊號。

Same call as routes_plan: a router, not more lines in api.py.

這些端點覆蓋的是「決定之後」的那一半 —— 從按下訂票前的最後一次檢查，到出發前
一晚的行前清單。它們共用一個假設：**使用者已經知道要去哪，現在需要的是別出錯**。
"""

from __future__ import annotations

import base64
from typing import Any, Optional

from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel

try:
    from . import (
        cities, climate, costs, events, flight_status, guardian, intake, preflight,
        pricebook, settings, signals, trip_bookings, trip_calendar, trip_cost,
        trip_expenses, trip_retro, trip_share, trips, usage,
    )
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import cities
    import climate
    import costs
    import events
    import flight_status
    import guardian
    import intake
    import preflight
    import pricebook
    import settings
    import signals
    import trip_bookings
    import trip_calendar
    import trip_cost
    import trip_expenses
    import trip_retro
    import trip_share
    import trips
    import usage

router = APIRouter(tags=["trip"])


# ---------- 整趟成本 ----------

@router.get("/api/trip-cost")
def trip_cost_estimate(
    destination: str,
    depart: str,
    return_date: Optional[str] = None,
    origin: Optional[str] = None,
    adults: int = 2,
    rooms: int = 1,
    style: str = "standard",
    flight_twd: Optional[float] = None,
    airline: Optional[str] = None,
    stay_track_id: Optional[str] = None,
):
    return trip_cost.estimate(
        origin or settings.home_origin(), destination, depart, return_date,
        adults=adults, rooms=rooms, style=style, flight_twd=flight_twd,
        airline=airline, stay_track_id=stay_track_id,
    )


# ---------- 訂票前檢查 ----------

class PreflightRequest(BaseModel):
    origin: Optional[str] = None
    destination: str
    depart: str
    return_date: Optional[str] = None
    legs: Optional[list[dict]] = None
    return_legs: Optional[list[dict]] = None
    airline: Optional[str] = None
    price_twd: Optional[float] = None
    price_basis: Optional[str] = None
    adults: int = 1
    booking_url: Optional[str] = None


@router.post("/api/preflight")
def preflight_check(req: PreflightRequest):
    origin = req.origin or settings.home_origin()
    basis = req.price_basis
    price = req.price_twd
    # 沒帶價格來源就自己查一次：使用者最需要知道「這是不是來回總價」的時候，
    # 正是他從一個只顯示一個數字的地方點進來的時候。
    if basis is None:
        quote = pricebook.RoutePrices(
            origin, req.destination,
            [d for d in (req.depart, req.return_date) if d],
        ).quote(req.depart, req.return_date)
        if quote:
            basis = quote.get("basis")
            price = price or quote.get("twd")
    return preflight.check(
        origin, req.destination, req.depart, req.return_date,
        legs=req.legs, return_legs=req.return_legs, airline=req.airline,
        price_basis=basis, price_twd=price, adults=req.adults,
        booking_url=req.booking_url,
    )


# ---------- 氣候與活動 ----------

@router.get("/api/climate")
def climate_outlook(city: str, start: str, end: str, fetch: bool = False):
    """`fetch=false` 不碰網路 —— 畫面渲染永遠不該卡在外部服務上。"""
    return climate.outlook(city.upper(), start, end, fetch=fetch)


@router.post("/api/climate/{city_code}/fetch")
def climate_fetch(city_code: str, force: bool = False):
    result = climate.ensure(city_code.upper(), force=force)
    if not result.get("ok"):
        raise HTTPException(503, result.get("error") or "抓不到氣候資料")
    return result


@router.get("/api/events")
def local_events(city: str, start: str, end: str):
    code = city.upper()
    return {
        "city_code": code,
        "city_name": cities.name(code),
        "events": events.during(code, start, end),
        "pressure": events.pressure(code, start, end),
    }


@router.get("/api/events/upcoming")
def upcoming_events(city: str, days: int = 365):
    code = city.upper()
    return {"city_code": code, "city_name": cities.name(code),
            "events": events.upcoming(code, days)}


@router.get("/api/city-costs/{city_code}")
def city_costs(city_code: str, style: str = "standard"):
    code = city_code.upper()
    profile = costs.city_profile(code)
    if not profile:
        raise HTTPException(404, "這個城市還沒有當地花費資料")
    low, high = costs.daily_band(profile, style)
    return {**profile, "daily_low": low, "daily_high": high,
            "stay_estimate": costs.stay_estimate(code),
            "confidence_label": costs.CONFIDENCE_LABEL.get(profile["confidence"])}


# ---------- 我的旅程 ----------

class TripRequest(BaseModel):
    origin: Optional[str] = None
    destination: str
    depart_date: str
    return_date: Optional[str] = None
    name: Optional[str] = None
    adults: int = 2
    rooms: int = 1
    flight_id: Optional[str] = None
    stay_track_id: Optional[str] = None
    status: str = "planning"
    trip_type: Optional[str] = None
    open_jaw_return_origin: Optional[str] = None
    multi_city: Optional[list[dict[str, Any]]] = None


class TripPatch(BaseModel):
    """全部欄位可選 —— PATCH 語義。空值代表「不要動」，不是「清空」。"""

    name: Optional[str] = None
    depart_date: Optional[str] = None
    return_date: Optional[str] = None
    adults: Optional[int] = None
    rooms: Optional[int] = None
    status: Optional[str] = None
    pnr: Optional[str] = None
    airline: Optional[str] = None
    platform: Optional[str] = None
    outbound_dep: Optional[str] = None
    outbound_arr: Optional[str] = None
    inbound_dep: Optional[str] = None
    inbound_arr: Optional[str] = None
    outbound_terminal: Optional[str] = None
    stay_name: Optional[str] = None
    stay_free_cancel_until: Optional[str] = None
    booked_flight_twd: Optional[float] = None
    booked_stay_twd: Optional[float] = None
    flight_id: Optional[str] = None
    stay_track_id: Optional[str] = None
    notes: Optional[str] = None
    cost_overrides: Optional[dict] = None
    trip_type: Optional[str] = None
    open_jaw_return_origin: Optional[str] = None
    multi_city: Optional[list[dict[str, Any]]] = None


@router.get("/api/trips")
def list_trips(status: Optional[str] = None, include_past: bool = False):
    return {"trips": trips.listing(status=status, include_past=include_past)}


@router.post("/api/trips", status_code=201)
def create_trip(req: TripRequest):
    return trips.create(
        req.origin or settings.home_origin(), req.destination,
        req.depart_date, req.return_date, name=req.name,
        adults=req.adults, rooms=req.rooms,
        flight_id=req.flight_id, stay_track_id=req.stay_track_id,
        status=req.status,
        trip_type=req.trip_type or "roundtrip",
        open_jaw_return_origin=req.open_jaw_return_origin,
        multi_city=req.multi_city,
    )


@router.post("/api/trips/from-tracked/{flight_id:path}", status_code=201)
def trip_from_tracked(flight_id: str, adults: int = 2, rooms: int = 1):
    """把一條追蹤變成一趟旅程。已經有了就回傳既有的那一趟，不重複建立。"""
    try:
        return trips.from_tracked(flight_id, adults=adults, rooms=rooms)
    except ValueError as exc:
        raise HTTPException(404, str(exc))


@router.get("/api/trips/{trip_id}")
def read_trip(trip_id: str, style: str = "standard"):
    data = trips.dashboard(trip_id, style=style)
    if data is None:
        raise HTTPException(404, "找不到這趟旅程")
    return data


@router.patch("/api/trips/{trip_id}")
def patch_trip(trip_id: str, req: TripPatch):
    fields = {k: v for k, v in req.model_dump().items() if v is not None}
    updated = trips.update(trip_id, **fields)
    if updated is None:
        raise HTTPException(404, "找不到這趟旅程")
    return updated


@router.delete("/api/trips/{trip_id}")
def remove_trip(trip_id: str):
    if not trips.delete(trip_id):
        raise HTTPException(404, "找不到這趟旅程")
    return {"deleted": trip_id}


@router.post("/api/trips/{trip_id}/snapshot", status_code=201)
def snapshot(trip_id: str):
    result = trips.snapshot_cost(trip_id)
    if result is None:
        raise HTTPException(404, "找不到這趟旅程")
    return result


@router.get("/api/trips/{trip_id}/cost-history")
def cost_history(trip_id: str):
    return {"history": trips.cost_history(trip_id),
            "movement": trips.cost_movement(trip_id)}


@router.post("/api/trips/{trip_id}/checklist/regenerate")
def regenerate(trip_id: str):
    return {"checklist": trips.regenerate_checklist(trip_id)}


class ChecklistItemRequest(BaseModel):
    label: str
    due_date: Optional[str] = None
    detail: Optional[str] = None


@router.post("/api/trips/{trip_id}/checklist", status_code=201)
def add_checklist(trip_id: str, req: ChecklistItemRequest):
    return trips.add_checklist_item(trip_id, req.label, req.due_date, req.detail)


class ChecklistDoneRequest(BaseModel):
    done: bool = True


@router.put("/api/trips/checklist/{item_id}")
def set_done(item_id: int, req: ChecklistDoneRequest):
    if not trips.set_checklist_done(item_id, req.done):
        raise HTTPException(404, "找不到這個項目")
    return {"id": item_id, "done": req.done}


@router.delete("/api/trips/checklist/{item_id}")
def remove_checklist(item_id: int):
    if not trips.delete_checklist_item(item_id):
        raise HTTPException(404, "找不到這個項目")
    return {"deleted": item_id}


# ---------- 住宿與訂位 ----------
#
# PATCH 用 `exclude_unset`，不是 TripPatch 那種「空值＝不要動」：住宿的免費取消
# 期限、訂位的確認碼都是使用者會想**清掉**的欄位，送 null 就是清掉。

def _booking_result(result: dict) -> dict:
    if result.get("error"):
        raise HTTPException(result.get("status", 400), result["error"])
    return result


class StayRequest(BaseModel):
    name: str
    checkin_date: str
    checkout_date: str
    checkin_time: Optional[str] = None
    checkout_time: Optional[str] = None
    address: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    place_id: Optional[str] = None
    confirmation: Optional[str] = None
    platform: Optional[str] = None
    price_twd: Optional[float] = None
    free_cancel_until: Optional[str] = None
    notes: Optional[str] = None


class StayPatch(BaseModel):
    name: Optional[str] = None
    checkin_date: Optional[str] = None
    checkout_date: Optional[str] = None
    checkin_time: Optional[str] = None
    checkout_time: Optional[str] = None
    address: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    place_id: Optional[str] = None
    confirmation: Optional[str] = None
    platform: Optional[str] = None
    price_twd: Optional[float] = None
    free_cancel_until: Optional[str] = None
    notes: Optional[str] = None


@router.get("/api/trips/{trip_id}/stays")
def list_stays(trip_id: str):
    return {"stays": trip_bookings.stays(trip_id),
            "coverage": trip_bookings.coverage(trip_id)}


@router.post("/api/trips/{trip_id}/stays", status_code=201)
def add_stay(trip_id: str, req: StayRequest):
    """加一段住宿。回傳 `anchors_changed`：哪幾天的起點因此換了，要重排才會更新路線。"""
    return _booking_result(trip_bookings.add_stay(trip_id, **req.model_dump()))


@router.patch("/api/trips/stays/{stay_id}")
def patch_stay(stay_id: int, req: StayPatch):
    return _booking_result(
        trip_bookings.update_stay(stay_id, **req.model_dump(exclude_unset=True)))


@router.delete("/api/trips/stays/{stay_id}")
def remove_stay(stay_id: int):
    return _booking_result(trip_bookings.delete_stay(stay_id))


class ReservationRequest(BaseModel):
    title: str
    kind: str = "other"
    start_at: Optional[str] = None
    end_at: Optional[str] = None
    from_name: Optional[str] = None
    to_name: Optional[str] = None
    location: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    confirmation: Optional[str] = None
    provider: Optional[str] = None
    price_twd: Optional[float] = None
    status: str = "confirmed"
    notes: Optional[str] = None


class ReservationPatch(BaseModel):
    title: Optional[str] = None
    kind: Optional[str] = None
    start_at: Optional[str] = None
    end_at: Optional[str] = None
    from_name: Optional[str] = None
    to_name: Optional[str] = None
    location: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    confirmation: Optional[str] = None
    provider: Optional[str] = None
    price_twd: Optional[float] = None
    status: Optional[str] = None
    notes: Optional[str] = None


@router.get("/api/trips/{trip_id}/reservations")
def list_reservations(trip_id: str):
    return {"reservations": trip_bookings.reservations(trip_id),
            "kinds": trip_bookings.RESERVATION_KINDS}


@router.post("/api/trips/{trip_id}/reservations", status_code=201)
def add_reservation(trip_id: str, req: ReservationRequest):
    return _booking_result(trip_bookings.add_reservation(trip_id, **req.model_dump()))


@router.patch("/api/trips/reservations/{reservation_id}")
def patch_reservation(reservation_id: int, req: ReservationPatch):
    return _booking_result(trip_bookings.update_reservation(
        reservation_id, **req.model_dump(exclude_unset=True)))


@router.delete("/api/trips/reservations/{reservation_id}")
def remove_reservation(reservation_id: int):
    return _booking_result(trip_bookings.delete_reservation(reservation_id))


# ---------- 花費帳本 ----------

class ExpenseRequest(BaseModel):
    title: str
    amount: float
    currency: str = "TWD"
    category: str = "other"
    spent_on: Optional[str] = None
    paid_by: Optional[str] = None
    split: Optional[list[str]] = None
    note: Optional[str] = None
    # 刷卡帳單上的台幣實際數字。給了就不用匯率換算。
    amount_twd: Optional[float] = None
    client_ref: Optional[str] = None


class ExpensePatch(BaseModel):
    title: Optional[str] = None
    amount: Optional[float] = None
    currency: Optional[str] = None
    category: Optional[str] = None
    spent_on: Optional[str] = None
    paid_by: Optional[str] = None
    split: Optional[list[str]] = None
    note: Optional[str] = None
    amount_twd: Optional[float] = None


class TravelersRequest(BaseModel):
    names: list[str]


@router.get("/api/trips/{trip_id}/expenses")
def ledger(trip_id: str, style: str = "standard"):
    if trips.get(trip_id) is None:
        raise HTTPException(404, "找不到這趟旅程")
    return trip_expenses.summary(trip_id, cost=trips.cost_now(trip_id, style))


@router.post("/api/trips/{trip_id}/expenses", status_code=201)
def add_expense(trip_id: str, req: ExpenseRequest):
    return _booking_result(trip_expenses.add(trip_id, **req.model_dump()))


@router.patch("/api/trips/expenses/{expense_id}")
def patch_expense(expense_id: int, req: ExpensePatch):
    return _booking_result(trip_expenses.update(expense_id, **req.model_dump(exclude_unset=True)))


@router.delete("/api/trips/expenses/{expense_id}")
def remove_expense(expense_id: int):
    return _booking_result(trip_expenses.delete(expense_id))


@router.put("/api/trips/{trip_id}/travelers")
def put_travelers(trip_id: str, req: TravelersRequest):
    return _booking_result(trip_expenses.set_travelers(trip_id, req.names))


# ---------- 行事曆 ----------
#
# 兩個端點都是 GET、不帶 body，訂閱（webcal://）的行事曆 App 才抓得到。
# `items` / `todos` 讓不想看到每個景點、或不想看到待辦的人關掉。

def _ics_response(body: str, filename: str) -> Response:
    return Response(
        content=body, media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f"inline; filename*=UTF-8''{quote(filename)}",
                 # 訂閱的行事曆會定期重抓；不要被中間的快取擋成舊版本。
                 "Cache-Control": "no-cache"})


@router.get("/api/trips/{trip_id}/calendar.ics")
def trip_calendar_feed(trip_id: str, items: bool = True, todos: bool = True):
    body = trip_calendar.trip_ics(trip_id, items=items, todos=todos)
    if body is None:
        raise HTTPException(404, "找不到這趟旅程")
    return _ics_response(body, f"{trip_id}.ics")


@router.get("/api/calendar.ics")
def all_trips_calendar_feed(items: bool = True, todos: bool = True):
    return _ics_response(trip_calendar.all_trips_ics(items=items, todos=todos),
                         "flightclaw-trips.ics")


# ---------- 訊號 ----------

@router.get("/api/signals")
def list_signals(all: bool = Query(False, description="true 時不套每類上限")):
    items = signals.collect_all() if all else signals.collect()
    return {"count": len(items), "signals": items}


@router.get("/api/signals/digest")
def signal_digest(limit: int = 8):
    return signals.digest(limit=limit)


# ---------- 憑證解析與社群匯入 (P0-9 / P1-5) ----------

class IntakeCommitRequest(BaseModel):
    kind: str
    fields: dict


class ExtractPlacesRequest(BaseModel):
    url_or_text: str = ""
    images_b64: Optional[list[dict]] = None
    import_to_candidates: bool = True


@router.post("/api/trips/{trip_id}/intake/parse")
async def parse_trip_intake(trip_id: str, request: Request):
    if trips.get(trip_id) is None:
        raise HTTPException(404, "找不到這趟旅程")
    ctype = (request.headers.get("content-type") or "").lower()
    raw_limit = intake.MAX_INTAKE_BYTES + 256 * 1024
    b64_limit = int(intake.MAX_INTAKE_BYTES * 4 / 3) + 512 * 1024
    header_limit = raw_limit if "multipart/form-data" in ctype else b64_limit

    content_length = request.headers.get("content-length")
    if content_length:
        try:
            # Allow modest multipart wrapper overhead, or base64 JSON wrapper (~14 MB), then check exact decoded payload below
            if int(content_length) > header_limit:
                raise HTTPException(413, "上傳檔案超過 10 MB 上限")
        except ValueError:
            pass

    raw_text: Optional[str] = None
    raw_bytes: Optional[bytes] = None
    filename: Optional[str] = None
    file_ctype: Optional[str] = None
    images_b64: Optional[list[dict]] = None
    use_llm = True

    if "multipart/form-data" in ctype:
        form = await request.form()
        raw_text_val = form.get("raw_text")
        if isinstance(raw_text_val, str):
            raw_text = raw_text_val
        use_llm_val = form.get("use_llm")
        if isinstance(use_llm_val, str) and use_llm_val.lower() in ("0", "false", "no"):
            use_llm = False
        up = form.get("file")
        if up is not None and hasattr(up, "read"):
            raw_bytes = await up.read()
            filename = getattr(up, "filename", None)
            file_ctype = getattr(up, "content_type", None)
    else:
        body_bytes = await request.body()
        if len(body_bytes) > b64_limit:
            raise HTTPException(413, "上傳內容超過 10 MB 上限")
        try:
            payload = await request.json() if body_bytes else {}
        except ValueError as exc:
            raise HTTPException(400, f"JSON 格式錯誤：{exc}")
        if not isinstance(payload, dict):
            raise HTTPException(400, "請求格式必須是 JSON 物件")
        if not payload.get("content_base64") and not payload.get("images_b64") and len(body_bytes) > raw_limit:
            raise HTTPException(413, "上傳內容超過 10 MB 上限")
        raw_text = payload.get("raw_text")
        filename = payload.get("filename")
        file_ctype = payload.get("content_type")
        images_b64 = payload.get("images_b64")
        if "use_llm" in payload:
            use_llm = bool(payload.get("use_llm"))
        if payload.get("content_base64"):
            try:
                b64_str = str(payload["content_base64"])
                if b64_str.startswith("data:") and "," in b64_str:
                    b64_str = b64_str.split(",", 1)[1]
                raw_bytes = base64.b64decode(b64_str, validate=False)
            except Exception as exc:
                raise HTTPException(400, f"Base64 解析失敗：{exc}")

    try:
        with usage.attribute("trip", trip_id):
            return intake.parse_intake(
                trip_id,
                raw_text=raw_text,
                raw_bytes=raw_bytes,
                filename=filename,
                content_type=file_ctype,
                images_b64=images_b64,
                use_llm=use_llm,
            )
    except intake.IntakeTooLargeError as exc:
        raise HTTPException(413, str(exc))


@router.post("/api/trips/{trip_id}/intake/commit", status_code=201)
def commit_trip_intake(trip_id: str, req: IntakeCommitRequest):
    return _booking_result(intake.commit_intake(trip_id, req.kind, req.fields))


@router.post("/api/trips/{trip_id}/extract-places")
def extract_trip_places(trip_id: str, req: ExtractPlacesRequest):
    try:
        with usage.attribute("trip", trip_id):
            res = intake.extract_places_from_source(
                trip_id,
                req.url_or_text,
                images_b64=req.images_b64,
                import_to_candidates=req.import_to_candidates,
            )
    except intake.IntakeTooLargeError as exc:
        raise HTTPException(413, str(exc))
    return _booking_result(res)


# ---------- 出遊護航 Agent (P1-7) ----------

@router.get("/api/trips/{trip_id}/guardian")
def get_trip_guardian(trip_id: str, refresh: bool = True):
    if trips.get(trip_id) is None:
        raise HTTPException(404, "找不到這趟旅程")
    if refresh:
        return guardian.check_trip(trip_id, notify_user=False)
    return {"trip_id": trip_id, "suggestions": guardian.list_suggestions(trip_id)}


@router.post("/api/trips/{trip_id}/guardian/{suggestion_id}/apply")
def apply_trip_guardian(trip_id: str, suggestion_id: int):
    return _booking_result(guardian.apply_suggestion(trip_id, suggestion_id))


@router.post("/api/trips/{trip_id}/guardian/{suggestion_id}/dismiss")
def dismiss_trip_guardian(trip_id: str, suggestion_id: int):
    return _booking_result(guardian.dismiss_suggestion(trip_id, suggestion_id))


# ---------- 即時航班動態 (P1-10) ----------

@router.get("/api/trips/{trip_id}/flight-status")
def trip_flight_status(
    trip_id: str,
    flight_number: Optional[str] = None,
    flight_date: Optional[str] = None,
    force: bool = False,
):
    with usage.attribute("trip", trip_id):
        return _booking_result(
            flight_status.check_trip(
                trip_id,
                flight_number=flight_number,
                flight_date=flight_date,
                force=force,
                notify_user=True,
            )
        )


# ---------- 旅伴共編分享與投票 (P2-2) ----------

class ShareCreateRequest(BaseModel):
    title: Optional[str] = None
    ttl_days: int = 14


class ShareVoteRequest(BaseModel):
    item_key: str
    voter_name: str
    vote: int = 1
    comment: Optional[str] = None


@router.post("/api/trips/{trip_id}/share", status_code=201)
def create_trip_share_link(trip_id: str, req: ShareCreateRequest | None = None):
    body = req or ShareCreateRequest()
    return _booking_result(
        trip_share.create_share(trip_id, title=body.title, ttl_days=body.ttl_days)
    )


@router.get("/share/{token}")
def view_shared_trip(token: str, download: bool = False):
    html_doc, status, err = trip_share.render_share_html(token, downloadable=download)
    if err or html_doc is None:
        raise HTTPException(status, err or "無法載入分享頁")
    headers = {}
    if download:
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(f'trip-share-{token[:8]}.html')}"
    return HTMLResponse(content=html_doc, status_code=200, headers=headers)


@router.post("/api/share/{token}/vote", status_code=201)
def vote_shared_trip(token: str, req: ShareVoteRequest):
    return _booking_result(
        trip_share.cast_vote(
            token,
            req.item_key,
            req.voter_name,
            vote=req.vote,
            comment=req.comment,
        )
    )


# ---------- 回憶日誌與花費覆盤 (P2-3) ----------

class RetrospectiveRequest(BaseModel):
    rating: Optional[int] = None
    pace_feedback: Optional[str] = None
    notes: Optional[str] = None
    use_llm: bool = False


@router.post("/api/trips/{trip_id}/retrospective")
def generate_trip_retro(trip_id: str, req: RetrospectiveRequest | None = None):
    body = req or RetrospectiveRequest()
    with usage.attribute("trip", trip_id):
        return _booking_result(
            trip_retro.generate(
                trip_id,
                rating=body.rating,
                pace_feedback=body.pace_feedback,
                notes=body.notes,
                use_llm=body.use_llm,
            )
        )


@router.get("/api/trips/{trip_id}/retrospective/export")
def export_trip_retro(trip_id: str, format: str = "html", download: bool = False):
    exp = trip_retro.export_retrospective(trip_id, fmt=format)
    if exp is None:
        raise HTTPException(404, "找不到這趟旅程")
    headers = {}
    if download:
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(exp['filename'])}"
    if exp["format"] == "html":
        return HTMLResponse(content=exp["content"], status_code=200, headers=headers)
    return Response(content=exp["content"], media_type=exp["media_type"], headers=headers)
