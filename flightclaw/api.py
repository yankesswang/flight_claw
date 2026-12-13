#!/usr/bin/env python3
"""FlightClaw REST API - run with: python3 api.py"""

import asyncio
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
import json as _json
from datetime import datetime, timezone
from typing import Any, Optional

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import func, or_
from sqlalchemy.orm import selectinload

# Add scripts dir to path (same pattern as server.py)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts"))

try:
    from . import airports, settings
    from . import alerts, backup, fx, jobs, scan_ops, source_health, status as system_status, today as today_mod
    from .database import (
        ChatMessage, FlightOfferSnapshot, PriceHistory, ScanWindow, TrackedFlight,
        get_session, get_setting, init_db, set_setting,
    )
    from .advice import build_price_advice
    from .helpers import build_filters
    from .flight_links import search_results_url as build_google_flights_url
    from .scripts.search_utils import cheapest_offer, offer_total, search_with_currency
    from . import stay_api
    from . import routes_fx, routes_itinerary, routes_plan, routes_shopping, routes_trip, routes_usage, routes_watches
    from . import usage  # noqa: F401 — 讓 create_all 看得到 api_usage
    from .maps import models as maps_models  # noqa: F401 — 讓 create_all 看得到這三張表
except ImportError:
    import airports
    import settings
    import alerts
    import backup
    import fx
    import jobs
    import scan_ops
    import source_health
    import status as system_status
    import today as today_mod
    from database import (
        ChatMessage, FlightOfferSnapshot, PriceHistory, ScanWindow, TrackedFlight,
        get_session, get_setting, init_db, set_setting,
    )
    from advice import build_price_advice
    from helpers import build_filters
    from flight_links import search_results_url as build_google_flights_url
    from search_utils import cheapest_offer, offer_total, search_with_currency
    import stay_api
    import routes_fx
    import routes_itinerary
    import routes_usage
    import usage  # noqa: F401
    from maps import models as maps_models  # noqa: F401
    import routes_plan
    import routes_shopping
    import routes_trip
    import routes_watches

# ---------- Exchange rate ----------
#
# Rates and their provenance live in fx.py. This used to be a module-level dict
# that fell back to hardcoded constants on any network error and then cached
# that guess for an hour without telling anyone — see fx.py for why that
# mattered enough to move.

def get_twd_rates() -> dict:
    """Rates where 1 foreign currency = X TWD. Kept for existing callers."""
    return fx.rates()


def to_twd(price: float | None, currency: str) -> int | None:
    return fx.to_twd(price, currency)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    fx.refresh()  # warm the rate cache so the first conversion isn't a fallback
    # A process killed mid-scan leaves a `running` row that would otherwise
    # block every future refresh as a duplicate forever.
    jobs.reconcile_stale_jobs()
    jobs.ensure_worker()
    try:
        yield
    finally:
        jobs.stop_worker()


app = FastAPI(title="FlightClaw API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

BOOKING_BASE_URL = "https://www.google.com/travel/flights/booking?tfs="
UI_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")


# ---------- Pydantic request models ----------

class SearchRequest(BaseModel):
    origin: str
    destination: str
    date: str
    return_date: Optional[str] = None
    cabin: str = "ECONOMY"
    stops: str = "ANY"
    results: int = 5


class TrackRequest(BaseModel):
    origin: str
    destination: str
    date: str
    return_date: Optional[str] = None
    cabin: str = "ECONOMY"
    stops: str = "ANY"
    target_price: Optional[float] = None
    board: str = "全年"


class RenameBoardRequest(BaseModel):
    new_name: str


class JobRequest(BaseModel):
    """Queue a background scan. `kind` is one of jobs._flight_ids_for's cases."""

    kind: str = "refresh_all"
    params: Optional[dict] = None


class AlertRuleRequest(BaseModel):
    """Per-route notification conditions. Every field optional — PATCH semantics.

    `on_drop_pct=0` is how the UI turns the percentage-drop condition off; a
    null would be indistinguishable from "leave it alone".
    """

    on_target: Optional[bool] = None
    on_drop_pct: Optional[float] = None
    on_new_low: Optional[bool] = None
    on_buy_now: Optional[bool] = None
    max_per_day: Optional[int] = None
    paused: Optional[bool] = None
    auto_archive: Optional[bool] = None


class ScanWindowRequest(BaseModel):
    """新增／編輯掃描窗口。PATCH 時每個欄位都可省略，只送要改的。

    說明文字的欄位叫 blurb 而不是 copy：pydantic 的 BaseModel 本身有 .copy()，
    同名欄位會蓋掉它並在 import 時噴 UserWarning。DB 欄位與回傳 JSON 仍是 copy。
    """

    name: Optional[str] = None
    start: Optional[str] = None
    end: Optional[str] = None
    blurb: Optional[str] = None


# ---------- Search ----------

@app.post("/api/search")
def search_flights(req: SearchRequest):
    origin = req.origin.upper().strip()
    destination = req.destination.upper().strip()

    def _search_oneway(orig, dest, date):
        try:
            filters = build_filters(orig, dest, date, None, req.cabin, req.stops)
        except KeyError as e:
            raise HTTPException(400, f"Unknown airport code: {e}")
        results, currency = search_with_currency(filters, top_n=req.results, interactive=True)
        flights = []
        snapshots = []
        for result, token in (results or [])[: req.results]:
            flight = result[0] if isinstance(result, tuple) else result
            booking_url = _flight_link(orig, dest, date, None, currency, token)
            flights.append(
                {
                    "currency": currency,
                    "booking_url": booking_url,
                    **_serialize_flight(flight),
                }
            )
            snapshots.append((orig, dest, date, flight, currency, booking_url))
        _store_exact_offer_snapshots(snapshots)
        return flights, currency

    if req.return_date:
        try:
            rt_filters = build_filters(origin, destination, req.date, req.return_date, req.cabin, req.stops)
        except KeyError as e:
            raise HTTPException(400, f"Unknown airport code: {e}")

        rt_results, currency = search_with_currency(rt_filters, top_n=req.results, interactive=True)
        outbound = []
        returns = []

        for result, token in (rt_results or [])[: req.results]:
            if isinstance(result, tuple):
                out_flight, ret_flight = result
                # Google prices a round trip as a whole, so both legs carry the
                # same itinerary total rather than their own fare. price_is_total
                # tells the UI to label it as a round-trip price instead of
                # letting the two cards read as two fares to be added up.
                link = _flight_link(origin, destination, req.date, req.return_date, currency, token)
                total = offer_total(result)
                outbound.append(
                    {
                        "currency": currency,
                        "booking_url": link,
                        **_serialize_flight(out_flight),
                        "price": total,
                        "price_is_total": True,
                    }
                )
                returns.append(
                    {
                        "currency": currency,
                        "booking_url": link,
                        **_serialize_flight(ret_flight),
                        "price": total,
                        "price_is_total": True,
                    }
                )

        # Deliberately no _store_exact_offer_snapshots() here: that cache is keyed
        # by (origin, destination, single date) and consumers read it as a one-way
        # fare, but a round-trip leg has no standalone price to store. Writing
        # these would overwrite genuine one-way scans with round-trip totals.

        # Fallback: some routes/dates may not return paired round-trip data reliably.
        if not outbound:
            outbound, currency = _search_oneway(origin, destination, req.date)
            returns, _ = _search_oneway(destination, origin, req.return_date)

        return {"mode": "round_trip", "outbound": outbound, "returns": returns, "currency": currency}

    outbound, currency = _search_oneway(origin, destination, req.date)

    return {"mode": "one_way", "outbound": outbound, "returns": [], "currency": currency}


# ---------- Tracked flights ----------

# ---------- Scan windows ----------
# 掃描窗口與追蹤看板在趨勢頁是同一份清單（都能改名、都能刪），所以這組端點
# 刻意做成 /api/flight-boards 的鏡像：GET 列表、PATCH 改、DELETE 刪。
# 差別只在刪除語意 —— 刪看板會連底下的追蹤航班一起刪，刪窗口只是拿掉一個
# 看資料的鏡頭，price_history 一列都不會少（別的窗口還在讀同一批列）。


def _window_range(w: "ScanWindow") -> tuple[str, str]:
    """算出窗口實際的起訖日。rolling 每次呼叫重算，所以視野永遠往前推。"""
    from datetime import date as date_type, timedelta

    if w.kind == "rolling":
        days = w.rolling_days or 365
        start = date_type.today() + timedelta(days=1)
        return start.isoformat(), (start + timedelta(days=days - 1)).isoformat()
    return w.start, w.end


def _window_dict(w: "ScanWindow") -> dict:
    start, end = _window_range(w)
    from datetime import date as date_type

    days = (date_type.fromisoformat(end) - date_type.fromisoformat(start)).days + 1
    return {
        "id": w.id, "name": w.name, "kind": w.kind,
        "start": start, "end": end, "days": days,
        "copy": w.copy or f"比較 {start} → {end} 這段區間裡各出發日的最低票價。",
        "rolling_days": w.rolling_days,
        "builtin": bool(w.builtin),
        "sort_order": w.sort_order,
    }


def _valid_iso(value: str) -> bool:
    from datetime import date as date_type

    try:
        date_type.fromisoformat(value)
        return True
    except (TypeError, ValueError):
        return False


@app.get("/api/scan-windows")
def list_scan_windows():
    with get_session() as session:
        rows = (
            session.query(ScanWindow)
            .order_by(ScanWindow.sort_order, ScanWindow.created_at)
            .all()
        )
        return [_window_dict(w) for w in rows]


@app.post("/api/scan-windows", status_code=201)
def create_scan_window(req: ScanWindowRequest):
    name = (req.name or "").strip()
    if not name:
        raise HTTPException(400, "窗口名稱不可為空")
    if not (req.start and req.end and _valid_iso(req.start) and _valid_iso(req.end)):
        raise HTTPException(400, "起訖日期必須是 YYYY-MM-DD")
    if req.end < req.start:
        raise HTTPException(400, "結束日期不能早於起始日期")

    import uuid

    with get_session() as session:
        max_sort = session.query(func.max(ScanWindow.sort_order)).scalar() or 0
        w = ScanWindow(
            id=uuid.uuid4().hex[:12],
            name=name, kind="fixed",
            start=req.start, end=req.end,
            copy=(req.blurb or "").strip() or None,
            sort_order=max_sort + 10, builtin=0,
        )
        session.add(w)
        session.commit()
        return _window_dict(w)


@app.patch("/api/scan-windows/{window_id}")
def update_scan_window(window_id: str, req: ScanWindowRequest):
    with get_session() as session:
        w = session.get(ScanWindow, window_id)
        if w is None:
            raise HTTPException(404, "找不到這個窗口")

        if req.name is not None:
            name = req.name.strip()
            if not name:
                raise HTTPException(400, "窗口名稱不可為空")
            w.name = name

        # rolling 窗口的起訖日是算出來的，硬塞固定日期會讓它停止滾動 —— 擋掉，
        # 但上面的改名已經生效，所以「改名」對兩種窗口都能用。
        if req.start is not None or req.end is not None:
            if w.kind == "rolling":
                raise HTTPException(400, f"「{w.name}」是滾動窗口，日期由系統每天重算，不能手動指定")
            start = req.start if req.start is not None else w.start
            end = req.end if req.end is not None else w.end
            if not (_valid_iso(start) and _valid_iso(end)):
                raise HTTPException(400, "起訖日期必須是 YYYY-MM-DD")
            if end < start:
                raise HTTPException(400, "結束日期不能早於起始日期")
            w.start, w.end = start, end

        if req.blurb is not None:
            w.copy = req.blurb.strip() or None

        session.commit()
        return _window_dict(w)


@app.delete("/api/scan-windows/{window_id}")
def delete_scan_window(window_id: str):
    with get_session() as session:
        w = session.get(ScanWindow, window_id)
        if w is None:
            raise HTTPException(404, "找不到這個窗口")
        if w.builtin:
            raise HTTPException(400, f"「{w.name}」是內建的滾動窗口，不能刪除（可以改名）")
        session.delete(w)
        session.commit()
    return {"ok": True}


@app.get("/api/flight-boards")
def list_flight_boards():
    with get_session() as session:
        rows = (
            session.query(TrackedFlight.board, func.count(TrackedFlight.id))
            .filter(~TrackedFlight.id.like("%-OW"))
            .group_by(TrackedFlight.board)
            .all()
        )
        boards = [{"board": board or "全年", "count": count} for board, count in rows]
        boards.append({"board": "全部", "count": sum(item["count"] for item in boards)})
        # 自訂版面（含低價地圖「＋ 追蹤」建立的）預設 99，排在既有看板之後、「全部」之前
        order = {"聖殿節追蹤": 0, "過年": 1, "全年": 2, "全部": 999}
        return sorted(boards, key=lambda item: (order.get(item["board"], 99), item["board"]))


@app.patch("/api/flight-boards/{board_name}")
def rename_board(board_name: str, req: RenameBoardRequest):
    new_name = req.new_name.strip()
    if not new_name:
        raise HTTPException(400, "版面名稱不可為空")
    with get_session() as session:
        session.query(TrackedFlight).filter(
            TrackedFlight.board == board_name
        ).update({TrackedFlight.board: new_name}, synchronize_session=False)
        session.commit()
    return {"ok": True}


@app.delete("/api/flight-boards/{board_name}")
def delete_board(board_name: str):
    if board_name == "全部":
        raise HTTPException(400, "無法刪除「全部」版面")
    with get_session() as session:
        session.query(TrackedFlight).filter(
            TrackedFlight.board == board_name,
            ~TrackedFlight.id.like("%-OW"),
        ).delete(synchronize_session=False)
        session.commit()
    return {"ok": True}


@app.get("/api/flights")
def list_flights(board: Optional[str] = None):
    history_limit = 30
    with get_session() as session:
        query = session.query(TrackedFlight).filter(~TrackedFlight.id.like("%-OW"))
        if board and board != "全部":
            query = query.filter(TrackedFlight.board == board)
        flights = query.order_by(TrackedFlight.added_at.desc()).all()
        flight_ids = [f.id for f in flights]
        if not flight_ids:
            return []

        ranked = (
            session.query(
                PriceHistory.id.label("id"),
                PriceHistory.flight_id.label("flight_id"),
                func.row_number().over(
                    partition_by=PriceHistory.flight_id,
                    order_by=PriceHistory.timestamp.desc(),
                ).label("row_num"),
            )
            .filter(PriceHistory.flight_id.in_(flight_ids))
            .subquery()
        )
        recent_rows = (
            session.query(PriceHistory)
            .join(ranked, ranked.c.id == PriceHistory.id)
            .filter(ranked.c.row_num <= history_limit)
            .order_by(PriceHistory.timestamp.asc())
            .all()
        )
        aggregates = (
            session.query(
                PriceHistory.flight_id,
                func.count(PriceHistory.id),
                func.min(PriceHistory.best_price),
            )
            .filter(PriceHistory.flight_id.in_(flight_ids))
            .filter(PriceHistory.best_price.isnot(None))
            .filter(PriceHistory.best_price > 0)
            .group_by(PriceHistory.flight_id)
            .all()
        )
        history_by_flight = {flight_id: [] for flight_id in flight_ids}
        for row in recent_rows:
            history_by_flight[row.flight_id].append(row)
        aggregate_by_flight = {
            flight_id: {"count": count, "minimum": minimum}
            for flight_id, count, minimum in aggregates
        }
        rules_by_flight = alerts.rules_for(flight_ids)
        return [
            _serialize_tracked(
                flight,
                price_history=history_by_flight[flight.id],
                history_count=aggregate_by_flight.get(flight.id, {}).get("count", 0),
                cheapest_raw=aggregate_by_flight.get(flight.id, {}).get("minimum"),
                include_history_urls=False,
                alert_rule=rules_by_flight[flight.id],
            )
            for flight in flights
        ]


def _track_leg_price(origin: str, destination: str, date: str, cabin: str, stops: str):
    """One interactive one-way search — used to price each half of a
    brand-new round-trip track independently. `interactive=True` keeps this
    fast and retry-free since it runs inside a synchronous POST the user is
    waiting on, not a background job (see `scan_ops._attempt_leg` for the
    retrying counterpart used on subsequent refreshes)."""
    filters = build_filters(origin, destination, date, None, cabin, stops)
    results, currency = search_with_currency(filters, top_n=1, interactive=True)
    if not results:
        return None, None, currency, None
    result, _token = results[0]
    price, airline = _extract_price_and_airline(result)
    return (price if _valid_price(price) else None), airline, currency, result


def _track_round_trip_price(origin: str, destination: str, date: str, return_date: str, cabin: str, stops: str):
    """Round-trip price for a brand-new track = 去程單程 + 回程單程, summed in
    TWD — the same method `/api/vacations` (低價地圖) uses to build its
    combos, so the number a person just saw there is the number that greets
    them the moment they track it. Returns (total_twd, airline, legs), all
    None when either leg can't be priced; `legs` is the per-leg breakdown
    stored in PriceHistory.legs_json (see scan_ops.leg_detail).
    """
    out_price, out_airline, out_cur, out_result = _track_leg_price(origin, destination, date, cabin, stops)
    if not _valid_price(out_price):
        return None, None, None
    ret_price, ret_airline, ret_cur, ret_result = _track_leg_price(destination, origin, return_date, cabin, stops)
    if not _valid_price(ret_price):
        return None, None, None
    out_twd = _vacation_twd(out_price, out_cur)
    ret_twd = _vacation_twd(ret_price, ret_cur)
    if not out_twd or not ret_twd:
        return None, None, None
    airline = " / ".join(a for a in (out_airline, ret_airline) if a) or None
    legs = {
        "outbound": scan_ops.leg_detail(
            origin, destination, date, out_result, out_price, out_cur, out_twd, out_airline,
        ),
        "return": scan_ops.leg_detail(
            destination, origin, return_date, ret_result, ret_price, ret_cur, ret_twd, ret_airline,
        ),
    }
    return out_twd + ret_twd, airline, legs


@app.post("/api/flights", status_code=201)
def track_flight(req: TrackRequest):
    origin = req.origin.upper().strip()
    destination = req.destination.upper().strip()

    route_id = f"{origin}-{destination}-{req.date}"
    if req.return_date:
        route_id += f"-RT-{req.return_date}"

    with get_session() as session:
        if session.get(TrackedFlight, route_id):
            raise HTTPException(409, f"Already tracking {route_id}")

        now = datetime.now(timezone.utc)
        best_price = None
        airline = None
        booking_url = None
        rt_legs = None

        try:
            if req.return_date:
                currency = "TWD"
                best_price, airline, rt_legs = _track_round_trip_price(
                    origin, destination, req.date, req.return_date, req.cabin, req.stops,
                )
            else:
                filters = build_filters(origin, destination, req.date, None, req.cabin, req.stops)
                results, currency = search_with_currency(filters, top_n=1, interactive=True)
                if results:
                    result, _token = results[0]
                    best_price, airline = _extract_price_and_airline(result)
                    if not _valid_price(best_price):
                        best_price = None
        except KeyError as e:
            raise HTTPException(400, f"Unknown airport code: {e}")

        if _valid_price(best_price):
            booking_url = _flight_link(origin, destination, req.date, req.return_date, currency)

        tracked = TrackedFlight(
            id=route_id,
            origin=origin,
            destination=destination,
            date=req.date,
            return_date=req.return_date,
            cabin=req.cabin,
            stops=req.stops,
            target_price=req.target_price,
            currency=currency,
            board=req.board or "全年",
            added_at=now,
        )
        session.add(tracked)
        if _valid_price(best_price):
            conversion = fx.convert(best_price, currency)
            session.add(PriceHistory(
                flight_id=route_id,
                timestamp=now,
                best_price=best_price,
                airline=airline,
                booking_url=booking_url,
                currency=currency,
                price_twd=conversion.twd,
                fx_rate=conversion.rate,
                fx_source=conversion.fx_source,
                source="live_search",
                legs_json=_json.dumps(rt_legs, ensure_ascii=False) if rt_legs else None,
            ))
        session.commit()
        session.refresh(tracked)
        payload = _serialize_tracked(tracked)
    # Give the new route its own notification rules straight away, so the card
    # can state what will actually notify you instead of "global defaults".
    alerts.ensure_rule(route_id)
    payload["alert_rule"] = alerts.get_rule(route_id)
    payload["alert_summary"] = alerts.describe(payload["alert_rule"])
    payload["next_scan"] = _next_scan_hint()
    return payload


@app.delete("/api/flights/{flight_id:path}")
def remove_flight(flight_id: str):
    with get_session() as session:
        flight = session.get(TrackedFlight, flight_id)
        if not flight:
            raise HTTPException(404, f"Flight {flight_id} not found")
        session.delete(flight)
        session.commit()
    return {"ok": True}


@app.get("/api/flights/{flight_id:path}/offers")
def get_flight_offers(flight_id: str, limit: int = 10):
    limit = max(1, min(limit, 20))
    with get_session() as session:
        flight = session.get(TrackedFlight, flight_id)
        if not flight:
            raise HTTPException(404, f"Flight {flight_id} not found")

    try:
        filters = build_filters(
            flight.origin, flight.destination, flight.date,
            flight.return_date, flight.cabin, flight.stops,
        )
        results, currency = search_with_currency(filters, top_n=limit, interactive=True)
    except Exception as e:
        raise HTTPException(500, str(e))

    offers = []
    snapshots = []
    for idx, (result, token) in enumerate((results or [])[:limit], start=1):
        if isinstance(result, tuple):
            out_flight, ret_flight = result
            price = offer_total(result)
            airline = _airline_display_name(out_flight.legs[0].airline) if out_flight.legs else "Unknown"
            duration = (out_flight.duration or 0) + (ret_flight.duration or 0)
            stops = (out_flight.stops or 0) + (ret_flight.stops or 0)
            outbound = _serialize_flight(out_flight)
            returns = _serialize_flight(ret_flight)
            # No snapshot write for round trips — see _store_exact_offer_snapshots:
            # a round-trip leg has no standalone fare to cache under its own date.
        else:
            price = round(result.price, 2)
            airline = _airline_display_name(result.legs[0].airline) if result.legs else "Unknown"
            duration = result.duration
            stops = result.stops
            outbound = _serialize_flight(result)
            returns = None
            snapshots.append(
                (flight.origin, flight.destination, flight.date, result, currency,
                 _flight_link(flight.origin, flight.destination, flight.date, None, currency, token))
            )

        offers.append(
            {
                "rank": idx,
                "airline": airline,
                "price": to_twd(price, currency),
                "duration": duration,
                "stops": stops,
                "booking_url": _flight_link(
                    flight.origin,
                    flight.destination,
                    flight.date,
                    flight.return_date,
                    currency,
                    token,
                ),
                "outbound": outbound,
                "return": returns,
            }
        )

    _store_exact_offer_snapshots(snapshots)
    if not offers:
        offers = _cached_tracked_offers(flight, limit)
    offers = sorted(offers, key=lambda x: x["price"] if x["price"] is not None else 10**12)
    return {"flight_id": flight_id, "currency": "TWD", "offers": offers[:limit]}


@app.get("/api/flights/{flight_id:path}/history")
def get_flight_history(flight_id: str):
    """Load the complete history only when the user opens one flight drawer."""
    with get_session() as session:
        flight = (
            session.query(TrackedFlight)
            .options(selectinload(TrackedFlight.price_history))
            .filter(TrackedFlight.id == flight_id)
            .first()
        )
        if not flight:
            raise HTTPException(404, f"Flight {flight_id} not found")
        return _serialize_tracked(flight)


@app.post("/api/flights/check", status_code=202)
def check_prices(board: Optional[str] = None):
    """Queue a refresh of every tracked route and return immediately.

    This used to walk the routes inline — one Google Flights round-trip each,
    with the browser holding the connection the whole time. At 273 tracked
    routes that is minutes of held request and a guaranteed proxy timeout, and
    nothing stopped a second click from doubling the request rate against the
    endpoint that rate-limits hardest. Now it enqueues; poll /api/jobs/{id}.
    """
    kind = "refresh_board" if board and board != "全部" else "refresh_all"
    job, created = jobs.enqueue(kind, {"board": board} if board else {})
    return {
        "job": job,
        "created": created,
        # False means an equivalent scan was already running and *that* job is
        # returned — the UI shows its progress rather than starting a second.
        "duplicate": not created,
        "message": "已排入背景掃描" if created else "已有掃描在執行中，顯示該任務進度",
    }


@app.post("/api/jobs", status_code=202)
def create_job(req: "JobRequest"):
    job, created = jobs.enqueue(req.kind, req.params or {})
    return {"job": job, "created": created, "duplicate": not created}


@app.get("/api/jobs")
def list_jobs(limit: int = 10):
    return {"active": jobs.active_job(), "recent": jobs.recent_jobs(limit)}


@app.get("/api/jobs/active")
def get_active_job():
    return {"job": jobs.active_job()}


@app.get("/api/jobs/{job_id}")
def read_job(job_id: str):
    job = jobs.get_job(job_id)
    if not job:
        raise HTTPException(404, f"Job {job_id} not found")
    return job


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    job = jobs.request_cancel(job_id)
    if not job:
        raise HTTPException(404, f"Job {job_id} not found")
    return job


@app.post("/api/jobs/retry-failed", status_code=202)
def retry_failed_items():
    """Re-run only what the latest scheduled run failed on.

    Deliberately scoped to the newest run per job kind: replaying last week's
    failures would fire a pile of requests at routes that have since succeeded.
    """
    failures = system_status.failed_items()
    flight_ids = sorted({item["flight_id"] for item in failures if item.get("flight_id")})
    if not flight_ids:
        return {"job": None, "created": False, "message": "沒有需要重跑的失敗項目"}
    job, created = jobs.enqueue("retry_failed", {"flight_ids": flight_ids})
    return {"job": job, "created": created, "duplicate": not created, "count": len(flight_ids)}


# ---------- Vacation flight detail ----------

@app.get("/api/vacations/detail")
def vacation_detail(dest: str, date: str, return_date: str, results: int = 5):
    """Fetch live outbound + return flight details for a vacation combo."""
    results = max(1, min(results, 10))
    origin = settings.home_origin()

    def _save_snapshots(orig, dst, dt, offers):
        if not offers:
            return
        try:
            with get_session() as session:
                session.query(FlightOfferSnapshot).filter(
                    FlightOfferSnapshot.origin == orig,
                    FlightOfferSnapshot.destination == dst,
                    FlightOfferSnapshot.date == dt,
                ).delete(synchronize_session=False)
                for offer in offers:
                    session.add(FlightOfferSnapshot(
                        origin=orig,
                        destination=dst,
                        date=dt,
                        fetched_at=datetime.now(timezone.utc),
                        price_twd=offer.get("price_twd"),
                        airline=offer.get("airline"),
                        duration=offer.get("duration"),
                        stops=offer.get("stops"),
                        legs_json=_json.dumps(offer.get("legs") or [], ensure_ascii=False),
                        booking_url=offer.get("booking_url"),
                    ))
                session.commit()
        except Exception:
            pass  # A cache write must never hide otherwise valid live results.

    def _cached(orig, dst, dt):
        with get_session() as session:
            snapshots = (
                session.query(FlightOfferSnapshot)
                .filter(
                    FlightOfferSnapshot.origin == orig,
                    FlightOfferSnapshot.destination == dst,
                    FlightOfferSnapshot.date == dt,
                )
                .order_by(FlightOfferSnapshot.price_twd.asc())
                .limit(results)
                .all()
            )
            if snapshots:
                return [{
                    "price_twd": round(s.price_twd) if s.price_twd else None,
                    "airline": s.airline,
                    "duration": s.duration,
                    "stops": s.stops,
                    "legs": _json.loads(s.legs_json or "[]"),
                    "booking_url": s.booking_url or _search_results_url(orig, dst, dt, None, "TWD"),
                    "cached": True,
                    "observed_at": s.fetched_at.isoformat() if s.fetched_at else None,
                } for s in snapshots]

            flight = session.get(TrackedFlight, f"{orig}-{dst}-{dt}-OW")
            if not flight:
                return []
            history = (
                session.query(PriceHistory)
                .filter(PriceHistory.flight_id == flight.id, PriceHistory.best_price.isnot(None))
                .order_by(PriceHistory.timestamp.desc())
                .first()
            )
            if not history:
                return []
            return [{
                "price_twd": to_twd(history.best_price, flight.currency or "TWD"),
                "airline": history.airline,
                "duration": None,
                "stops": None,
                "legs": [],
                "booking_url": history.booking_url or _search_results_url(orig, dst, dt, None, "TWD"),
                "cached": True,
                "price_only": True,
                "observed_at": history.timestamp.isoformat() if history.timestamp else None,
            }]

    def _fetch(orig, dst, dt):
        try:
            filters = build_filters(orig, dst, dt, None, "ECONOMY", "ANY")
            flights, currency = search_with_currency(filters, top_n=results, interactive=True)
            out = []
            for item in (flights or [])[:results]:
                f, token = item if isinstance(item, tuple) and len(item) == 2 else (item, None)
                if isinstance(f, tuple):
                    f = f[0]
                legs = []
                for leg in getattr(f, "legs", []):
                    legs.append({
                        "airline": leg.airline.value,
                        "airline_code": leg.airline.name,
                        "flight_number": leg.flight_number,
                        "from": leg.departure_airport.name,
                        "to": leg.arrival_airport.name,
                        "dep": leg.departure_datetime.strftime("%H:%M"),
                        "arr": leg.arrival_datetime.strftime("%H:%M"),
                    })
                out.append({
                    "price_twd": to_twd(getattr(f, "price", None), currency),
                    "airline": _airline_display_name(f.legs[0].airline) if f.legs else None,
                    "duration": getattr(f, "duration", None),
                    "stops": getattr(f, "stops", 0),
                    "legs": legs,
                    "booking_url": _flight_link(orig, dst, dt, None, currency, token),
                    "cached": False,
                })
            _save_snapshots(orig, dst, dt, out)
            return out, currency
        except Exception:
            return [], "KRW"

    outbound, cur = _fetch(origin, dest.upper(), date)
    returns, _    = _fetch(dest.upper(), origin, return_date)
    outbound_from_cache = not outbound
    returns_from_cache = not returns
    if outbound_from_cache:
        outbound = _cached(origin, dest.upper(), date)
    if returns_from_cache:
        returns = _cached(dest.upper(), origin, return_date)
    return {
        "outbound": outbound,
        "returns": returns,
        "currency": "TWD",
        "cached": outbound_from_cache or returns_from_cache,
    }


# ---------- Google Flights deep link ----------

@app.get("/api/gf-link")
def gf_link(origin: str, dest: str, date: str, return_date: Optional[str] = None):
    """Redirect to Google Flights search results for the given route."""
    try:
        url = build_google_flights_url(origin, dest, date, return_date, "TWD")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    return RedirectResponse(url, status_code=302)


# ---------- Instance configuration ----------

@app.get("/api/config")
def get_config():
    """Home origin, currency and locale for this install.

    The frontend used to hardcode 'TPE' for the map origin, the route-direction
    heuristic and every input placeholder, so a user departing from anywhere
    else got a UI that quietly described someone else's trips.
    """
    return settings.as_dict()


# ---------- 台灣國定假日行事曆 ----------

@app.get("/api/holidays")
def list_holidays():
    """台灣國定假日連假一覽（2026、2027，加上 116 年日曆表已公告的 2028 元旦補假），
    供主頁「行事曆」分頁使用。

    資料來自 holidays.py（行政院人事行政總處官方公告，見 DESIGN-chat-agent.md）——
    跟聊天助理的 resolve_holiday 工具讀同一份表，網頁上看到的和 AI 答的保證一致。
    """
    from datetime import timedelta
    today = (datetime.now(timezone.utc) + timedelta(hours=8)).date().isoformat()
    entries = holidays.all_entries()
    for e in entries:
        e["is_past"] = e["range_end"] < today
    # published_years 不等於 holidays 裡出現過的年份：2028 有一筆跨年補假，但整份
    # 117 年行事曆還沒公布。前端的票價日曆靠這個分辨「這個月沒連假」與「這個月
    # 還不知道」，兩者畫成一樣會讓人白白放棄一段可能存在的假期。
    return {
        "today": today,
        "holidays": entries,
        "published_years": list(holidays.PUBLISHED_YEARS),
    }


# ---------- Airport reference data ----------

@app.get("/api/airports")
def list_airports():
    """Names, geography and map coordinates for every known airport.

    The world map used to carry its own copy of the coordinates in index.html,
    so a newly scanned destination stayed invisible on the map until someone
    remembered to add it there too. Serving them from the airports table means
    adding a row to data/airports.csv is the only step.
    """
    return {
        "coords": airports.coords(),
        "labels": airports.labels(),
        "regions": airports.regions(),
        "countries": airports.countries(),
    }


# ---------- Vacation analysis ----------

# Destination names and the default destination set both come from the airports
# table now (see flightclaw/airports.py). The dict this replaced was missing PUS
# and CJU even though the scan collects prices for them, so those two silently
# never appeared in vacation results.


def _vacation_twd(price, currency):
    """Convert a scanned leg price to TWD, rejecting implausibly low values.

    Scans occasionally record a partial/placeholder fare; anything under
    NT$1,000 for an international leg is treated as noise rather than a deal.
    """
    if price is None or price <= 0:
        return None
    converted = to_twd(price, currency or "TWD")
    return converted if converted is not None and converted >= 1000 else None


@app.get("/api/vacations")
def get_vacations(
    dest: Optional[str] = None,
    nights: Optional[str] = None,
    month: Optional[str] = None,
    min_price: Optional[int] = None,
    max_price: Optional[int] = None,
    start: str = "2027-01-29",
    end: str = "2027-02-14",
    depart_from: Optional[str] = None,
    depart_to: Optional[str] = None,
    return_from: Optional[str] = None,
    return_to: Optional[str] = None,
    sort_by: Optional[str] = None,
    sort_dir: str = "asc",
    top: int = 50,
):
    """Return cheapest round-trip vacation combos from holiday scan data."""
    from datetime import date as date_type, timedelta

    DEST_LABELS = airports.labels()
    DESTINATIONS = airports.codes(scan_default=True)
    home = settings.home_origin()
    money = settings.currency()
    TRIP_DURATIONS = list(range(3, 17))
    if nights:
        try:
            TRIP_DURATIONS = [int(n) for n in nights.split(",")]
        except ValueError:
            pass
    dest_filter = [d.upper() for d in dest.split(",")] if dest else DESTINATIONS
    if min_price is not None and min_price < 0:
        raise HTTPException(400, "min_price must be >= 0")
    if max_price is not None and max_price < 0:
        raise HTTPException(400, "max_price must be >= 0")
    if min_price is not None and max_price is not None and min_price > max_price:
        raise HTTPException(400, "min_price must not exceed max_price")
    try:
        start_date = date_type.fromisoformat(start)
        end_date = date_type.fromisoformat(end)
    except ValueError:
        raise HTTPException(400, "start/end must use YYYY-MM-DD")
    if end_date < start_date:
        raise HTTPException(400, "end must be after start")

    # depart_*/return_* are the UI's「日期區間」filter: unlike start/end (which
    # frame the whole scan window) these pin one specific leg to a date range,
    # so "departs between A and B" stays a real filter instead of a lower bound
    # the price-sorted top-N never notices.
    def _iso_bound(name: str, value: Optional[str]) -> Optional[str]:
        if not value:
            return None
        try:
            return date_type.fromisoformat(value).isoformat()
        except ValueError:
            raise HTTPException(400, f"{name} must use YYYY-MM-DD")

    dep_from = _iso_bound("depart_from", depart_from)
    dep_to = _iso_bound("depart_to", depart_to)
    ret_from = _iso_bound("return_from", return_from)
    ret_to = _iso_bound("return_to", return_to)
    if dep_from and dep_to and dep_from > dep_to:
        raise HTTPException(400, "depart_from must not exceed depart_to")
    if ret_from and ret_to and ret_from > ret_to:
        raise HTTPException(400, "return_from must not exceed return_to")

    # The table only receives ``top`` rows.  Sorting those rows in the browser
    # gives a false answer for columns such as nights: the longest trips have
    # often already been discarded by the cheapest-first cap.  Accept the
    # table's sort here so the cap is applied *after* the requested ordering.
    sort_values = {
        "dest": lambda c: c["dest_label"],
        "depart": lambda c: c["depart"],
        "return": lambda c: c["return"],
        "nights": lambda c: c["nights"],
        "out": lambda c: c["out_twd"],
        "ret": lambda c: c["ret_twd"],
        "total": lambda c: c["total_twd"],
        "airline": lambda c: " / ".join(
            value for value in (c.get("out_airline"), c.get("ret_airline")) if value
        ),
    }
    if sort_by is not None and sort_by not in sort_values:
        raise HTTPException(400, "unsupported sort_by")
    if sort_dir not in {"asc", "desc"}:
        raise HTTPException(400, "sort_dir must be asc or desc")

    with get_session() as session:
        # Fetch only the latest valid price for routes that can participate in
        # this request.  The previous implementation loaded every historical OW
        # row (~205k) and discarded almost all of them in Python.
        latest_ids = (
            session.query(
                PriceHistory.flight_id.label("flight_id"),
                func.max(PriceHistory.id).label("price_history_id"),
            )
            .join(TrackedFlight, TrackedFlight.id == PriceHistory.flight_id)
            .filter(TrackedFlight.id.like("%-OW"))
            .filter(TrackedFlight.date >= start_date.isoformat())
            .filter(TrackedFlight.date <= end_date.isoformat())
            .filter(PriceHistory.best_price.isnot(None))
            .filter(PriceHistory.best_price > 0)
            .filter(or_(
                (TrackedFlight.origin == home) & (TrackedFlight.destination.in_(dest_filter)),
                (TrackedFlight.destination == home) & (TrackedFlight.origin.in_(dest_filter)),
            ))
            .group_by(PriceHistory.flight_id)
            .subquery()
        )
        rows = (
            session.query(TrackedFlight, PriceHistory)
            .join(latest_ids, latest_ids.c.flight_id == TrackedFlight.id)
            .join(PriceHistory, PriceHistory.id == latest_ids.c.price_history_id)
            .all()
        )

    # latest price per route
    prices: dict = {}
    for tf, ph in rows:
        key = (tf.origin, tf.destination, tf.date)
        if key not in prices or (ph.timestamp and prices[key][3] and ph.timestamp > prices[key][3]):
            prices[key] = (ph.best_price, tf.currency, ph.airline, ph.timestamp)

    # pair outbound + return inside the selected leave window.
    combos = []
    d = start_date
    while d <= end_date:
        ds = d.isoformat()
        for destination in dest_filter:
            out_key = (home, destination, ds)
            if out_key not in prices:
                continue
            out_price, out_cur, out_airline, _ = prices[out_key]
            out_twd = _vacation_twd(out_price, out_cur)
            if not out_twd:
                continue
            for n in TRIP_DURATIONS:
                ret_date = d + timedelta(days=n)
                if ret_date > end_date:
                    break
                ret_key = (destination, home, ret_date.isoformat())
                if ret_key not in prices:
                    continue
                ret_price, ret_cur, ret_airline, _ = prices[ret_key]
                ret_twd = _vacation_twd(ret_price, ret_cur)
                if not ret_twd:
                    continue
                combos.append({
                    "dest": destination,
                    "dest_label": DEST_LABELS.get(destination, destination),
                    "depart": ds,
                    "return": ret_date.isoformat(),
                    "nights": n,
                    "out_twd": out_twd,
                    "ret_twd": ret_twd,
                    "total_twd": out_twd + ret_twd,
                    "out_airline": out_airline,
                    "ret_airline": ret_airline,
                })
        d += timedelta(days=1)

    combos.sort(key=lambda x: x["total_twd"])

    # filter by month
    if month:
        combos = [c for c in combos if c["depart"].startswith(month)]

    # filter by explicit departure / return date windows.  Applied before
    # price_bounds and the top-N cap so the table, calendar, chart and monthly
    # summary all describe the same set of combos.
    if dep_from:
        combos = [c for c in combos if c["depart"] >= dep_from]
    if dep_to:
        combos = [c for c in combos if c["depart"] <= dep_to]
    if ret_from:
        combos = [c for c in combos if c["return"] >= ret_from]
    if ret_to:
        combos = [c for c in combos if c["return"] <= ret_to]

    # Full price span still available under the current dest/nights/month
    # selection — captured before the price filter so the UI can show it as a
    # hint without the value collapsing onto whatever range is already applied.
    price_bounds = {
        "min": min((c["total_twd"] for c in combos), default=None),
        "max": max((c["total_twd"] for c in combos), default=None),
    }

    # filter by round-trip total price range (TWD).  Applied before the top-N cap
    # so the calendar, chart and monthly summary all reflect the same window.
    if min_price is not None:
        combos = [c for c in combos if c["total_twd"] >= min_price]
    if max_price is not None:
        combos = [c for c in combos if c["total_twd"] <= max_price]

    def _ordered(items, key_name="total", direction="asc"):
        value = sort_values[key_name]
        # Stable pre-sort keeps equal values cheapest-first in either direction.
        priced = sorted(items, key=lambda c: c["total_twd"])
        present = [c for c in priced if value(c) not in (None, "")]
        missing = [c for c in priced if value(c) in (None, "")]
        present.sort(key=value, reverse=direction == "desc")
        return present + missing

    def _select_deals(items, key_name="total", direction="asc"):
        # Deduplicate and cap per destination after ordering.  That preserves
        # destination diversity while still including the true longest (or
        # earliest, latest, etc.) rows for a sorted table.
        seen = set()
        per_dest: dict = {d: [] for d in dest_filter}
        per_dest_limit = max(1, top // len(dest_filter))
        for c in _ordered(items, key_name, direction):
            k = (c["dest"], c["depart"], c["return"])
            if k in seen:
                continue
            seen.add(k)
            bucket = per_dest.get(c["dest"])
            if bucket is not None and len(bucket) < per_dest_limit:
                bucket.append(c)

        buckets = [v for v in per_dest.values() if v]
        unique = []
        i = 0
        while any(i < len(b) for b in buckets):
            for bucket in buckets:
                if i < len(bucket):
                    unique.append(bucket[i])
            i += 1
        return _ordered(unique, key_name, direction)[:top]

    # monthly summary (cheapest per month × destination)
    monthly: dict = {}
    for c in combos:
        m = c["depart"][:7]
        mk = (m, c["dest"])
        if mk not in monthly or c["total_twd"] < monthly[mk]["total_twd"]:
            monthly[mk] = c

    monthly_list = sorted(monthly.values(), key=lambda x: (x["depart"][:7], x["dest"]))

    # Booking links only matter for the combos that actually leave this endpoint.
    # Building three URLs inside the pairing loop meant hundreds of thousands of
    # throwaway strings on a full-year range; combos here are shared dict
    # references, so tagging both lists covers everything the client sees.
    top_deals = _select_deals(combos)
    table_deals = _select_deals(combos, sort_by or "total", sort_dir)

    def _attach_urls(items):
        for c in items:
            if "booking_url" in c:
                continue
            c["out_url"] = _search_results_url(home, c["dest"], c["depart"], None, money)
            c["return_url"] = _search_results_url(c["dest"], home, c["return"], None, money)
            c["booking_url"] = _search_results_url(home, c["dest"], c["depart"], c["return"], money)

    _attach_urls(top_deals)
    _attach_urls(table_deals)
    _attach_urls(monthly_list)

    # per-destination monthly avg (for chart)
    dest_monthly_avg: dict = {}
    dest_monthly_min: dict = {}
    for c in combos:
        m = c["depart"][:7]
        key2 = (c["dest"], m)
        if key2 not in dest_monthly_avg:
            dest_monthly_avg[key2] = []
        dest_monthly_avg[key2].append(c["total_twd"])
        if key2 not in dest_monthly_min or c["total_twd"] < dest_monthly_min[key2]:
            dest_monthly_min[key2] = c["total_twd"]

    chart_data = {}
    for destination in DESTINATIONS:
        chart_data[destination] = {}
        d2 = date_type(start_date.year, start_date.month, 1)
        while d2 <= end_date:
            m = d2.strftime("%Y-%m")
            key2 = (destination, m)
            chart_data[destination][m] = dest_monthly_min.get(key2)
            d2 = date_type(d2.year + (d2.month // 12), (d2.month % 12) + 1, 1)
    months = []
    d3 = date_type(start_date.year, start_date.month, 1)
    while d3 <= end_date:
        months.append(d3.strftime("%Y-%m"))
        d3 = date_type(d3.year + (d3.month // 12), (d3.month % 12) + 1, 1)

    return {
        "top_deals": top_deals,
        "table_deals": table_deals,
        "monthly_summary": monthly_list,
        "chart_data": chart_data,
        "dest_labels": DEST_LABELS,
        "meta": {
            "start": start_date.isoformat(),
            "end": end_date.isoformat(),
            "months": months,
            "nights": TRIP_DURATIONS,
            "min_price": min_price,
            "max_price": max_price,
            "depart_from": dep_from,
            "depart_to": dep_to,
            "return_from": ret_from,
            "return_to": ret_to,
            "sort_by": sort_by,
            "sort_dir": sort_dir,
            "price_bounds": price_bounds,
        },
    }


# A vacation combo has no tracked_flights row of its own — it is two one-way
# legs paired at request time — so its "history" has to be rebuilt by aligning
# the two legs' price_history series day by day.
_VACATION_HISTORY_MAX_COMBOS = 40

# Only pair an outbound observation with a return observation when both were
# seen within this many days of each other. Without the cap a leg scanned today
# would be added to one last seen in April and the total would be fiction.
_VACATION_HISTORY_STALE_DAYS = 7

# Early scan runs recorded economy fares one to two orders of magnitude too high
# (the 2026-04-19 run has every 春節 leg between NT$144k and NT$765k, against
# NT$3k-17k from the next run onward). Latest-price views never saw them because
# they only read the newest row; a history series does, and one such day flattens
# the whole chart. Drop days that sit far above the leg's own median instead of
# hard-coding a ceiling, so the guard tracks the route's real price level.
_VACATION_HISTORY_OUTLIER_MULTIPLE = 6
_VACATION_HISTORY_OUTLIER_MIN_POINTS = 5


def _drop_price_outliers(days: dict) -> dict:
    """Strip implausible spikes from one leg's day → price map."""
    if len(days) < _VACATION_HISTORY_OUTLIER_MIN_POINTS:
        return days
    ordered = sorted(days.values())
    median = ordered[len(ordered) // 2]
    if median <= 0:
        return days
    ceiling = median * _VACATION_HISTORY_OUTLIER_MULTIPLE
    return {day: price for day, price in days.items() if price <= ceiling}


def _scan_day(ts) -> str:
    """Bucket a scan timestamp into the Taipei calendar day it belongs to.

    Timestamps are written as UTC; the boards are all TPE-departure, so days
    are labelled in the traveller's timezone to match the rest of the UI.
    """
    from datetime import timedelta

    if ts.tzinfo is not None:
        ts = ts.astimezone(timezone.utc).replace(tzinfo=None)
    return (ts + timedelta(hours=8)).date().isoformat()


def _parse_vacation_combos(raw: str):
    """Parse `DEST:DEPART:RETURN,…` into validated (dest, depart, return) tuples."""
    from datetime import date as date_type

    combos = []
    seen = set()
    for chunk in raw.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = chunk.split(":")
        if len(parts) != 3:
            raise HTTPException(400, f"combo must be DEST:DEPART:RETURN, got {chunk!r}")
        dest, depart, ret = parts[0].strip().upper(), parts[1].strip(), parts[2].strip()
        try:
            if date_type.fromisoformat(ret) <= date_type.fromisoformat(depart):
                raise HTTPException(400, f"return must be after depart in {chunk!r}")
        except ValueError:
            raise HTTPException(400, f"dates must use YYYY-MM-DD in {chunk!r}")
        key = (dest, depart, ret)
        if key in seen:
            continue
        seen.add(key)
        combos.append(key)
        if len(combos) >= _VACATION_HISTORY_MAX_COMBOS:
            break
    if not combos:
        raise HTTPException(400, "combos is required, e.g. combos=NRT:2027-01-31:2027-02-09")
    return combos


def _daily_leg_prices(session, legs):
    """Return {(origin, destination, date): {scan_day: twd}} for the given legs."""
    if not legs:
        return {}

    conditions = [
        (TrackedFlight.origin == origin)
        & (TrackedFlight.destination == destination)
        & (TrackedFlight.date == depart)
        for origin, destination, depart in legs
    ]
    rows = (
        session.query(
            TrackedFlight.origin,
            TrackedFlight.destination,
            TrackedFlight.date,
            TrackedFlight.currency,
            PriceHistory.timestamp,
            PriceHistory.best_price,
        )
        .join(PriceHistory, PriceHistory.flight_id == TrackedFlight.id)
        .filter(TrackedFlight.id.like("%-OW"))
        .filter(PriceHistory.best_price.isnot(None))
        .filter(PriceHistory.best_price > 0)
        .filter(PriceHistory.timestamp.isnot(None))
        .filter(or_(*conditions))
        .order_by(PriceHistory.id)
        .all()
    )

    series: dict = {}
    for origin, destination, depart, currency, ts, price in rows:
        twd = _vacation_twd(price, currency)
        if twd is None:
            continue
        # Rows arrive id-ascending, so a later scan on the same day overwrites an
        # earlier one and each day keeps its final observation.
        series.setdefault((origin, destination, depart), {})[_scan_day(ts)] = twd
    return {leg: _drop_price_outliers(days) for leg, days in series.items()}


def _align_leg_history(out_days: dict, ret_days: dict):
    """Merge two legs' daily prices into a round-trip total series.

    Legs are not always scanned on the same days, so the last known price of
    each leg is carried forward — but only while both observations stay within
    `_VACATION_HISTORY_STALE_DAYS` of each other.
    """
    from datetime import date as date_type

    points = []
    last_out = last_ret = None
    last_out_day = last_ret_day = None

    for day in sorted(set(out_days) | set(ret_days)):
        if day in out_days:
            last_out, last_out_day = out_days[day], day
        if day in ret_days:
            last_ret, last_ret_day = ret_days[day], day
        if last_out is None or last_ret is None:
            continue
        gap = abs(
            (date_type.fromisoformat(last_out_day) - date_type.fromisoformat(last_ret_day)).days
        )
        if gap > _VACATION_HISTORY_STALE_DAYS:
            continue
        points.append({
            "date": day,
            "out_twd": last_out,
            "ret_twd": last_ret,
            "total_twd": last_out + last_ret,
            "out_observed": last_out_day,
            "ret_observed": last_ret_day,
            # True when at least one leg's price was carried forward rather than
            # scanned on this day — the UI dims these so a flat run isn't read
            # as a genuinely stable fare.
            "carried": last_out_day != day or last_ret_day != day,
        })
    return points


@app.get("/api/vacations/history")
def vacation_history(combos: str, origin: Optional[str] = None):
    """Rebuild round-trip price history for one or more vacation combos.

    `combos` is a comma-separated list of `DEST:DEPART:RETURN`, e.g.
    `NRT:2027-01-31:2027-02-09,KIX:2027-02-04:2027-02-14`.
    """
    from datetime import date as date_type

    origin = (origin or settings.home_origin()).upper().strip()
    parsed = _parse_vacation_combos(combos)

    legs = set()
    for dest, depart, ret in parsed:
        legs.add((origin, dest, depart))
        legs.add((dest, origin, ret))

    with get_session() as session:
        daily = _daily_leg_prices(session, legs)

    series = []
    for dest, depart, ret in parsed:
        points = _align_leg_history(
            daily.get((origin, dest, depart), {}),
            daily.get((dest, origin, ret), {}),
        )
        entry = {
            "key": f"{dest}:{depart}:{ret}",
            "dest": dest,
            "dest_label": airports.name(dest),
            "depart": depart,
            "return": ret,
            "nights": (date_type.fromisoformat(ret) - date_type.fromisoformat(depart)).days,
            "points": points,
            "observations": len(points),
            "booking_url": _search_results_url(origin, dest, depart, ret, "TWD"),
        }
        if points:
            low = min(points, key=lambda p: p["total_twd"])
            high = max(points, key=lambda p: p["total_twd"])
            latest = points[-1]
            entry.update({
                "low_twd": low["total_twd"],
                "low_date": low["date"],
                "high_twd": high["total_twd"],
                "high_date": high["date"],
                "latest_twd": latest["total_twd"],
                "latest_date": latest["date"],
                "first_date": points[0]["date"],
                "is_low": latest["total_twd"] <= low["total_twd"],
                "pct_from_low": round(
                    (latest["total_twd"] - low["total_twd"]) / low["total_twd"] * 100, 1
                ),
            })
        series.append(entry)

    return {
        "origin": origin,
        "currency": "TWD",
        "stale_days": _VACATION_HISTORY_STALE_DAYS,
        "series": series,
    }


# ---------- Helpers ----------

def _extract_price_and_airline(result):
    """Given a search result (single flight or round-trip tuple), return (total_price, airline)."""
    outbound = result[0] if isinstance(result, tuple) else result
    airline = _airline_display_name(outbound.legs[0].airline) if outbound.legs else None
    return offer_total(result), airline


def _valid_price(price):
    return price is not None and price > 0


def _airline_display_name(airline):
    return getattr(airline, "value", None) or getattr(airline, "name", None) or str(airline)


def _serialize_flight(flight):
    legs = []
    for leg in flight.legs:
        legs.append(
            {
                "airline": _airline_display_name(leg.airline),
                "airline_code": getattr(leg.airline, "name", None),
                "flight_number": leg.flight_number,
                "departure_airport": leg.departure_airport.value,
                "arrival_airport": leg.arrival_airport.value,
                "departure_time": leg.departure_datetime.strftime("%H:%M"),
                "arrival_time": leg.arrival_datetime.strftime("%H:%M"),
            }
        )
    return {"price": round(flight.price, 2), "duration": flight.duration, "stops": flight.stops, "legs": legs}


def _store_exact_offer_snapshots(entries):
    """Replace cached exact offers for every route/date represented in entries."""
    if not entries:
        return
    try:
        grouped = {}
        for origin, destination, date, flight, currency, booking_url in entries:
            if not date or flight is None:
                continue
            grouped.setdefault((origin, destination, date), []).append(
                (flight, currency, booking_url)
            )
        if not grouped:
            return
        with get_session() as session:
            now = datetime.now(timezone.utc)
            for (origin, destination, date), offers in grouped.items():
                session.query(FlightOfferSnapshot).filter(
                    FlightOfferSnapshot.origin == origin,
                    FlightOfferSnapshot.destination == destination,
                    FlightOfferSnapshot.date == date,
                ).delete(synchronize_session=False)
                for flight, currency, booking_url in offers:
                    serialized = _serialize_flight(flight)
                    airline = _airline_display_name(flight.legs[0].airline) if flight.legs else None
                    session.add(FlightOfferSnapshot(
                        origin=origin,
                        destination=destination,
                        date=date,
                        fetched_at=now,
                        price_twd=to_twd(serialized["price"], currency),
                        airline=airline,
                        duration=serialized["duration"],
                        stops=serialized["stops"],
                        legs_json=_json.dumps(serialized["legs"], ensure_ascii=False),
                        booking_url=booking_url or _search_results_url(origin, destination, date, None, currency),
                    ))
            session.commit()
    except Exception:
        pass


def _cached_tracked_offers(flight, limit):
    """Build drawer offers from exact snapshots, then fall back to price history."""
    with get_session() as session:
        outbound = (
            session.query(FlightOfferSnapshot)
            .filter(
                FlightOfferSnapshot.origin == flight.origin,
                FlightOfferSnapshot.destination == flight.destination,
                FlightOfferSnapshot.date == flight.date,
            )
            .order_by(FlightOfferSnapshot.price_twd.asc())
            .limit(limit)
            .all()
        )
        returns = []
        if flight.return_date:
            returns = (
                session.query(FlightOfferSnapshot)
                .filter(
                    FlightOfferSnapshot.origin == flight.destination,
                    FlightOfferSnapshot.destination == flight.origin,
                    FlightOfferSnapshot.date == flight.return_date,
                )
                .order_by(FlightOfferSnapshot.price_twd.asc())
                .limit(limit)
                .all()
            )

        def flight_payload(snapshot):
            return {
                "price": snapshot.price_twd,
                "duration": snapshot.duration,
                "stops": snapshot.stops,
                "legs": _json.loads(snapshot.legs_json or "[]"),
            }

        cached = []
        if outbound and (not flight.return_date or returns):
            pair_count = min(len(outbound), len(returns)) if flight.return_date else len(outbound)
            for index in range(pair_count):
                out = outbound[index]
                ret = returns[index] if flight.return_date else None
                cached.append({
                    "rank": index + 1,
                    "airline": out.airline,
                    "price": round((out.price_twd or 0) + ((ret.price_twd or 0) if ret else 0)),
                    "duration": (out.duration or 0) + ((ret.duration or 0) if ret else 0),
                    "stops": (out.stops or 0) + ((ret.stops or 0) if ret else 0),
                    "booking_url": _search_results_url(
                        flight.origin, flight.destination, flight.date,
                        flight.return_date, "TWD",
                    ),
                    "outbound": flight_payload(out),
                    "return": flight_payload(ret) if ret else None,
                    "cached": True,
                    "observed_at": out.fetched_at.isoformat() if out.fetched_at else None,
                })
            return cached

        history = (
            session.query(PriceHistory)
            .filter(PriceHistory.flight_id == flight.id, PriceHistory.best_price.isnot(None))
            .order_by(PriceHistory.timestamp.desc())
            .first()
        )
        if not history:
            return []
        return [{
            "rank": 1,
            "airline": history.airline,
            "price": to_twd(history.best_price, flight.currency or "TWD"),
            "duration": None,
            "stops": None,
            "booking_url": history.booking_url or _search_results_url(
                flight.origin, flight.destination, flight.date, flight.return_date, "TWD"
            ),
            "outbound": None,
            "return": None,
            "cached": True,
            "price_only": True,
            "observed_at": history.timestamp.isoformat() if history.timestamp else None,
        }]


def _booking_url(token):
    if not token:
        return None
    return f"{BOOKING_BASE_URL}{urllib.parse.quote(token, safe='')}"


def _search_results_url(origin: str, destination: str, date: str, return_date: str | None, currency: str | None):
    return build_google_flights_url(origin, destination, date, return_date, currency)


def _flight_link(
    origin: str,
    destination: str,
    date: str,
    return_date: str | None,
    currency: str | None,
    token: str | None = None,
):
    # Token-based booking links are often region/session-bound; always provide
    # a stable Google Flights search URL as the primary clickable link.
    _ = token
    return _search_results_url(origin, destination, date, return_date, currency)


def _observation_twd(row, fallback_currency: str) -> int | None:
    """TWD for one price row, preferring the rate frozen when it was captured.

    Converting historical rows at *today's* rate silently rewrites the past —
    a JPY fare observed in March would be re-priced every time the page loads.
    Rows written before provenance existed have no stored rate, so those fall
    back to converting now, which is what the app always did.
    """
    if row.price_twd is not None:
        return round(row.price_twd)
    return to_twd(row.best_price, row.currency or fallback_currency)


def _price_provenance(row, fallback_currency: str) -> dict:
    """Everything needed to judge one displayed price: where, when, how converted."""
    ts = row.timestamp
    if ts is not None and ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    age = int((datetime.now(timezone.utc) - ts).total_seconds()) if ts else None
    return {
        "raw_price": row.best_price,
        "raw_currency": row.currency or fallback_currency,
        "price_twd": _observation_twd(row, fallback_currency),
        "fx_rate": row.fx_rate,
        "fx_source": row.fx_source or ("live" if row.price_twd is not None else "converted_now"),
        "source": row.source or "legacy",
        "fetched_at": ts.isoformat() if ts else None,
        "age_seconds": age,
        "age_text": today_mod.humanize_age(age),
        "freshness": today_mod.price_state(age),
    }


def _serialize_tracked(
    flight,
    price_history=None,
    history_count: int | None = None,
    cheapest_raw: float | None = None,
    include_history_urls: bool = True,
    alert_rule: dict | None = None,
):
    rows = list(price_history) if price_history is not None else list(flight.price_history)
    cur = flight.currency or "USD"
    analysis = build_price_advice(flight.date, flight.target_price, rows)

    def valid_price(price):
        converted = to_twd(price, cur)
        return converted if converted is not None and converted > 0 else None

    history = [
        {
            "timestamp": h.timestamp.isoformat(),
            "best_price": _observation_twd(h, cur) or None,
            "airline": h.airline,
            "booking_url": (
                h.booking_url or _search_results_url(
                    flight.origin, flight.destination, flight.date, flight.return_date, "TWD"
                )
            ) if include_history_urls else None,
            "provenance": _price_provenance(h, cur),
            # 去程 / 回程 split for round trips (None for one-way and legacy rows).
            "legs": scan_ops.legs_from_row(h),
        }
        for h in rows
    ]
    valid_history = [h for h in history if h["best_price"] is not None]
    prices = [h["best_price"] for h in valid_history]
    total_history = history_count if history_count is not None else len(valid_history)
    cheapest = valid_price(cheapest_raw) if cheapest_raw is not None else (min(prices) if prices else None)
    current_price = dict(valid_history[-1]) if valid_history else None
    if current_price and not current_price.get("booking_url"):
        current_price["booking_url"] = _search_results_url(
            flight.origin, flight.destination, flight.date, flight.return_date, "TWD"
        )
    # The list endpoint passes rules in from one batched query; a single-flight
    # caller can let this fall back to its own lookup.
    rule = alert_rule or alerts.get_rule(flight.id)
    freshness = (
        current_price["provenance"]["freshness"] if current_price and current_price.get("provenance")
        else today_mod.price_state(None)
    )
    return {
        "id": flight.id,
        "origin": flight.origin,
        "destination": flight.destination,
        "date": flight.date,
        "return_date": flight.return_date,
        "cabin": flight.cabin,
        "stops": flight.stops,
        "target_price": flight.target_price,
        "currency": "TWD",
        "board": flight.board or "全年",
        "added_at": flight.added_at.isoformat(),
        "current_price": current_price,
        "cheapest_price": cheapest,
        "history": history,
        "history_count": total_history,
        "history_truncated": total_history > len(valid_history),
        "analysis": analysis,
        # Freshness of the figure on the card, so 即時 / 今日 / 快取 can be told
        # apart at a glance rather than all rendering as a bare number.
        "freshness": freshness,
        "alert_rule": rule,
        "alert_summary": alerts.describe(rule),
        "archived": alerts.is_archived(flight.date, rule),
    }


# ---------- AI 助理（chat agent） ----------
#
# Pipeline：前端聊天面板（ui/index.html）→ POST /api/chat →
# agent.run_chat()（gpt-4o-mini function-calling 迴圈）→ 下面的 _agent_* 工具。
# 工具全部包在現有 endpoint 邏輯之上，所以聊天加的追蹤和 UI 手動加的
# 走同一條路：同一張表、同一個每日查價排程、同一套 Telegram 通知。

try:
    from . import agent as chat_agent
    from . import tool_registry
    from . import (
        airlines, fx_track, holidays, itinerary_agent, itinerary_chat,
        itinerary_meals, itinerary_stays, leave, mcp_client, memory, signals,
        trip_bookings, trip_expenses, trips, watches,
    )
    from .scripts.env_config import env_int
except ImportError:
    import agent as chat_agent
    import tool_registry
    import airlines
    import fx_track
    import holidays
    import itinerary_agent
    import itinerary_chat
    import itinerary_meals
    import itinerary_stays
    import leave
    import mcp_client
    import memory
    import signals
    import trip_bookings
    import trip_expenses
    import trips
    import watches
    from env_config import env_int

from collections import deque


class ChatRequest(BaseModel):
    message: str
    # 舊版前端會帶 history；現在對話存 DB、伺服器端為準，這個欄位僅為相容而保留。
    history: list = []
    # 前端目前開啟的頁面與旅程情境（trip_id / trip_name / view / tab）
    context: Optional[dict] = None


class ChatSettingsRequest(BaseModel):
    """欄位為 None＝不動；空字串＝清除 UI 覆寫（回到 .env）。"""
    provider: Optional[str] = None
    model: Optional[str] = None
    api_key: Optional[str] = None
    base_url: Optional[str] = None


def _airport_brief(code: str) -> dict:
    return {"code": code, "name": airports.name(code), "country": airports.country_of(code)}


def _agent_resolve_holiday(name: str, year: int):
    result = holidays.resolve(name, int(year))
    if not result.get("found"):
        # 查不到完整範圍不算「錯誤」——如實回報「還沒公布」是正確答案，
        # 讓模型照原文轉達給使用者，而不是包成 error 讓它自己編。
        return {
            "ok": False, "name": result["name"], "year": result["year"],
            "fixed_date": result.get("fixed_date"),
            "reason": result["reason"],
        }
    url = result.pop("_source_url", None)
    result["ok"] = True
    if url:
        result["_refs"] = [{"label": f"{result['year']} 年官方行事曆公告", "url": url}]
    return result


def _agent_resolve_airports(query: str):
    query = (query or "").strip()
    if not query:
        return {"error": "query 不可為空"}
    # 完整範圍名稱（區域／國家／群組／IATA 代碼）優先
    try:
        codes = airports.resolve(query)
        if codes:
            return {
                "query": query,
                "scope": True,
                "matches": [_airport_brief(c) for c in codes[:30]],
            }
    except airports.UnknownScope:
        pass
    # 城市名等走模糊比對（中英文皆可）
    hits = airports.search(query, limit=10)
    if not hits:
        return {"error": f"找不到「{query}」對應的機場，請換個說法或直接給 IATA 代碼"}
    return {"query": query, "scope": False, "matches": hits}


def _legs_brief(legs: list) -> list[str]:
    return [
        "{}{} {} {}→{} {}".format(
            leg.get("airline_code") or "", leg.get("flight_number") or "",
            leg.get("departure_airport"), leg.get("departure_time"),
            leg.get("arrival_airport"), leg.get("arrival_time"),
        )
        for leg in legs or []
    ]


def _agent_search_flights(origin: str, destination: str, date: str,
                          return_date: str | None = None, cabin: str = "ECONOMY",
                          stops: str = "ANY", limit: int = 5):
    limit = max(1, min(int(limit or 5), 8))
    try:
        data = search_flights(SearchRequest(
            origin=origin, destination=destination, date=date,
            return_date=return_date, cabin=cabin, stops=stops, results=limit,
        ))
    except HTTPException as e:
        return {"error": str(e.detail)}

    cur = data.get("currency") or "TWD"
    options = []
    if data["mode"] == "round_trip":
        for out, ret in zip(data["outbound"], data["returns"]):
            options.append({
                "price_twd": to_twd(out.get("price"), cur),
                "price_is_roundtrip_total": True,
                "airline": airlines.zh(out["legs"][0]["airline"]) if out.get("legs") else None,
                "outbound": _legs_brief(out.get("legs")),
                "return": _legs_brief(ret.get("legs")),
                "stops": (out.get("stops") or 0) + (ret.get("stops") or 0),
                "booking_url": out.get("booking_url"),
            })
    else:
        for f in data["outbound"]:
            options.append({
                "price_twd": to_twd(f.get("price"), cur),
                "airline": airlines.zh(f["legs"][0]["airline"]) if f.get("legs") else None,
                "duration_min": f.get("duration"),
                "stops": f.get("stops"),
                "legs": _legs_brief(f.get("legs")),
                "booking_url": f.get("booking_url"),
            })
    if not options:
        return {"error": "查無航班（可能還沒開賣、日期太遠，或暫時被 Google 限流）"}
    options.sort(key=lambda o: o["price_twd"] if o["price_twd"] is not None else 10**9)
    refs = [
        {
            "label": "{} {}".format(
                o.get("airline") or "航班",
                f"NT${o['price_twd']:,}" if o.get("price_twd") else "",
            ).strip(),
            "url": o["booking_url"],
        }
        for o in options[:3] if o.get("booking_url")
    ]
    return {
        "route": f"{origin.upper()}→{destination.upper()}", "date": date,
        "return_date": return_date, "currency": "TWD", "options": options[:limit],
        "_refs": refs,
    }


def _agent_cheapest_dates(origin: str, destination: str, from_date: str,
                          to_date: str, trip_duration: int | None = None):
    from datetime import timedelta
    from fli.models import (
        Airport as FliAirport, DateSearchFilters, FlightSegment,
        PassengerInfo, SeatType, TripType,
    )
    from fli.search import SearchDates

    try:
        orig = FliAirport[origin.strip().upper()]
        dest = FliAirport[destination.strip().upper()]
    except KeyError as e:
        return {"error": f"未知機場代碼: {e}"}

    is_rt = trip_duration is not None
    segments = [FlightSegment(
        departure_airport=[[orig, 0]], arrival_airport=[[dest, 0]], travel_date=from_date,
    )]
    if is_rt:
        ret = (datetime.strptime(from_date, "%Y-%m-%d")
               + timedelta(days=int(trip_duration))).strftime("%Y-%m-%d")
        segments.append(FlightSegment(
            departure_airport=[[dest, 0]], arrival_airport=[[orig, 0]], travel_date=ret,
        ))
    filters = DateSearchFilters(
        trip_type=TripType.ROUND_TRIP if is_rt else TripType.ONE_WAY,
        passenger_info=PassengerInfo(adults=1),
        flight_segments=segments,
        seat_type=SeatType.ECONOMY,
        from_date=from_date, to_date=to_date,
        duration=int(trip_duration) if is_rt else None,
    )
    results = SearchDates().search(filters)
    if not results:
        return {"error": "區間內查無價格（可能還沒開賣或暫時被限流）"}
    results.sort(key=lambda r: r.price)

    out = []
    for r in results[:15]:
        if isinstance(r.date, tuple) and len(r.date) == 2:
            out.append({"depart": r.date[0].strftime("%Y-%m-%d"),
                        "return": r.date[1].strftime("%Y-%m-%d"),
                        "price": round(r.price)})
        else:
            d = r.date[0] if isinstance(r.date, tuple) else r.date
            out.append({"date": d.strftime("%Y-%m-%d"), "price": round(r.price)})
    refs = []
    for item in out[:3]:
        if "depart" in item:
            refs.append({
                "label": f"{item['depart']}→{item['return']} NT${item['price']:,}",
                "url": _search_results_url(origin.upper(), destination.upper(),
                                           item["depart"], item["return"], "TWD"),
            })
        else:
            refs.append({
                "label": f"{item['date']} NT${item['price']:,}",
                "url": _search_results_url(origin.upper(), destination.upper(),
                                           item["date"], None, "TWD"),
            })
    return {
        "route": f"{origin.upper()}→{destination.upper()}",
        "roundtrip_nights": trip_duration,
        "note": "價格由 Google 依台灣地區回報，一般即為 TWD",
        "cheapest_first": out,
        "_refs": refs,
    }


def _agent_track_flight(origin: str, destination: str, date: str,
                        return_date: str | None = None,
                        cabin: str = "ECONOMY", stops: str = "ANY",
                        target_price: float | None = None,
                        board: str = "AI助理"):
    try:
        tracked = track_flight(TrackRequest(
            origin=origin, destination=destination, date=date,
            return_date=return_date, cabin=cabin or "ECONOMY",
            stops=stops or "ANY", target_price=target_price,
            board=(board or "AI助理").strip() or "AI助理",
        ))
    except HTTPException as e:
        return {"error": str(e.detail)}
    cur = tracked.get("current_price") or {}
    return {
        "ok": True, "flight_id": tracked["id"], "board": tracked["board"],
        "current_price_twd": cur.get("best_price"),
        "target_price": tracked.get("target_price"),
        "_refs": [{
            "label": f"在 Google Flights 查看 {origin.upper()}→{destination.upper()}",
            "url": _search_results_url(origin.upper(), destination.upper(),
                                       date, return_date, "TWD"),
        }],
    }


def _agent_list_tracked(board: str | None = None):
    rows = list_flights(board)
    items = []
    for r in rows[:40]:
        cur = r.get("current_price") or {}
        items.append({
            "flight_id": r["id"],
            "route": f"{r['origin']}→{r['destination']}",
            "date": r["date"], "return_date": r.get("return_date"),
            "board": r.get("board"),
            "latest_price_twd": cur.get("best_price"),
            "cheapest_twd": r.get("cheapest_price"),
            "target_price": r.get("target_price"),
            "advice": (r.get("analysis") or {}).get("action"),
        })
    return {"count": len(rows), "shown": len(items), "flights": items}


def _agent_untrack_flight(flight_id: str):
    try:
        remove_flight(flight_id)
    except HTTPException as e:
        return {"error": str(e.detail)}
    return {"ok": True, "removed": flight_id}


def _agent_list_boards():
    return {"boards": list_flight_boards()}


def _agent_price_history(flight_id: str):
    try:
        data = get_flight_history(flight_id)
    except HTTPException as e:
        return {"error": str(e.detail)}
    valid = [h for h in data.get("history", []) if h.get("best_price")]
    points = [{"t": h["timestamp"][:10], "price_twd": h["best_price"]} for h in valid[-14:]]
    analysis = data.get("analysis") or {}
    last_url = next((h.get("booking_url") for h in reversed(valid) if h.get("booking_url")), None)
    return {
        "flight_id": flight_id,
        "points_recent": points,
        "history_count": data.get("history_count"),
        "cheapest_twd": data.get("cheapest_price"),
        "target_price": data.get("target_price"),
        "advice": {k: analysis.get(k) for k in ("action", "score", "confidence", "reasons")},
        "_refs": [{"label": "查看目前航班報價", "url": last_url}] if last_url else [],
    }



# ---------- Agent 工具：住宿 ----------
#
# 同一個原則：包在既有 endpoint 函式之上，不直接碰 DB。聊天加的住宿追蹤和 UI 手動
# 加的走同一張 stay_tracks、同一個 05:30 掃描、同一套日報 —— agent 只是多一個嘴巴。

def _agent_search_stays(city: str, checkin: str, checkout: str,
                        adults: int | None = None, area_id: str | None = None,
                        budget_nightly: float | None = None,
                        min_rating: float | None = None, limit: int = 3):
    try:
        payload = stay_api.stay_search(stay_api.StaySearchRequest(
            city=city, checkin=checkin, checkout=checkout, adults=adults,
            area_id=area_id, budget_nightly=budget_nightly,
            min_rating=min_rating,
            limit=max(1, min(limit or 3, 6)),
        ))
    except HTTPException as e:
        return {"error": e.detail if isinstance(e.detail, str) else _json.dumps(
            e.detail, ensure_ascii=False)}
    return _agent_stay_payload(payload)


def _agent_search_stay_by_name(query: str, city: str, checkin: str, checkout: str,
                               adults: int | None = None, limit: int = 3):
    """指名搜尋。與 search_stays 分開，因為使用者說的是兩件事。

    「京都有什麼好住的」要的是候選清單；「Kyostay Iroha 這幾天多少」要的是那一間，
    而且不該因為它 7.9 分或超過預設預算就在模型看不到的地方被排掉。
    """
    try:
        payload = stay_api.stay_search_by_name(stay_api.StayNameSearchRequest(
            query=query, city=city, checkin=checkin, checkout=checkout,
            adults=adults, limit=max(1, min(limit or 3, 6)),
        ))
    except HTTPException as e:
        return {"error": e.detail if isinstance(e.detail, str) else _json.dumps(
            e.detail, ensure_ascii=False)}
    out = _agent_stay_payload(payload)
    out["query"] = payload["query"]
    # 幾間名稱真的對上。0 代表「沒找到你說的那間」，模型該說的是這句，
    # 不是把來源塞回來的鄰近飯店當成使用者要的那間。
    out["name_matched"] = payload["matched"]
    return out


def _agent_stay_payload(payload: dict) -> dict:
    """搜尋結果 → 給模型看的形狀。城市搜尋與指名搜尋共用。"""
    band = payload.get("band") or {}
    results = []
    refs = []
    for entry in payload["results"]:
        prop, quote = entry["property"], entry["quote"]
        results.append({
            "property_id": prop["id"],
            "name": prop["name"],
            "area": prop.get("area_name"),
            "walk_min": prop.get("walk_min"),
            "stars": prop.get("stars"),
            "rating": prop.get("rating"),
            "reviews": prop.get("review_count"),
            "nightly_twd": quote.get("price_twd") or quote.get("price"),
            "total_twd": quote.get("total_twd"),
            "free_cancel_until": quote.get("free_cancel_until"),
            "breakfast": quote.get("breakfast"),
            "tax_included": quote.get("tax_included"),
            # Handed to the model verbatim so it repeats evidence rather than
            # inventing praise — the prompt forbids 「非常適合您」 and this is
            # what it says instead.
            "reasons": entry["reasons"],
            "is_demo": prop.get("is_demo"),
        })
        if prop.get("deep_link"):
            nightly = quote.get("price_twd") or quote.get("price") or 0
            refs.append({"label": f"🏨 {prop['name']} NT${nightly:,.0f}",
                         "url": prop["deep_link"]})

    return {
        "city": payload["city_name"],
        "checkin": payload["checkin"],
        "nights": payload["nights"],
        "adults": payload["adults"],
        "band": {"p25": band.get("p25"), "p50": band.get("p50"), "p75": band.get("p75"),
                 "samples": band.get("sample_count"), "usable": band.get("usable")},
        "results": results,
        "rejected_count": payload["rejected_count"],
        "rejected_reasons": payload["rejected_reasons"][:3],
        # Conditions the profile asked for that no configured source reports.
        # Surfaced so the model can say 「這個查不到」 instead of implying it checked.
        "unverifiable": payload["unverifiable"],
        "is_demo": bool(band.get("is_demo")),
        "_refs": refs[:3],
    }


def _agent_recommend_stays_for_itinerary(
        trip_id: str, budget_nightly: float | None = None,
        min_rating: float | None = None, limit: int = 3):
    """Pick the area from the saved itinerary, then search real stay results."""
    analysis = itinerary_stays.analyse(trip_id)
    if analysis.get("error"):
        return analysis
    result = _agent_search_stays(
        analysis["city_code"], analysis["checkin"], analysis["checkout"],
        adults=analysis.get("adults"),
        area_id=analysis["recommended_area"]["id"],
        budget_nightly=budget_nightly, min_rating=min_rating, limit=limit)
    if result.get("error"):
        return {"itinerary_basis": analysis, **result}
    return {
        "trip_id": trip_id,
        "recommended_area": analysis["recommended_area"],
        "alternative_areas": analysis["areas"][1:3],
        "evidence": analysis["evidence"],
        "confidence": analysis["confidence"],
        "rooms": analysis.get("rooms"),
        "stay_search": result,
    }


def _agent_track_stay(property_id: str, city: str, checkin: str, checkout: str,
                      adults: int | None = None, rooms: int | None = None,
                      target_nightly: float | None = None,
                      flight_id: str | None = None):
    try:
        payload = stay_api.create_stay_track(stay_api.StayTrackRequest(
            kind="property", city=city, checkin=checkin, checkout=checkout,
            adults=adults, rooms=rooms, property_id=property_id,
            target_nightly=target_nightly, flight_id=flight_id, board="AI助理",
        ))
    except HTTPException as e:
        return {"error": str(e.detail)}
    return {
        "stay_track_id": payload["id"],
        "city": payload["city_name"],
        "checkin": payload["checkin"],
        "checkout": payload["checkout"],
        "nights": payload["nights"],
        "created": payload.get("created"),
        "linked_flight": payload.get("flight_id"),
        "note": "已加入每日追蹤。訂了之後記得用 record_booking 記錄價格與免費取消期限，"
                "跌價時才算得出可以改訂省多少。",
    }


def _agent_record_booking(stay_track_id: str, booked_price: float,
                          currency: str | None = None,
                          free_cancel_until: str | None = None,
                          platform: str | None = None):
    try:
        payload = stay_api.record_stay_booking(stay_track_id, stay_api.StayBookingRequest(
            booked_price=booked_price, currency=currency,
            free_cancel_until=free_cancel_until, platform=platform,
        ))
    except HTTPException as e:
        return {"error": str(e.detail)}
    booking, advice = payload["booking"], payload["advice"] or {}
    return {
        "booked_price": booking["booked_price"],
        "currency": booking["currency"],
        "free_cancel_until": booking["free_cancel_until"],
        "action": advice.get("action"),
        "summary": advice.get("summary"),
        "note": None if booking["free_cancel_until"] else
        "沒有免費取消期限，之後不會有可改訂提醒 —— 如果其實可以免費取消，補一個日期給我。",
    }


def _agent_list_stays(flight_id: str | None = None):
    payload = stay_api.list_stay_tracks(flight_id=flight_id)
    rows = []
    for entry in payload["tracks"][:20]:
        track = entry["track"]
        advice = entry.get("advice") or {}
        latest = entry.get("latest") or {}
        rows.append({
            "stay_track_id": track["id"],
            "name": (entry.get("property") or {}).get("name") or track["city_name"],
            "city": track["city_name"],
            "checkin": track["checkin"],
            "checkout": track["checkout"],
            "nightly_twd": latest.get("price_twd") or latest.get("price"),
            "booked_price": (entry.get("booking") or {}).get("booked_price"),
            "action": advice.get("action"),
            "savings_twd": advice.get("savings_twd"),
            "free_cancel_until": advice.get("free_cancel_until"),
            "days_to_deadline": advice.get("days_to_deadline"),
        })
    return {"stays": rows, "total": payload["total"]}


def _agent_trip_cost(flight_id: str, adults: int | None = None):
    """機票（按人）＋住宿（按房×晚）。兩個乘數不同，這正是重點。

    `adults` 是**旅客人數** —— 機票的乘數。住宿的乘數是**房數**，預設每房兩人。
    這兩個數字一開始被寫成同一個，結果查 1 人時找不到任何價格帶：帶子是以
    每房 2 人抓回來的，`adults=1` 當然對不上。那不是查詢寫錯，是模型錯了——
    「幾個人飛」和「一間房住幾個人」本來就不是同一件事，硬用同一個欄位會在
    一個人旅行時整段住宿成本消失，而那正好是住宿佔比最高的情況。
    """
    import math
    with get_session() as session:
        flight = session.get(TrackedFlight, flight_id)
        if not flight:
            return {"error": f"找不到追蹤 {flight_id}"}
        route = {"origin": flight.origin, "destination": flight.destination,
                 "date": flight.date, "return_date": flight.return_date}
    try:
        history = get_flight_history(flight_id)
    except HTTPException as e:
        return {"error": str(e.detail)}
    valid = [h for h in history.get("history", []) if h.get("best_price")]
    airfare = valid[-1]["best_price"] if valid else None

    travellers = adults or settings.stay_adults()
    # Occupancy the bands were captured at — the lookup key, not the party size.
    occupancy = settings.stay_adults()
    rooms = max(settings.stay_rooms(), math.ceil(travellers / max(1, occupancy)))
    city = stay_api.cities.for_airport(route["destination"])
    nights = None
    stay_nightly = None
    stay_source = None
    if route["return_date"]:
        try:
            nights = stay_api.store.nights_between(route["date"], route["return_date"])
        except ValueError:
            nights = None

    if city and nights:
        for entry in stay_api.store.list_tracks(flight_id=flight_id):
            booking = stay_api.store.active_booking(entry["id"])
            if booking:
                stay_nightly = booking.get("booked_twd") or booking.get("booked_price")
                stay_source = "你訂的價格"
                break
            if entry.get("property_id"):
                latest = stay_api.store.latest_quote(entry["property_id"], entry["checkin"],
                                                     entry["nights"], entry["adults"])
                if latest:
                    stay_nightly = latest.get("price_twd") or latest.get("price")
                    stay_source = "釘選旅館的最新報價"
                    break
        if stay_nightly is None:
            band = stay_api.store.latest_band(city, route["date"], nights, occupancy)
            if band and band.get("usable"):
                stay_nightly = band.get("p50_twd") or band.get("p50")
                stay_source = f"{stay_api.cities.name(city)}同期中位價"

    flight_total = round(airfare * travellers) if airfare else None
    stay_total = round(stay_nightly * nights * rooms) if (stay_nightly and nights) else None
    total = (flight_total or 0) + (stay_total or 0) if (flight_total or stay_total) else None
    return {
        "flight_id": flight_id,
        "route": f"{route['origin']}→{route['destination']}",
        "dates": f"{route['date']} ~ {route['return_date']}" if route["return_date"] else route["date"],
        "travellers": travellers, "rooms": rooms, "occupancy": occupancy,
        "nights": nights,
        "airfare_per_person_twd": round(airfare) if airfare else None,
        "flight_total_twd": flight_total,
        "stay_nightly_twd": round(stay_nightly) if stay_nightly else None,
        "stay_total_twd": stay_total,
        "stay_source": stay_source,
        "total_twd": total,
        "stay_share_pct": round(stay_total / total * 100) if (stay_total and total) else None,
        "note": None if stay_total else
        "這趟還沒有住宿資料 —— 用 search_stays 找一間，或等 05:30 的住宿掃描跑過這個城市。",
    }


# ---------- Agent 工具：端到端旅遊全流程（提案 / 請假 / 旅程 / 訂位 / 行程 / 餐廳 / 記帳 / 清單 / 匯率） ----------

def _agent_get_deal_opportunities(country: str | None = None,
                                  max_price_twd: float | None = None,
                                  limit: int = 6):
    limit = max(1, min(int(limit or 6), 12))
    dash = watches.dashboard(country=country or None, trip_type="any")
    watch = (dash.get("watches") or [None])[0]
    cards = (watch.get("cards") if watch else []) or []
    seen = set()
    deals = []
    refs = []
    sorted_cards = sorted(
        cards,
        key=lambda c: (
            0 if c.get("special_low") else 1,
            -(c.get("discount_pct") or 0),
            c.get("price_twd") or 10**9,
        ),
    )
    for c in sorted_cards:
        dest = c.get("destination")
        price = c.get("price_twd")
        if not dest or price is None or dest in seen:
            continue
        if max_price_twd is not None and price > float(max_price_twd):
            continue
        seen.add(dest)
        deals.append({
            "origin": c.get("origin") or settings.home_origin(),
            "destination": dest,
            "destination_label": c.get("destination_label") or airports.name(dest),
            "country": c.get("country"),
            "date": c.get("date"),
            "return_date": c.get("return_date"),
            "price_twd": round(price),
            "discount_pct": round(c["discount_pct"]) if c.get("discount_pct") is not None else None,
            "saving_twd": round(c["saving_twd"]) if c.get("saving_twd") is not None else None,
            "special_low": bool(c.get("special_low")),
        })
        if c.get("booking_url") and len(refs) < 3:
            refs.append({
                "label": f"{c.get('destination_label') or dest} NT${round(price):,}",
                "url": c["booking_url"],
            })
        if len(deals) >= limit:
            break

    sig_rows = [
        {"kind": s.get("kind"), "title": s.get("title"), "why_now": s.get("why_now"), "trip_id": s.get("trip_id")}
        for s in (signals.collect() or [])[:5]
    ]
    return {
        "country_filter": country,
        "deals": deals,
        "urgent_signals": sig_rows,
        "_refs": refs,
    }


def _agent_optimize_leave_trip(from_date: str, to_date: str,
                               origin: str | None = None,
                               destination: str | None = None,
                               nights_min: int = 3, nights_max: int = 6,
                               max_leave: int = 3):
    result = leave.optimize(
        origin=(origin or settings.home_origin()).upper(),
        destination=destination.upper() if destination else None,
        from_date=from_date,
        to_date=to_date,
        nights_min=max(1, int(nights_min or 3)),
        nights_max=max(1, int(nights_max or 6)),
        max_leave=max(0, int(max_leave if max_leave is not None else 3)),
        limit_per_group=5,
    )
    groups = result.get("groups") or {}
    brief_groups = {}
    for k, items in groups.items():
        brief_groups[k] = [
            {
                "destination": it.get("dest"),
                "destination_label": it.get("dest_label"),
                "depart": it.get("depart"),
                "return": it.get("return"),
                "nights": it.get("nights"),
                "leave_days": it.get("leave_days"),
                "price_twd": it.get("price_twd"),
                "holidays": it.get("holidays"),
            }
            for it in (items or [])[:4]
        ]
    return {
        "origin": result.get("origin"),
        "window": f"{from_date} ~ {to_date}",
        "groups": brief_groups,
        "notes": result.get("notes"),
    }


def _agent_create_trip(destination: str, depart_date: str,
                       return_date: str | None = None,
                       origin: str | None = None,
                       name: str | None = None,
                       adults: int = 2, rooms: int = 1,
                       status: str = "planning",
                       booked_flight_twd: float | None = None,
                       airline: str | None = None,
                       pnr: str | None = None,
                       trip_type: str | None = None,
                       open_jaw_return_origin: str | None = None,
                       multi_city: list[dict[str, Any]] | None = None):
    orig = (origin or settings.home_origin()).strip().upper()
    dest = (destination or "").strip().upper()
    if len(dest) != 3:
        return {"error": f"目的地需要 3 碼機場代碼（收到 {dest}），請先呼叫 resolve_airports"}
    if return_date and return_date < depart_date:
        return {"error": "回程日期不可早於出發日期"}
    created = trips.create(
        orig, dest, depart_date, return_date,
        name=name,
        adults=max(1, int(adults or 2)),
        rooms=max(1, int(rooms or 1)),
        status=status if status in ("planning", "booked") else "planning",
        trip_type=trip_type or "roundtrip",
        open_jaw_return_origin=open_jaw_return_origin,
        multi_city=multi_city,
    )
    patch = {}
    if booked_flight_twd is not None:
        patch["booked_flight_twd"] = float(booked_flight_twd)
        patch["status"] = "booked"
    if airline:
        patch["airline"] = airline
    if pnr:
        patch["pnr"] = pnr
    if patch:
        created = trips.update(created["id"], **patch) or created
    return {
        "ok": True,
        "trip_id": created["id"],
        "name": created.get("name"),
        "route": f"{created['origin']}→{created['destination']}",
        "depart_date": created.get("depart_date"),
        "return_date": created.get("return_date"),
        "adults": created.get("adults"),
        "rooms": created.get("rooms"),
        "status": created.get("status"),
        "trip_type": created.get("trip_type"),
        "open_jaw_return_origin": created.get("open_jaw_return_origin"),
        "multi_city": created.get("multi_city"),
        "_navigate_trip_id": created["id"],
    }


def _agent_get_trip_overview(trip_id: str):
    data = trips.dashboard((trip_id or "").strip())
    if data is None:
        return {"error": "找不到這趟旅程，請先用 list_itineraries 取得 trip_id"}
    t = data["trip"]
    cov = data.get("stay_coverage") or {}
    ledger = data.get("ledger") or {}
    wx = data.get("weather") or {}
    return {
        "trip_id": t["id"],
        "name": t.get("name"),
        "route": f"{t['origin']}→{t['destination']}（{t.get('destination_label') or t['destination']}）",
        "dates": f"{t['depart_date']} ~ {t.get('return_date') or ''}",
        "nights": t.get("nights"),
        "adults": t.get("adults"),
        "rooms": t.get("rooms"),
        "status": t.get("status"),
        "phase": t.get("phase"),
        "countdown": t.get("countdown"),
        "flight": {
            "airline": t.get("airline_zh") or t.get("airline"),
            "pnr": t.get("pnr"),
            "outbound_dep": t.get("outbound_dep"),
            "outbound_arr": t.get("outbound_arr"),
            "inbound_dep": t.get("inbound_dep"),
            "inbound_arr": t.get("inbound_arr"),
            "booked_flight_twd": t.get("booked_flight_twd"),
        },
        "stay_coverage": cov,
        "stays": [
            {
                "id": s["id"], "name": s["name"],
                "checkin": s["checkin_date"], "checkout": s["checkout_date"],
                "price_twd": s.get("price_twd"), "free_cancel_until": s.get("free_cancel_until"),
            }
            for s in (data.get("stays") or [])
        ],
        "reservations": [
            {"id": r["id"], "title": r["title"], "kind": r.get("kind"), "start_at": r.get("start_at")}
            for r in (data.get("reservations") or [])
        ],
        "budget": {
            "spent_twd": ledger.get("total_twd", 0),
            "planned_twd": ledger.get("planned_twd"),
            "expense_count": ledger.get("count", 0),
        },
        "checklist_summary": data.get("checklist_summary"),
        "pending_checklist": [
            {"id": c["id"], "label": c["label"], "due_date": c.get("due_date"), "overdue": bool(c.get("overdue"))}
            for c in (data.get("checklist") or []) if not c.get("done")
        ][:15],
        "weather": {
            "available": bool(wx.get("available")),
            "temp_min": wx.get("temp_min"),
            "temp_max": wx.get("temp_max"),
            "rain_day_pct": wx.get("rain_day_pct"),
            "risks": [r.get("label") for r in (wx.get("risks") or [])],
        },
    }


def _agent_update_trip_booking(trip_id: str, **fields):
    clean = {k: v for k, v in fields.items() if v is not None}
    if not clean:
        return {"error": "沒有提供要更新的欄位"}
    updated = trips.update((trip_id or "").strip(), **clean)
    if updated is None:
        return {"error": "找不到這趟旅程"}
    return {
        "ok": True,
        "trip_id": updated["id"],
        "name": updated.get("name"),
        "status": updated.get("status"),
        "airline": updated.get("airline"),
        "pnr": updated.get("pnr"),
        "outbound_dep": updated.get("outbound_dep"),
        "inbound_dep": updated.get("inbound_dep"),
        "booked_flight_twd": updated.get("booked_flight_twd"),
    }


def _agent_add_trip_stay(trip_id: str, name: str, checkin_date: str, checkout_date: str,
                         price_twd: float | None = None, free_cancel_until: str | None = None,
                         platform: str | None = None, confirmation: str | None = None,
                         address: str | None = None, notes: str | None = None):
    res = trip_bookings.add_stay(
        (trip_id or "").strip(),
        name=name, checkin_date=checkin_date, checkout_date=checkout_date,
        price_twd=price_twd, free_cancel_until=free_cancel_until,
        platform=platform, confirmation=confirmation, address=address, notes=notes,
    )
    if res.get("error"):
        return {"error": res["error"]}
    cov = trip_bookings.coverage((trip_id or "").strip())
    return {"ok": True, "stay": res.get("stay") or res, "stay_coverage": cov}


def _agent_add_trip_reservation(trip_id: str, title: str, kind: str = "other",
                                start_at: str | None = None, location: str | None = None,
                                confirmation: str | None = None, price_twd: float | None = None,
                                notes: str | None = None):
    res = trip_bookings.add_reservation(
        (trip_id or "").strip(),
        title=title, kind=kind or "other", start_at=start_at,
        location=location, confirmation=confirmation,
        price_twd=price_twd, notes=notes,
    )
    if res.get("error"):
        return {"error": res["error"]}
    return {"ok": True, "reservation": res}


def _agent_generate_itinerary(trip_id: str, preferences: str = "",
                              pace: str = "normal", fill_meals: bool = True,
                              overwrite: bool = False):
    res = itinerary_agent.generate(
        (trip_id or "").strip(),
        preferences=preferences or "",
        pace=pace if pace in ("relaxed", "normal", "packed") else "normal",
        fill_meals=bool(fill_meals),
        overwrite=bool(overwrite),
    )
    if res.get("error"):
        return {"error": res["error"]}
    plan = res.get("plan") or {}
    days_brief = [
        {
            "day": d["day_index"],
            "date": d.get("date"),
            "stops": [it["name"] for it in d.get("items", [])[:6]],
        }
        for d in (plan.get("days") or [])
    ]
    return {
        "ok": True,
        "added": res.get("added"),
        "days": days_brief,
        "notes": res.get("notes"),
        "_navigate_trip_id": (trip_id or "").strip(),
    }


def _agent_find_trip_meals(trip_id: str, day_index: int | None = None,
                           slot: str | None = None, preferences: str = "",
                           limit: int = 3):
    res = itinerary_meals.options(
        (trip_id or "").strip(),
        day_index=int(day_index) if day_index is not None else None,
        slot=slot,
        limit=max(1, min(int(limit or 3), 5)),
        preferences=preferences or "",
    )
    if res.get("error"):
        return {"error": res["error"]}
    slots_out = []
    for s in (res.get("slots") or [])[:6]:
        slots_out.append({
            "day_index": s.get("day_index"),
            "slot": s.get("slot"),
            "area": (s.get("anchor") or {}).get("name"),
            "options": [
                {
                    "place_id": opt.get("place_id"),
                    "name": opt.get("name"),
                    "rating": opt.get("rating"),
                    "reviews": opt.get("review_count"),
                    "tabelog_score": (opt.get("tabelog") or {}).get("score"),
                    "price_level": opt.get("price_level"),
                }
                for opt in (s.get("options") or [])[:3]
            ],
        })
    return {"trip_id": trip_id, "meal_slots": slots_out, "note": res.get("note")}


def _agent_pick_trip_meal(trip_id: str, day_index: int, slot: str,
                          place_id: str | None = None, query: str | None = None):
    res = itinerary_meals.pick(
        (trip_id or "").strip(),
        int(day_index),
        slot,
        place_id=place_id,
        query=query,
        replace=True,
    )
    if res.get("error"):
        return {"error": res["error"]}
    return {"ok": True, "picked": res.get("item") or res}


def _agent_add_trip_expense(trip_id: str, title: str, amount: float,
                            currency: str = "TWD", category: str = "other",
                            spent_on: str | None = None, paid_by: str | None = None,
                            note: str | None = None):
    res = trip_expenses.add(
        (trip_id or "").strip(),
        title=title,
        amount=float(amount),
        currency=(currency or "TWD").upper(),
        category=category or "other",
        spent_on=spent_on,
        paid_by=paid_by,
        note=note,
    )
    if res.get("error"):
        return {"error": res["error"]}
    summary = trip_expenses.summary((trip_id or "").strip())
    return {
        "ok": True,
        "expense": res,
        "trip_total_twd": summary.get("total_twd"),
    }


def _agent_get_trip_budget(trip_id: str):
    tid = (trip_id or "").strip()
    if trips.get(tid) is None:
        return {"error": "找不到這趟旅程"}
    summary = trip_expenses.summary(tid, cost=trips.cost_now(tid))
    return {
        "trip_id": tid,
        "total_twd": summary.get("total_twd"),
        "planned_twd": summary.get("planned_twd"),
        "by_category": summary.get("by_category"),
        "travelers": summary.get("travelers"),
        "settlement": summary.get("settlement"),
        "recent_expenses": [
            {
                "id": e["id"], "title": e["title"], "amount": e["amount"],
                "currency": e["currency"], "amount_twd": e.get("amount_twd"),
                "category": e.get("category"), "spent_on": e.get("spent_on"),
            }
            for e in (summary.get("expenses") or [])[:15]
        ],
    }


def _agent_manage_trip_checklist(trip_id: str, action: str,
                                 label: str | None = None,
                                 item_id: int | None = None,
                                 due_date: str | None = None,
                                 detail: str | None = None):
    tid = (trip_id or "").strip()
    if trips.get(tid) is None:
        return {"error": "找不到這趟旅程"}
    act = (action or "").strip().lower()
    if act == "add":
        if not (label or "").strip():
            return {"error": "新增待辦必須提供 label"}
        item = trips.add_checklist_item(tid, label.strip(), due_date=due_date, detail=detail)
        return {"ok": True, "added": item}
    if act not in ("check", "uncheck", "delete"):
        return {"error": "action 只能是 add、check、uncheck 或 delete"}

    target_id = item_id
    matched_label = label
    if target_id is None:
        if not (label or "").strip():
            return {"error": "請提供 item_id 或待辦名稱關鍵字 label"}
        wanted = label.strip().casefold()
        items = trips.checklist(tid)
        hits = [c for c in items if wanted in (c.get("label") or "").casefold()]
        if not hits:
            return {"error": f"行前清單裡找不到包含「{label}」的項目"}
        target_id = hits[0]["id"]
        matched_label = hits[0]["label"]

    if act in ("check", "uncheck"):
        ok = trips.set_checklist_done(int(target_id), act == "check")
        if not ok:
            return {"error": f"找不到待辦項目 {target_id}"}
        return {"ok": True, "item_id": target_id, "label": matched_label, "done": act == "check"}
    ok = trips.delete_checklist_item(int(target_id))
    if not ok:
        return {"error": f"找不到待辦項目 {target_id}"}
    return {"ok": True, "deleted_id": target_id, "label": matched_label}


def _agent_list_fx_rates():
    items = fx_track.snapshot(window_days=365, series_days=30)
    out = []
    for it in items:
        a = it.get("analysis") or {}
        out.append({
            "pair": it.get("pair"),
            "base": it.get("base"),
            "quote": it.get("quote"),
            "current_rate": a.get("current"),
            "action": a.get("action"),
            "verdict": a.get("verdict"),
            "cheaper_than_pct": a.get("cheaper_than_pct"),
            "target_rate": it.get("target_rate"),
            "budget_amount": it.get("budget_amount"),
        })
    return {"home_currency": settings.currency(), "tracked": out}


def _agent_convert_currency(amount: float, base: str, quote: str | None = None):
    try:
        return fx_track.convert(float(amount), base.upper(), (quote or settings.currency()).upper())
    except Exception as e:
        return {"error": str(e)}


def _agent_track_currency(base: str, target_rate: float | None = None,
                          budget_amount: float | None = None):
    try:
        res = fx_track.add_tracked(
            base.upper(), settings.currency(),
            target_rate=target_rate, budget_amount=budget_amount,
            backfill_range="2y",
        )
        return {"ok": True, "tracked": res}
    except Exception as e:
        return {"error": str(e)}


tool_registry.register_impls({
    "resolve_holiday": _agent_resolve_holiday,
    "resolve_airports": _agent_resolve_airports,
    "search_flights": _agent_search_flights,
    "search_cheapest_dates": _agent_cheapest_dates,
    "track_flight": _agent_track_flight,
    "list_tracked": _agent_list_tracked,
    "untrack_flight": _agent_untrack_flight,
    "list_boards": _agent_list_boards,
    "get_price_history": _agent_price_history,
    "search_stays": _agent_search_stays,
    "search_stay_by_name": _agent_search_stay_by_name,
    "recommend_stays_for_itinerary": _agent_recommend_stays_for_itinerary,
    "track_stay": _agent_track_stay,
    "record_booking": _agent_record_booking,
    "list_stays": _agent_list_stays,
    "trip_cost": _agent_trip_cost,
    "list_itineraries": itinerary_chat.list_itineraries,
    "get_itinerary": itinerary_chat.get_itinerary,
    "edit_itinerary_item": itinerary_chat.edit_itinerary_item,
    "update_itinerary_day": itinerary_chat.update_itinerary_day,
    "add_itinerary_place": itinerary_chat.add_itinerary_place,
    "get_deal_opportunities": _agent_get_deal_opportunities,
    "optimize_leave_trip": _agent_optimize_leave_trip,
    "create_trip": _agent_create_trip,
    "get_trip_overview": _agent_get_trip_overview,
    "update_trip_booking": _agent_update_trip_booking,
    "add_trip_stay": _agent_add_trip_stay,
    "add_trip_reservation": _agent_add_trip_reservation,
    "generate_itinerary": _agent_generate_itinerary,
    "find_trip_meals": _agent_find_trip_meals,
    "pick_trip_meal": _agent_pick_trip_meal,
    "add_trip_expense": _agent_add_trip_expense,
    "get_trip_budget": _agent_get_trip_budget,
    "manage_trip_checklist": _agent_manage_trip_checklist,
    "list_fx_rates": _agent_list_fx_rates,
    "convert_currency": _agent_convert_currency,
    "track_currency": _agent_track_currency,
})
tool_registry.register_wave2_tools()

_AGENT_TOOL_IMPLS = tool_registry.TOOL_IMPLS

# 這個端點經由 gateway 掛上公網；滑動視窗限流擋住 API 額度被盜刷。
_chat_hits: deque = deque()

# LLM 的上下文只帶最近 N 則（完整紀錄仍都在 DB，只是不全部塞進 prompt）
_CHAT_CONTEXT_MESSAGES = 16

_CHAT_MODEL_SUGGESTIONS = ["gpt-4o-mini", "gpt-4o", "gpt-4.1-mini", "gpt-4.1"]


def _mask_key(key: str) -> Optional[str]:
    if not key:
        return None
    if len(key) <= 12:
        return "…" + key[-4:]
    return f"{key[:7]}…{key[-4:]}"


def _current_session() -> str:
    """目前的對話 thread id；「新對話」透過 POST /api/chat/session 換掉它。"""
    return get_setting("chat_session") or "default"


@app.get("/api/chat/settings")
def get_chat_settings():
    """聊天設定現況（含本機 CLI 與地端 LLM 偵測）。API key 只回遮罩，完整值不出伺服器。"""
    key = chat_agent.api_key_value()
    prov = chat_agent.provider_value()
    ready, ready_reason = chat_agent.provider_ready()
    detected = chat_agent.detect_providers()
    local_models = (detected.get("ollama", {}).get("models") or []) + (
        detected.get("lmstudio", {}).get("models") or []
    )
    suggestions = {
        "claude_cli": ["sonnet", "haiku", "opus"],
        "codex_cli": ["gpt-5.4", "o4-mini"],
        "local": local_models or ["qwen2.5:14b", "qwen2.5:7b", "llama3.1:8b", "gemma3:12b"],
        "openai": _CHAT_MODEL_SUGGESTIONS,
    }.get(prov, _CHAT_MODEL_SUGGESTIONS)
    return {
        "provider": prov,
        "provider_overridden": bool(get_setting("chat_provider")),
        "ready": ready,
        "ready_reason": ready_reason,
        "display_model": chat_agent.display_model_label(),
        "model": chat_agent.model_name(),
        "model_overridden": bool(get_setting("chat_model")),
        "api_key_set": bool(key),
        "api_key_masked": _mask_key(key),
        "api_key_overridden": bool(get_setting("chat_api_key")),
        "base_url": chat_agent.base_url_value(),
        "base_url_overridden": bool(get_setting("chat_base_url")),
        "model_suggestions": suggestions,
        "detected": detected,
        "session_id": _current_session(),
    }


@app.post("/api/chat/session")
def new_chat_session():
    """開一個全新的對話 thread：LLM 上下文歸零，舊訊息保留在歷史紀錄。"""
    sid = "s" + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    set_setting("chat_session", sid)
    return {"session_id": sid}


@app.put("/api/chat/settings")
def put_chat_settings(req: ChatSettingsRequest):
    if req.provider is not None:
        prov = req.provider.strip().lower()
        if prov and prov not in chat_agent.PROVIDERS:
            raise HTTPException(400, f"不支援的後端 provider：{prov}")
        set_setting("chat_provider", prov)
    if req.model is not None:
        set_setting("chat_model", req.model.strip())
    if req.base_url is not None:
        url = req.base_url.strip().rstrip("/")
        if url and not url.startswith(("http://", "https://")):
            raise HTTPException(400, "API 端點必須是 http(s) URL")
        set_setting("chat_base_url", url)
    if req.api_key is not None:
        key = req.api_key.strip()
        effective_prov = chat_agent.provider_value()
        effective_base = chat_agent.base_url_value()
        if key and effective_prov == "openai" and "api.openai.com" in effective_base and not key.startswith("sk-"):
            raise HTTPException(400, "OpenAI API key 格式看起來不對（應以 sk- 開頭）")
        set_setting("chat_api_key", key)
    return get_chat_settings()


@app.get("/api/chat/history")
def get_chat_log(limit: int = 100):
    """給前端開啟面板時還原對話（含動作膠囊）。"""
    limit = max(1, min(limit, 300))
    with get_session() as session:
        rows = (
            session.query(ChatMessage)
            .order_by(ChatMessage.id.desc())
            .limit(limit)
            .all()
        )
    rows.reverse()
    return [
        {
            "role": r.role,
            "content": r.content,
            "actions": _json.loads(r.actions_json) if r.actions_json else [],
            "ts": r.created_at.isoformat() if r.created_at else None,
            "session_id": r.session_id,
        }
        for r in rows
    ]


@app.delete("/api/chat/history")
def clear_chat_log():
    with get_session() as session:
        deleted = session.query(ChatMessage).delete(synchronize_session=False)
        session.commit()
    return {"ok": True, "deleted": deleted}


def _prepare_chat_turn(req: ChatRequest) -> tuple[str, str, list[dict]]:
    """Pre-stream / pre-run validation (400 empty, 429 rate-limit) and history load."""
    limit = env_int("FLIGHTCLAW_CHAT_HOURLY_LIMIT", 40)
    now = time.time()
    while _chat_hits and now - _chat_hits[0] > 3600:
        _chat_hits.popleft()
    if len(_chat_hits) >= limit:
        raise HTTPException(429, "AI 助理這小時的額度用完了，請稍後再試。")
    message = (req.message or "").strip()
    if not message:
        raise HTTPException(400, "message 不可為空")
    _chat_hits.append(now)

    # 上下文從 DB 讀（只讀當前 session），不再信任前端帶來的 history ——
    # 對話跨瀏覽器／裝置一致，「新對話」換 session id 就是全新上下文
    sid = _current_session()
    with get_session() as session:
        rows = (
            session.query(ChatMessage)
            .filter(ChatMessage.session_id == sid)
            .order_by(ChatMessage.id.desc())
            .limit(_CHAT_CONTEXT_MESSAGES)
            .all()
        )
    history = [{"role": r.role, "content": r.content} for r in reversed(rows)]
    return message, sid, history


def _persist_chat_turn(sid: str, message: str, result: dict) -> None:
    with get_session() as session:
        session.add(ChatMessage(role="user", content=message, session_id=sid))
        session.add(ChatMessage(
            role="assistant",
            content=result.get("reply") or "",
            actions_json=_json.dumps(result["actions"], ensure_ascii=False) if result.get("actions") else None,
            session_id=sid,
        ))
        session.commit()


@app.post("/api/chat")
def chat(req: ChatRequest):
    message, sid, history = _prepare_chat_turn(req)

    # 這一輪的 LLM 與工具花費全部算在「AI 助理」頭上，並記到這個 session。
    # 工具裡有些會自己打 Google（查地點、查車程），歸戶要跟著整輪走。
    try:
        with usage.attribute("chat", sid):
            result = chat_agent.run_chat(
                message, history, _AGENT_TOOL_IMPLS, context=req.context,
            )
    except chat_agent.AgentError as e:
        raise HTTPException(502, str(e))

    # 就算 LLM 中途失敗丟例外，也是在寫入之前 —— 不會留下沒有回覆的半截對話
    _persist_chat_turn(sid, message, result)
    result["session_id"] = sid
    return result


@app.post("/api/chat/stream")
async def chat_stream(req: ChatRequest):
    """SSE streaming chat endpoint (P0-8)."""
    message, sid, history = _prepare_chat_turn(req)
    loop = asyncio.get_running_loop()
    event_queue: asyncio.Queue = asyncio.Queue()
    sentinel = object()

    def _push(item: Any) -> None:
        try:
            loop.call_soon_threadsafe(event_queue.put_nowait, item)
        except RuntimeError:
            pass

    def _worker() -> None:
        try:
            with usage.attribute("chat", sid):
                for ev in chat_agent.stream_chat(
                    message, history, _AGENT_TOOL_IMPLS, context=req.context,
                ):
                    if ev.get("event") == "done":
                        data = dict(ev.get("data") or {})
                        _persist_chat_turn(sid, message, data)
                        data["session_id"] = sid
                        _push({"event": "done", "data": data})
                    else:
                        _push(ev)
        except Exception as exc:  # noqa: BLE001
            _push({"event": "error", "data": {"message": str(exc)}})
        finally:
            _push(sentinel)

    threading.Thread(target=_worker, name=f"chat-stream-{sid}", daemon=True).start()

    async def _sse_generator():
        while True:
            item = await event_queue.get()
            if item is sentinel:
                break
            ev_name = item.get("event") or "message"
            data_json = _json.dumps(item.get("data") or {}, ensure_ascii=False, default=str)
            yield f"event: {ev_name}\ndata: {data_json}\n\n"

    return StreamingResponse(
        _sse_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------- 3-Layer Persistent Memory (P0-10) ----------

class MemoryPutRequest(BaseModel):
    scope: str = "user"
    key: str
    value: Any
    trip_id: Optional[str] = None
    category: str = "preference"


@app.get("/api/memory")
def get_memory_bundle_route(trip_id: Optional[str] = None):
    return memory.get_memory_bundle(trip_id=trip_id)


@app.put("/api/memory")
def put_memory_route(req: MemoryPutRequest):
    scp = (req.scope or "user").strip().lower()
    clean_key = (req.key or "").strip()
    if not clean_key:
        raise HTTPException(400, "key 不可為空")
    if req.value is None or req.value == "":
        raise HTTPException(400, "value 不可為空")
    if scp == "user":
        item = memory.set_user_memory(
            clean_key, req.value, category=(req.category or "preference").strip() or "preference", source="user",
        )
        return {"ok": True, "scope": "user", "item": item}
    if scp == "trip":
        tid = (req.trip_id or "").strip()
        if not tid:
            raise HTTPException(400, "scope='trip' 時必須提供 trip_id")
        item = memory.set_trip_memory(tid, clean_key, req.value)
        return {"ok": True, "scope": "trip", "item": item}
    raise HTTPException(400, f"不支援的 scope：{req.scope}")


@app.delete("/api/memory/{scope}/{key}")
def delete_memory_route(scope: str, key: str, trip_id: Optional[str] = None):
    scp = (scope or "").strip().lower()
    clean_key = (key or "").strip()
    if scp == "user":
        deleted = memory.delete_user_memory(clean_key)
        return {"ok": True, "scope": "user", "key": clean_key, "deleted": deleted}
    if scp == "trip":
        tid = (trip_id or "").strip()
        if not tid:
            raise HTTPException(400, "scope='trip' 時必須提供 trip_id")
        deleted = memory.delete_trip_memory(tid, clean_key)
        return {"ok": True, "scope": "trip", "trip_id": tid, "key": clean_key, "deleted": deleted}
    raise HTTPException(400, f"不支援的 scope：{scope}")


# ---------- External MCP Client Bridge (P0-5) ----------

class McpServerPutRequest(BaseModel):
    transport: str = "stdio"
    target: str
    args: Optional[list[str]] = None
    env: Optional[dict[str, str]] = None
    env_json: Optional[Any] = None
    enabled: bool = True


@app.get("/api/mcp-servers")
def list_mcp_servers_route():
    return {"servers": mcp_client.list_servers_masked(include_disabled=True)}


@app.put("/api/mcp-servers/{name}")
def put_mcp_server_route(name: str, req: McpServerPutRequest):
    env_payload = req.env
    if env_payload is None and req.env_json is not None:
        if isinstance(req.env_json, dict):
            env_payload = {str(k): str(v) for k, v in req.env_json.items() if k is not None and v is not None}
        elif isinstance(req.env_json, str) and req.env_json.strip():
            try:
                parsed = _json.loads(req.env_json)
            except ValueError as exc:
                raise HTTPException(400, f"env_json 格式錯誤：{exc}")
            if not isinstance(parsed, dict):
                raise HTTPException(400, "env_json 必須為 JSON 物件")
            env_payload = {str(k): str(v) for k, v in parsed.items() if k is not None and v is not None}
    try:
        server = mcp_client.upsert_server(
            name,
            req.transport,
            req.target,
            args=req.args,
            env=env_payload,
            enabled=req.enabled,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "server": server}


@app.delete("/api/mcp-servers/{name}")
def delete_mcp_server_route(name: str):
    deleted = mcp_client.delete_server(name)
    if not deleted:
        raise HTTPException(404, f"找不到 MCP server：{name}")
    return {"ok": True, "name": name, "deleted": True}


@app.post("/api/mcp-servers/{name}/test")
def test_mcp_server_route(name: str):
    res = mcp_client.test_server_connection(name)
    if not res.get("ok") and str(res.get("error") or "").startswith("找不到"):
        raise HTTPException(404, res["error"])
    return res


# ---------- 今日機會 ----------

@app.get("/api/today")
def today_opportunities(limit: int = 3):
    """What is worth acting on today, and how much the numbers can be trusted.

    Stay cards ride in the same response rather than behind a second fetch:
    they outrank every fare signal (a free-cancellation deadline expires; a
    fare being 8% down does not), so the page cannot render its ordering
    correctly while still waiting for them.
    """
    payload = today_mod.opportunities(limit=max(1, min(limit, 20)))
    try:
        stay_cards = stay_api.opportunities.cards(limit=max(1, min(limit * 3, 20)))
    except Exception as exc:  # noqa: BLE001
        # A stay-side failure must not take down 今日機會 — the flight cards
        # are the page's original job and still answer without it.
        stay_cards = {"cards": [], "total": 0, "error": str(exc)}
    payload["stays"] = stay_cards
    return payload


# ---------- 每條追蹤的通知條件 ----------

@app.get("/api/flights/{flight_id:path}/alerts")
def get_flight_alerts(flight_id: str):
    with get_session() as session:
        flight = session.get(TrackedFlight, flight_id)
        if not flight:
            raise HTTPException(404, f"Flight {flight_id} not found")
        depart = flight.date
    rule = alerts.get_rule(flight_id)
    return {
        "rule": rule,
        "summary": alerts.describe(rule),
        "archived": alerts.is_archived(depart, rule),
        "sent_today": notify_sent_today(flight_id),
        "channel": _notification_channel(),
        "next_scan": _next_scan_hint(),
    }


@app.put("/api/flights/{flight_id:path}/alerts")
def put_flight_alerts(flight_id: str, req: AlertRuleRequest):
    with get_session() as session:
        if not session.get(TrackedFlight, flight_id):
            raise HTTPException(404, f"Flight {flight_id} not found")
    rule = alerts.set_rule(flight_id, **req.model_dump(exclude_none=True))
    return {"rule": rule, "summary": alerts.describe(rule)}


# ---------- 系統狀態 ----------

@app.get("/api/system/status")
def system_status_snapshot():
    return system_status.snapshot()


@app.get("/api/system/runs")
def system_runs(kind: Optional[str] = None, limit: int = 20):
    return {"runs": system_status.recent_runs(limit=limit, kind=kind)}


@app.post("/api/system/sources/{name}/reset")
def reset_source(name: str):
    """Lift a source's cooldown by hand — the 「立即重試」 button."""
    source_health.reset(name)
    return {"sources": source_health.all_sources()}


@app.post("/api/system/fx/refresh")
def refresh_fx():
    return fx.refresh(force=True)


# ---------- 備份與匯出 ----------

@app.get("/api/backup")
def backup_status():
    return {
        "status": backup.status(),
        "backups": backup.list_backups(),
        "restore_instructions": backup.RESTORE_INSTRUCTIONS,
    }


@app.post("/api/backup", status_code=201)
def create_backup_now():
    started = datetime.now(timezone.utc)
    try:
        result = backup.run_daily()
    except Exception as exc:
        system_status.record_run("backup", "failed", started, error=str(exc))
        raise HTTPException(500, f"備份失敗：{exc}")
    system_status.record_run(
        "backup", "ok", started, ok_count=1,
        meta={"name": result["created"]["name"], "size_bytes": result["created"]["size_bytes"]},
    )
    return result


@app.get("/api/backup/export.csv")
def export_csv():
    from fastapi.responses import Response

    stamp = datetime.now().strftime("%Y%m%d")
    return Response(
        content=backup.export_csv(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="flightclaw-{stamp}.csv"'},
    )


@app.get("/api/backup/export.json")
def export_json():
    from fastapi.responses import Response

    stamp = datetime.now().strftime("%Y%m%d")
    return Response(
        content=backup.export_json(),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="flightclaw-{stamp}.json"'},
    )


def notify_sent_today(flight_id: str) -> int:
    try:
        from . import notify as _notify
    except ImportError:
        import notify as _notify
    return _notify.sent_today(flight_id)


def _notification_channel() -> dict:
    try:
        from . import notify as _notify
    except ImportError:
        import notify as _notify
    health = _notify.health()
    return {
        "kind": "telegram",
        "configured": health["configured"],
        "healthy": health["healthy"],
        "label": "Telegram" if health["configured"] else "尚未設定 Telegram",
    }


def _next_scan_hint() -> dict:
    """When this route will next be refreshed — 「加入追蹤後要有明確回饋」.

    Reads the same schedule table the status page does, so the answer stays
    true if the schedule changes.
    """
    for entry in system_status.schedule_status():
        if entry["kind"] == "daily_check":
            return {
                "at": entry["at"],
                "next_run_at": entry["next_run_at"],
                "label": f"每天 {entry['at']} 自動更新",
            }
    return {"at": None, "next_run_at": None, "label": "尚未設定排程"}


# ---------- Stays ----------
#
# A router rather than another 400 lines here: a stay change should not be able
# to break the flight endpoints, and a syntax error should name its own feature.
app.include_router(stay_api.router)


# ---------- 行程規劃與旅程 ----------
#
# Same call as stays. These two carry the half of the product that starts
# where the fare stops: 請假最佳化、整趟成本、目的地推薦、訂票前檢查、
# 我的旅程。Importing them also registers their tables with the shared
# metadata, so init_db's create_all builds them on the next start.
app.include_router(routes_plan.router)
app.include_router(routes_trip.router)
app.include_router(routes_itinerary.router)
app.include_router(routes_shopping.router)

# ---------- 匯率追蹤 ----------
#
# 第三段花費。機票與住宿都已經有「觀測 → 分布 → 現在算便宜嗎」，換匯卻只有一個
# 當下的數字 —— 而它是出發前唯一一段可以單獨行動、不必跟任何人搶的成本。
app.include_router(routes_fx.router)
app.include_router(routes_usage.router)
app.include_router(routes_watches.router)


# ---------- Serve frontend ----------

app.mount("/ui", StaticFiles(directory=UI_DIR), name="ui")


@app.middleware("http")
async def _revalidate_static_assets(request, call_next):
    # StaticFiles 只給 ETag、不給 Cache-Control。瀏覽器直連時重新整理會驗證，
    # 但走 Cloudflare 的時候 .js / .css 沒有明確的 Cache-Control 就會被邊緣
    # 依副檔名快取幾小時 —— 使用者看到的還是改版前的抽屜，而且畫面上看不出
    # 任何異常。要求每次都回來驗證（有 ETag，未變動就是一個 304，便宜）。
    response = await call_next(request)
    if request.url.path.startswith("/ui/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


@app.get("/")
def serve_index():
    # **不要快取這一份 HTML。** 這一次真的踩到了：`itinerary-map.js` 的 script
    # 標籤是新加的，而使用者的分頁是加之前開的 —— 於是那個檔案永遠不會被載，
    # 地圖也永遠不會出現，而畫面上看不出任何異常。
    #
    # JS/CSS 本身走 StaticFiles 的 ETag，重新整理會各自驗證；真正會卡住的是入口
    # 這一份，因為它決定了「要載哪些檔案」。它只有幾十 KB，每次重新驗證的代價
    # 遠小於一次「功能沉默消失」。
    #
    # 而 JS/CSS 這一層也踩到了：瀏覽器對「只有 ETag、沒有 Cache-Control」的檔案會
    # 用啟發式快取（Last-Modified 越舊，快取越久），重新整理也不一定重抓，於是
    # 改完的抽屜在使用者那邊就是不出現。這裡把每個 ui/ 資產的 src/href 加上
    # 依檔案內容變動的 ?v=，檔案一改 URL 就變，舊快取直接失效。
    return HTMLResponse(_versioned_index(), headers={"Cache-Control": "no-cache, must-revalidate"})


_ASSET_RE = re.compile(r'((?:src|href)=")(ui/[^"?]+)(")')


def _ui_asset_version() -> str:
    newest = 0.0
    for root, _dirs, files in os.walk(UI_DIR):
        for name in files:
            if name.endswith((".js", ".css")):
                try:
                    newest = max(newest, os.path.getmtime(os.path.join(root, name)))
                except OSError:
                    pass
    return str(int(newest))


def _versioned_index() -> str:
    with open(os.path.join(UI_DIR, "index.html"), encoding="utf-8") as fh:
        html = fh.read()
    version = _ui_asset_version()
    return _ASSET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}?v={version}{m.group(3)}", html)


@app.get("/favicon.ico")
def serve_favicon():
    return FileResponse(os.path.join(UI_DIR, "favicon.svg"), media_type="image/svg+xml")


if __name__ == "__main__":
    import uvicorn

    # Loopback by default. None of these endpoints authenticate — anything that
    # can reach the port can read every tracked route and queue scans — so
    # binding 0.0.0.0 put the whole API on every network the laptop joined.
    # For access from elsewhere, put it behind Tailscale / Cloudflare Access /
    # a VPN rather than opening the port; FLIGHTCLAW_BIND exists for that.
    host = settings.bind_host()
    uvicorn.run("api:app", host=host, port=settings.bind_port(), reload=True)
