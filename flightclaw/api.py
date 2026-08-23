#!/usr/bin/env python3
"""FlightClaw REST API - run with: python3 api.py"""

import base64
import os
import sys
import time
import urllib.parse
import urllib.request
import json as _json
from datetime import datetime, timezone
from typing import Optional

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import RedirectResponse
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
    from .database import (
        ChatMessage, FlightOfferSnapshot, PriceHistory, ScanWindow, TrackedFlight,
        get_session, get_setting, init_db, set_setting,
    )
    from .advice import build_price_advice
    from .helpers import build_filters
    from .scripts.search_utils import cheapest_offer, offer_total, search_with_currency
except ImportError:
    import airports
    import settings
    from database import (
        ChatMessage, FlightOfferSnapshot, PriceHistory, ScanWindow, TrackedFlight,
        get_session, get_setting, init_db, set_setting,
    )
    from advice import build_price_advice
    from helpers import build_filters
    from search_utils import cheapest_offer, offer_total, search_with_currency

# ---------- Exchange rate cache ----------

_fx_cache: dict = {}
_fx_fetched_at: float = 0
_FX_TTL = 3600  # refresh every hour
_DEFAULT_TWD_RATES = {
    # Fallback rates where 1 foreign currency = X TWD.
    "TWD": 1.0,
    "USD": 32.0,
    "EUR": 35.0,
    "GBP": 41.0,
    "JPY": 0.21,
    "KRW": 0.024,
    "CNY": 4.4,
    "HKD": 4.1,
    "SGD": 23.6,
    "THB": 0.88,
}


def get_twd_rates() -> dict:
    """Return exchange rates where 1 foreign currency = X TWD."""
    global _fx_cache, _fx_fetched_at
    if _fx_cache and (time.time() - _fx_fetched_at) < _FX_TTL:
        return _fx_cache
    try:
        req = urllib.request.Request(
            "https://open.er-api.com/v6/latest/TWD",
            headers={"User-Agent": "flightclaw/1.0"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = _json.loads(resp.read())
        if data.get("result") == "success":
            # data["rates"] gives 1 TWD = X foreign → invert to 1 foreign = X TWD
            _fx_cache = {k: 1 / v for k, v in data["rates"].items() if v}
            _fx_fetched_at = time.time()
    except Exception:
        pass  # keep stale cache or fallback below
    if not _fx_cache:
        # Populate cache with defaults so subsequent calls don't retry the network.
        _fx_cache = dict(_DEFAULT_TWD_RATES)
        _fx_fetched_at = time.time()
    return _fx_cache


def to_twd(price: float | None, currency: str) -> int | None:
    if price is None:
        return None
    currency = (currency or "TWD").upper()
    if currency == "TWD" or (currency == "KRW" and price < 100000):
        return round(price)
    rates = get_twd_rates()
    rate = rates.get(currency)
    if not rate:
        return round(price)  # fallback: no conversion
    return round(price * rate)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    get_twd_rates()  # warm up cache
    yield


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
        return [
            _serialize_tracked(
                flight,
                price_history=history_by_flight[flight.id],
                history_count=aggregate_by_flight.get(flight.id, {}).get("count", 0),
                cheapest_raw=aggregate_by_flight.get(flight.id, {}).get("minimum"),
                include_history_urls=False,
            )
            for flight in flights
        ]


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

        try:
            filters = build_filters(origin, destination, req.date, req.return_date, req.cabin, req.stops)
        except KeyError as e:
            raise HTTPException(400, f"Unknown airport code: {e}")

        results, currency = search_with_currency(filters, top_n=1, interactive=True)

        now = datetime.now(timezone.utc)
        best_price = None
        airline = None
        booking_url = None

        if results:
            result, token = results[0]
            best_price, airline = _extract_price_and_airline(result)
            if _valid_price(best_price):
                booking_url = _flight_link(origin, destination, req.date, req.return_date, currency, token)
            else:
                best_price = None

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
            session.add(PriceHistory(
                flight_id=route_id,
                timestamp=now,
                best_price=best_price,
                airline=airline,
                booking_url=booking_url,
            ))
        session.commit()
        session.refresh(tracked)
        return _serialize_tracked(tracked)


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


@app.post("/api/flights/check")
def check_prices():
    with get_session() as session:
        flights = session.query(TrackedFlight).all()
        if not flights:
            return {"results": []}

        now = datetime.now(timezone.utc)
        output = []

        for flight in flights:
            try:
                filters = build_filters(
                    flight.origin, flight.destination, flight.date,
                    flight.return_date, flight.cabin, flight.stops,
                )
                results, currency = search_with_currency(filters, top_n=1, interactive=True)
            except Exception as e:
                output.append({"id": flight.id, "error": str(e)})
                continue

            if not results:
                output.append({"id": flight.id, "error": "No results found"})
                continue

            result, token = cheapest_offer(results)
            if result is None:
                output.append({"id": flight.id, "error": "Invalid price returned"})
                continue
            price, airline = _extract_price_and_airline(result)
            if not _valid_price(price):
                output.append({"id": flight.id, "error": "Invalid price returned"})
                continue
            booking_url = _flight_link(
                flight.origin,
                flight.destination,
                flight.date,
                flight.return_date,
                currency,
                token,
            )
            # Only one-way results go into the exact-offer cache; a round-trip leg
            # has no standalone fare to store under its own date.
            if not isinstance(result, tuple):
                _store_exact_offer_snapshots([
                    (flight.origin, flight.destination, flight.date, result, currency, booking_url),
                ])

            flight.price_history.append(
                PriceHistory(
                    flight_id=flight.id,
                    timestamp=now,
                    best_price=price,
                    airline=airline,
                    booking_url=booking_url,
                )
            )
            flight.currency = currency
            advice = build_price_advice(flight.date, flight.target_price, flight.price_history, now=now)
            output.append(
                {
                    "id": flight.id,
                    "price": price,
                    "currency": currency,
                    "airline": airline,
                    "booking_url": booking_url,
                    "action": advice["action"],
                    "score": advice["score"],
                }
            )

        session.commit()
        return {"results": output}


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
    from fli.models import Airport, FlightSearchFilters, FlightSegment, MaxStops, PassengerInfo, SeatType, TripType

    try:
        segments = [FlightSegment(
            departure_airport=[[Airport[origin.upper()], 0]],
            arrival_airport=[[Airport[dest.upper()], 0]],
            travel_date=date,
        )]
        trip_type = TripType.ONE_WAY
        if return_date:
            segments.append(FlightSegment(
                departure_airport=[[Airport[dest.upper()], 0]],
                arrival_airport=[[Airport[origin.upper()], 0]],
                travel_date=return_date,
            ))
            trip_type = TripType.ROUND_TRIP

        filters = FlightSearchFilters(
            trip_type=trip_type,
            passenger_info=PassengerInfo(adults=1),
            flight_segments=segments,
            seat_type=SeatType.ECONOMY,
            stops=MaxStops.ANY,
        )
        encoded = filters.encode()
        raw = urllib.parse.unquote(encoded).encode("latin-1")
        tfs = base64.urlsafe_b64encode(raw).decode()
        url = f"https://www.google.com/travel/flights/search?tfs={tfs}&hl=zh-TW&curr=TWD"
    except KeyError as e:
        raise HTTPException(400, f"Unknown airport: {e}")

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
    """2026/2027 台灣國定假日連假一覽，供主頁「行事曆」分頁使用。

    資料來自 holidays.py（行政院人事行政總處官方公告，見 DESIGN-chat-agent.md）——
    跟聊天助理的 resolve_holiday 工具讀同一份表，網頁上看到的和 AI 答的保證一致。
    """
    from datetime import timedelta
    today = (datetime.now(timezone.utc) + timedelta(hours=8)).date().isoformat()
    entries = holidays.all_entries()
    for e in entries:
        e["is_past"] = e["range_end"] < today
    return {"today": today, "holidays": entries}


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

    # deduplicate (same dest/depart/return) then cap per destination
    seen = set()
    per_dest: dict = {d: [] for d in dest_filter}
    per_dest_limit = max(1, top // len(dest_filter))
    for c in combos:
        k = (c["dest"], c["depart"], c["return"])
        if k in seen:
            continue
        seen.add(k)
        bucket = per_dest.get(c["dest"])
        if bucket is not None and len(bucket) < per_dest_limit:
            bucket.append(c)

    # interleave: round-robin across destinations by price rank
    buckets = [v for v in per_dest.values() if v]
    unique = []
    i = 0
    while any(i < len(b) for b in buckets):
        for b in buckets:
            if i < len(b):
                unique.append(b[i])
        i += 1
    unique.sort(key=lambda x: x["total_twd"])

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
    top_deals = unique[:top]

    def _attach_urls(items):
        for c in items:
            if "booking_url" in c:
                continue
            c["out_url"] = _search_results_url(home, c["dest"], c["depart"], None, money)
            c["return_url"] = _search_results_url(c["dest"], home, c["return"], None, money)
            c["booking_url"] = _search_results_url(home, c["dest"], c["depart"], c["return"], money)

    _attach_urls(top_deals)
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
    cur = (currency or "TWD").upper()
    if return_date:
        flt = f"{origin}.{destination}.{date}*{destination}.{origin}.{return_date}"
    else:
        flt = f"{origin}.{destination}.{date}"
    return f"https://www.google.com/travel/flights?hl=zh-TW&curr={urllib.parse.quote(cur, safe='')}#flt={flt}"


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


def _serialize_tracked(
    flight,
    price_history=None,
    history_count: int | None = None,
    cheapest_raw: float | None = None,
    include_history_urls: bool = True,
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
            "best_price": valid_price(h.best_price),
            "airline": h.airline,
            "booking_url": (
                h.booking_url or _search_results_url(
                    flight.origin, flight.destination, flight.date, flight.return_date, "TWD"
                )
            ) if include_history_urls else None,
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
    }


# ---------- AI 助理（chat agent） ----------
#
# Pipeline：前端聊天面板（ui/index.html）→ POST /api/chat →
# agent.run_chat()（gpt-4o-mini function-calling 迴圈）→ 下面的 _agent_* 工具。
# 工具全部包在現有 endpoint 邏輯之上，所以聊天加的追蹤和 UI 手動加的
# 走同一條路：同一張表、同一個每日查價排程、同一套 Telegram 通知。

try:
    from . import agent as chat_agent
    from . import airlines, holidays
    from .scripts.env_config import env_int
except ImportError:
    import agent as chat_agent
    import airlines
    import holidays
    from env_config import env_int

from collections import deque


class ChatRequest(BaseModel):
    message: str
    # 舊版前端會帶 history；現在對話存 DB、伺服器端為準，這個欄位僅為相容而保留。
    history: list = []


class ChatSettingsRequest(BaseModel):
    """欄位為 None＝不動；空字串＝清除 UI 覆寫（回到 .env）。"""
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
                        target_price: float | None = None,
                        board: str = "AI助理"):
    try:
        tracked = track_flight(TrackRequest(
            origin=origin, destination=destination, date=date,
            return_date=return_date, target_price=target_price,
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


_AGENT_TOOL_IMPLS = {
    "resolve_holiday": _agent_resolve_holiday,
    "resolve_airports": _agent_resolve_airports,
    "search_flights": _agent_search_flights,
    "search_cheapest_dates": _agent_cheapest_dates,
    "track_flight": _agent_track_flight,
    "list_tracked": _agent_list_tracked,
    "untrack_flight": _agent_untrack_flight,
    "list_boards": _agent_list_boards,
    "get_price_history": _agent_price_history,
}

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
    """聊天設定現況。API key 只回遮罩，完整值不出伺服器。"""
    key = chat_agent.api_key_value()
    return {
        "model": chat_agent.model_name(),
        "model_overridden": bool(get_setting("chat_model")),
        "api_key_set": bool(key),
        "api_key_masked": _mask_key(key),
        "api_key_overridden": bool(get_setting("chat_api_key")),
        "base_url": chat_agent.base_url_value(),
        "base_url_overridden": bool(get_setting("chat_base_url")),
        "model_suggestions": _CHAT_MODEL_SUGGESTIONS,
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
    if req.model is not None:
        set_setting("chat_model", req.model.strip())
    if req.api_key is not None:
        key = req.api_key.strip()
        if key and not key.startswith("sk-"):
            raise HTTPException(400, "API key 格式看起來不對（應以 sk- 開頭）")
        set_setting("chat_api_key", key)
    if req.base_url is not None:
        url = req.base_url.strip().rstrip("/")
        if url and not url.startswith(("http://", "https://")):
            raise HTTPException(400, "API 端點必須是 http(s) URL")
        set_setting("chat_base_url", url)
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


@app.post("/api/chat")
def chat(req: ChatRequest):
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

    try:
        result = chat_agent.run_chat(message, history, _AGENT_TOOL_IMPLS)
    except chat_agent.AgentError as e:
        raise HTTPException(502, str(e))

    # 就算 LLM 中途失敗丟例外，也是在寫入之前 —— 不會留下沒有回覆的半截對話
    with get_session() as session:
        session.add(ChatMessage(role="user", content=message, session_id=sid))
        session.add(ChatMessage(
            role="assistant",
            content=result["reply"],
            actions_json=_json.dumps(result["actions"], ensure_ascii=False) if result.get("actions") else None,
            session_id=sid,
        ))
        session.commit()
    result["session_id"] = sid
    return result


# ---------- Serve frontend ----------

app.mount("/ui", StaticFiles(directory=UI_DIR), name="ui")


@app.get("/")
def serve_index():
    return FileResponse(os.path.join(UI_DIR, "index.html"))


@app.get("/favicon.ico")
def serve_favicon():
    return FileResponse(os.path.join(UI_DIR, "favicon.svg"), media_type="image/svg+xml")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("api:app", host="0.0.0.0", port=543, reload=True)
