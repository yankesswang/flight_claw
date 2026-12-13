"""Live flight status adapter (P1-10): AeroDataBox & FlightAware Personal.

Deterministic rules:
- Caches results in `flight_status_cache` (`flight_key = f"{flight_number}:{flight_date}"`).
- Records every external call to `api_usage` via `usage.record()`.
- Fail-closed under `FLIGHTCLAW_TEST_MODE=1` unless `_fetch` / adapter functions are mocked.
- When `dep_delay_min >= 90` within 24h of departure for a trip, recomputes Day 1's
  arrival window preview via `itinerary_agent._flight_windows()` & `itinerary` and
  sends a deduplicated Telegram push via `notify.send()`.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

try:
    from . import itinerary, itinerary_agent, notify, trip_bookings, trips, usage
    from .database import FlightStatusCache, PriceHistory, get_session
    from .scripts.env_config import env_str
except ImportError:  # loaded via sys.path
    import itinerary
    import itinerary_agent
    import notify
    import trip_bookings
    import trips
    import usage
    from database import FlightStatusCache, PriceHistory, get_session
    from env_config import env_str

AERODATABOX_URL = "https://aerodatabox.p.rapidapi.com/flights/number/{flight_number}/{flight_date}"
FLIGHTAWARE_URL = "https://aeroapi.flightaware.com/aeroapi/flights/{flight_number}"
CACHE_TTL_SECONDS = 15 * 60
DELAY_THRESHOLD_MIN = 90
WINDOW_HOURS = 24


class FlightStatusBlocked(RuntimeError):
    """Raised when live flight status lookup is blocked in test mode."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _is_test_mode() -> bool:
    return (os.environ.get("FLIGHTCLAW_TEST_MODE") or "").strip() == "1"


def normalize_flight_number(flight_number: str) -> str:
    return re.sub(r"\s+", "", (flight_number or "").strip().upper())


def _parse_iso_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    s = str(value).strip().replace("Z", "+00:00")
    for fmt in (None, "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            if fmt is None:
                return datetime.fromisoformat(s)
            return datetime.strptime(s[:19], fmt)
        except ValueError:
            continue
    return None


def _shift_hhmm(value: str | None, delay_min: int) -> str | None:
    if not value:
        return None
    s = str(value).strip()
    dt = _parse_iso_dt(s)
    if dt is not None:
        shifted = dt + timedelta(minutes=delay_min)
        return shifted.strftime("%Y-%m-%d %H:%M")
    mins = itinerary_agent._hhmm_of(s)
    if mins is not None:
        return itinerary._to_hhmm(mins + delay_min)
    return s


# ---------- Provider Adapters ----------

def _fetch_aerodatabox(flight_number: str, flight_date: str) -> dict | None:
    if _is_test_mode():
        raise FlightStatusBlocked("blocked AeroDataBox call in test mode")
    key = env_str("AERODATABOX_API_KEY")
    if not key:
        return None
    url = AERODATABOX_URL.format(
        flight_number=urllib.parse.quote(flight_number),
        flight_date=urllib.parse.quote(flight_date),
    )
    req = urllib.request.Request(
        url,
        headers={
            "X-RapidAPI-Key": key,
            "X-RapidAPI-Host": env_str("AERODATABOX_HOST", "aerodatabox.p.rapidapi.com"),
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        usage.record("aerodatabox", "flight_status", subject=f"{flight_number}:{flight_date}", ok=False, error=str(exc)[:300])
        raise

    usage.record("aerodatabox", "flight_status", subject=f"{flight_number}:{flight_date}", ok=True)
    items = data if isinstance(data, list) else (data.get("flights") or [data] if isinstance(data, dict) else [])
    if not items or not isinstance(items[0], dict):
        return None
    f = items[0]
    dep = f.get("departure") or {}
    arr = f.get("arrival") or {}
    sched_dep = (dep.get("scheduledTime") or {}).get("local") or (dep.get("scheduledTime") or {}).get("utc")
    rev_dep = (dep.get("revisedTime") or dep.get("runwayTime") or {}).get("local") or (dep.get("revisedTime") or {}).get("utc")
    delay_min = dep.get("delay")
    if delay_min is None and sched_dep and rev_dep:
        d1, d2 = _parse_iso_dt(sched_dep), _parse_iso_dt(rev_dep)
        if d1 and d2:
            delay_min = max(0, int(round((d2 - d1).total_seconds() / 60)))
    return {
        "provider": "aerodatabox",
        "flight_number": flight_number,
        "flight_date": flight_date,
        "status": f.get("status") or "Unknown",
        "dep_delay_min": int(delay_min or 0),
        "terminal": dep.get("terminal") or arr.get("terminal"),
        "gate": dep.get("gate"),
        "scheduled_dep": sched_dep,
        "estimated_dep": rev_dep or sched_dep,
        "scheduled_arr": (arr.get("scheduledTime") or {}).get("local"),
        "estimated_arr": (arr.get("revisedTime") or arr.get("scheduledTime") or {}).get("local"),
        "raw": f,
    }


def _fetch_flightaware(flight_number: str, flight_date: str) -> dict | None:
    if _is_test_mode():
        raise FlightStatusBlocked("blocked FlightAware call in test mode")
    key = env_str("FLIGHTAWARE_API_KEY")
    if not key:
        return None
    params = urllib.parse.urlencode({
        "start": f"{flight_date}T00:00:00Z",
        "end": f"{flight_date}T23:59:59Z",
    })
    url = FLIGHTAWARE_URL.format(flight_number=urllib.parse.quote(flight_number)) + f"?{params}"
    req = urllib.request.Request(
        url,
        headers={"x-apikey": key, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        usage.record("flightaware", "flight_status", subject=f"{flight_number}:{flight_date}", ok=False, error=str(exc)[:300])
        raise

    usage.record("flightaware", "flight_status", subject=f"{flight_number}:{flight_date}", ok=True)
    flights = data.get("flights") or []
    if not flights or not isinstance(flights[0], dict):
        return None
    f = flights[0]
    delay_sec = f.get("departure_delay") or 0
    delay_min = max(0, int(round(float(delay_sec) / 60)))
    return {
        "provider": "flightaware",
        "flight_number": flight_number,
        "flight_date": flight_date,
        "status": f.get("status") or "Unknown",
        "dep_delay_min": delay_min,
        "terminal": f.get("terminal_origin") or f.get("terminal_destination"),
        "gate": f.get("gate_origin"),
        "scheduled_dep": f.get("scheduled_out") or f.get("scheduled_off"),
        "estimated_dep": f.get("estimated_out") or f.get("actual_out"),
        "scheduled_arr": f.get("scheduled_in") or f.get("scheduled_on"),
        "estimated_arr": f.get("estimated_in") or f.get("actual_in"),
        "raw": f,
    }


def _fetch(flight_number: str, flight_date: str, provider: str | None = None) -> dict | None:
    """Fetch live flight status using AeroDataBox (primary) or FlightAware Personal (fallback).

    Fail-closed under `FLIGHTCLAW_TEST_MODE=1` unless `_fetch` or an adapter is mocked.
    """
    if _is_test_mode() and provider is None:
        # Allow if either adapter was explicitly monkeypatched in a test
        adb_patched = _fetch_aerodatabox.__module__ != __name__ or getattr(_fetch_aerodatabox, "_is_mock", False)
        fa_patched = _fetch_flightaware.__module__ != __name__ or getattr(_fetch_flightaware, "_is_mock", False)
        if not adb_patched and not fa_patched:
            return None

    order = [provider] if provider in ("aerodatabox", "flightaware") else ["aerodatabox", "flightaware"]
    for p in order:
        try:
            if p == "aerodatabox":
                res = _fetch_aerodatabox(flight_number, flight_date)
                if res:
                    return res
            elif p == "flightaware":
                res = _fetch_flightaware(flight_number, flight_date)
                if res:
                    return res
        except FlightStatusBlocked:
            continue
        except Exception:
            continue
    return None


# ---------- Day 1 Delay Recompute & Notification ----------

def _within_24h(trip: dict, now: datetime | None = None) -> bool:
    ref = _aware(now) or _utcnow()
    dep_str = trip.get("outbound_dep") or trip.get("depart_date")
    dt = _parse_iso_dt(dep_str)
    if dt is None:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    delta_h = (dt - ref).total_seconds() / 3600.0
    return -6.0 <= delta_h <= WINDOW_HOURS


def _compute_day1_delay_preview(trip: dict, delay_min: int) -> dict | None:
    plan = itinerary.plan(trip["id"])
    if not plan or not plan.get("days"):
        return None
    day1 = plan["days"][0]
    old_window_start = day1.get("window_start") or "09:00"
    shifted_arr = _shift_hhmm(trip.get("outbound_arr"), delay_min)
    shifted_trip = {**trip, "outbound_arr": shifted_arr}
    # Reset day1 window_start to default so _flight_windows computes the shifted start cleanly
    probe_day = {**day1, "window_start": "09:00"}
    changes = itinerary_agent._flight_windows(shifted_trip, [probe_day])
    new_window_start = old_window_start
    why = f"班機延誤 {delay_min} 分鐘"
    for c in changes:
        if c.get("day_index") == day1["day_index"] and c.get("window_start"):
            new_window_start = c["window_start"]
            why = c.get("why") or why

    # Preview impacted items on Day 1 without mutating DB
    new_start_min = itinerary._to_min(new_window_start, 9 * 60)
    impacted = []
    for item in day1.get("items") or []:
        p_start = item.get("planned_start")
        if p_start and itinerary._to_min(p_start, 24 * 60) < new_start_min:
            impacted.append({
                "id": item["id"],
                "name": item["name"],
                "planned_start": p_start,
                "planned_end": item.get("planned_end"),
            })

    return {
        "day_index": day1["day_index"],
        "date": day1.get("date"),
        "delay_min": delay_min,
        "old_outbound_arr": trip.get("outbound_arr"),
        "estimated_outbound_arr": shifted_arr,
        "old_window_start": old_window_start,
        "new_window_start": new_window_start,
        "why": why,
        "impacted_items": impacted,
    }


def _cache_row_to_dict(row: FlightStatusCache) -> dict:
    try:
        payload = json.loads(row.payload_json) if row.payload_json else {}
    except (ValueError, TypeError):
        payload = {}
    return {
        "flight_key": row.flight_key,
        "flight_number": row.flight_number,
        "flight_date": row.flight_date,
        "status": row.status,
        "dep_delay_min": row.dep_delay_min or 0,
        "terminal": row.terminal,
        "gate": row.gate,
        "provider": payload.get("provider"),
        "scheduled_dep": payload.get("scheduled_dep"),
        "estimated_dep": payload.get("estimated_dep"),
        "scheduled_arr": payload.get("scheduled_arr"),
        "estimated_arr": payload.get("estimated_arr"),
        "fetched_at": _aware(row.fetched_at).isoformat() if row.fetched_at else None,
        "cached": True,
    }


def get_status(
    flight_number: str,
    flight_date: str,
    *,
    trip_id: str | None = None,
    provider: str | None = None,
    force: bool = False,
    notify_user: bool = True,
    now: datetime | None = None,
) -> dict:
    """Get live or cached flight status and compute Day 1 delay preview when delay >= 90 min."""
    fn = normalize_flight_number(flight_number)
    fdate = (flight_date or "").strip()[:10]
    if not fn or not fdate:
        return {"available": False, "error": "請提供航班代號與出發日期"}

    flight_key = f"{fn}:{fdate}"
    ref_now = _aware(now) or _utcnow()

    result: dict | None = None
    if not force:
        with get_session() as session:
            cached = session.get(FlightStatusCache, flight_key)
            if cached is not None:
                age = (ref_now - _aware(cached.fetched_at)).total_seconds()
                if age <= CACHE_TTL_SECONDS:
                    result = _cache_row_to_dict(cached)

    if result is None:
        fetched = _fetch(fn, fdate, provider=provider)
        if fetched:
            with get_session() as session:
                row = session.get(FlightStatusCache, flight_key)
                if row is None:
                    row = FlightStatusCache(
                        flight_key=flight_key,
                        flight_number=fn,
                        flight_date=fdate,
                    )
                    session.add(row)
                row.status = fetched.get("status")
                row.dep_delay_min = int(fetched.get("dep_delay_min") or 0)
                row.terminal = fetched.get("terminal")
                row.gate = fetched.get("gate")
                row.payload_json = json.dumps(fetched, ensure_ascii=False)
                row.fetched_at = ref_now
                session.commit()
            result = {
                "flight_key": flight_key,
                "flight_number": fn,
                "flight_date": fdate,
                "status": fetched.get("status"),
                "dep_delay_min": int(fetched.get("dep_delay_min") or 0),
                "terminal": fetched.get("terminal"),
                "gate": fetched.get("gate"),
                "provider": fetched.get("provider"),
                "scheduled_dep": fetched.get("scheduled_dep"),
                "estimated_dep": fetched.get("estimated_dep"),
                "scheduled_arr": fetched.get("scheduled_arr"),
                "estimated_arr": fetched.get("estimated_arr"),
                "fetched_at": ref_now.isoformat(),
                "cached": False,
            }
        else:
            # Fallback to stale cache if available
            with get_session() as session:
                cached = session.get(FlightStatusCache, flight_key)
                if cached is not None:
                    result = _cache_row_to_dict(cached)
                    result["stale"] = True

    if result is None:
        return {
            "available": False,
            "flight_key": flight_key,
            "flight_number": fn,
            "flight_date": fdate,
            "reason": "目前無法取得即時航班動態（未設定 AeroDataBox/FlightAware 金鑰或測試模式停用外部連線）",
        }

    result["available"] = True
    delay_min = int(result.get("dep_delay_min") or 0)
    result["significant_delay"] = delay_min >= DELAY_THRESHOLD_MIN

    if trip_id:
        trip = trips.get(trip_id)
        if trip and delay_min >= DELAY_THRESHOLD_MIN and _within_24h(trip, now=ref_now):
            preview = _compute_day1_delay_preview(trip, delay_min)
            result["day1_preview"] = preview
            if notify_user:
                dedup_subject = f"status:{flight_key}"
                if notify.sent_today(dedup_subject) == 0:
                    msg = (
                        f"✈️ <b>航班延誤提醒｜{fn}（{fdate}）</b>\n"
                        f"延誤約 {delay_min} 分鐘（狀態：{result.get('status')}）。\n"
                        + (
                            f"建議 Day 1 開始時間由 {preview['old_window_start']} 延後至 {preview['new_window_start']}。"
                            if preview else ""
                        )
                    )
                    ok, err = notify.send(msg)
                    notify.record(
                        dedup_subject,
                        tier=1,
                        tag="flight_delay",
                        price=float(delay_min),
                        delivered=ok,
                        error=err,
                        kind="flight_status",
                    )
                    result["notified"] = ok

    return result


def _infer_flight_number(trip: dict) -> str | None:
    """Best-effort flight number extraction from reservations, trip notes, or PriceHistory legs."""
    for res in trip_bookings.reservations(trip["id"]):
        if res.get("kind") == "flight":
            m = re.search(r"\b([A-Z]{2}\s*\d{2,4})\b", f"{res.get('title') or ''} {res.get('notes') or ''}", re.I)
            if m:
                return normalize_flight_number(m.group(1))
    m = re.search(r"\b([A-Z]{2}\s*\d{2,4})\b", trip.get("notes") or "", re.I)
    if m:
        return normalize_flight_number(m.group(1))
    if trip.get("flight_id"):
        with get_session() as session:
            ph = (
                session.query(PriceHistory)
                .filter(PriceHistory.flight_id == trip["flight_id"], PriceHistory.legs_json.isnot(None))
                .order_by(PriceHistory.timestamp.desc())
                .first()
            )
            if ph and ph.legs_json:
                try:
                    legs = json.loads(ph.legs_json)
                    for leg in ((legs.get("outbound") or {}).get("flights") or []):
                        if leg.get("flight_number"):
                            return normalize_flight_number(leg["flight_number"])
                except (ValueError, TypeError):
                    pass
    return None


def check_trip(
    trip_id: str,
    *,
    flight_number: str | None = None,
    flight_date: str | None = None,
    force: bool = False,
    notify_user: bool = True,
    now: datetime | None = None,
) -> dict:
    trip = trips.get(trip_id)
    if trip is None:
        return {"error": "找不到這趟旅程", "status": 404}
    fn = normalize_flight_number(flight_number) if flight_number else _infer_flight_number(trip)
    fdate = (flight_date or trip.get("depart_date") or "").strip()[:10]
    if not fn:
        return {
            "available": False,
            "trip_id": trip_id,
            "flight_date": fdate,
            "reason": "尚未填寫航班編號（例如 CI156、BR132），請先輸入班號再查詢動態。",
        }
    return get_status(
        fn,
        fdate,
        trip_id=trip_id,
        force=force,
        notify_user=notify_user,
        now=now,
    )


def check_upcoming(*, within_hours: int = 24, now: datetime | None = None) -> dict:
    """Check flights for booked trips departing within `within_hours`."""
    ref = _aware(now) or _utcnow()
    checked = []
    for trip in trips.listing(status="booked", include_past=False):
        if not _within_24h(trip, now=ref):
            continue
        fn = _infer_flight_number(trip)
        if not fn:
            continue
        res = get_status(fn, trip["depart_date"], trip_id=trip["id"], notify_user=True, now=ref)
        checked.append({"trip_id": trip["id"], "flight_number": fn, "status": res.get("status")})
    return {"checked": len(checked), "results": checked}


# ---------- Wave 2 TOOL_SPECS (registered in M3 tool_registry.py) ----------

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "schema": {
            "type": "function",
            "function": {
                "name": "get_flight_status",
                "description": "查詢指定航班編號與日期的即時起降狀態、延誤分鐘數、航廈與登機門；若延誤 >=90 分鐘會重算 Day 1 抵達時間窗預覽。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "flight_number": {"type": "string", "description": "航班代號，如 CI156、BR132"},
                        "flight_date": {"type": "string", "description": "航班日期 YYYY-MM-DD"},
                        "trip_id": {"type": "string", "description": "關聯旅程 ID（選填，用來重算 Day 1 時間窗）"},
                    },
                    "required": ["flight_number", "flight_date"],
                },
            },
        },
        "impl": get_status,
        "label": lambda a: f"✈️ 查詢航班動態 {a.get('flight_number', '')}",
        "mutating": False,
    }
]
