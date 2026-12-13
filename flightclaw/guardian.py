"""Proactive Travel Guardian (P1-7): rain backup & refundable stay rebook alerts.

Checks upcoming trips deterministically against:
1. Open-Meteo 16-day forecast (`climate.forecast_16d`) for heavy rain on scheduled days.
2. `stays.opportunities` & `stay_tracks` / `trip_stays` for >=15% cheaper refundable stays.

Persists deduplicated rows in `proactive_suggestions` (`(trip_id, dedup_key)` unique index)
and sends Telegram alerts via `notify.send` only once per newly created suggestion.
Applying a rain backup checkpoints the itinerary via `itinerary_versions.checkpoint()`.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy.exc import IntegrityError

try:
    from . import (
        cities, climate, itinerary, itinerary_versions, notify, trip_bookings, trips,
    )
    from .database import (
        StayBooking, StayProperty, StayPropertyQuote, StayTrack, get_session,
    )
    from .stays import opportunities as stay_opportunities
    from .stays import store as stay_store
    from .trip_models import ProactiveSuggestion, Trip, TripStay
except ImportError:  # loaded via sys.path
    import cities
    import climate
    import itinerary
    import itinerary_versions
    import notify
    import trip_bookings
    import trips
    from database import (
        StayBooking, StayProperty, StayPropertyQuote, StayTrack, get_session,
    )
    from stays import opportunities as stay_opportunities
    from stays import store as stay_store
    from trip_models import ProactiveSuggestion, Trip, TripStay

REBOOK_MIN_DISCOUNT_PCT = 15.0

_INDOOR_KEYWORDS = (
    "museum", "gallery", "aquarium", "mall", "department", "market", "cafe",
    "ramen", "restaurant", "temple", "shrine", "tower", "station", "arcade",
    "美術館", "博物館", "水族館", "百貨", "商場", "購物中心", "市場", "咖啡", "拉麵",
    "室內", "地下街", "展覽", "溫泉",
)
_OUTDOOR_KEYWORDS = (
    "park", "garden", "mountain", "trail", "beach", "river", "bridge", "zoo",
    "castle", "observation", "公園", "庭園", "步道", "海灘", "夜景", "動物園",
    "展望台", "戶外", "嵐山", "竹林", "纜車",
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _is_indoor_item(item: dict) -> bool:
    kind = (item.get("kind") or "").lower()
    text = f"{item.get('name') or ''} {item.get('primary_type') or ''} {item.get('note') or ''}".lower()
    if any(k in text for k in _INDOOR_KEYWORDS):
        return True
    if kind in ("food", "shop", "rest"):
        return True
    return False


def _is_outdoor_item(item: dict) -> bool:
    kind = (item.get("kind") or "").lower()
    text = f"{item.get('name') or ''} {item.get('primary_type') or ''} {item.get('note') or ''}".lower()
    if any(k in text for k in _OUTDOOR_KEYWORDS):
        return True
    if _is_indoor_item(item):
        return False
    return kind in ("sight", "activity")


def _serialize_suggestion(row: ProactiveSuggestion) -> dict:
    try:
        detail = json.loads(row.detail_json) if row.detail_json else {}
    except (ValueError, TypeError):
        detail = {}
    return {
        "id": row.id,
        "trip_id": row.trip_id,
        "kind": row.kind,
        "dedup_key": row.dedup_key,
        "title": row.title,
        "detail": detail,
        "status": row.status,
        "created_at": _aware(row.created_at).isoformat() if row.created_at else None,
        "acted_at": _aware(row.acted_at).isoformat() if row.acted_at else None,
    }


def _upsert_suggestion(
    trip_id: str,
    *,
    kind: str,
    dedup_key: str,
    title: str,
    detail: dict,
) -> tuple[dict, bool]:
    """Insert suggestion if `(trip_id, dedup_key)` does not exist; returns `(serialized, is_new)`."""
    now = _utcnow()
    with get_session() as session:
        existing = (
            session.query(ProactiveSuggestion)
            .filter(
                ProactiveSuggestion.trip_id == trip_id,
                ProactiveSuggestion.dedup_key == dedup_key,
            )
            .one_or_none()
        )
        if existing is not None:
            return _serialize_suggestion(existing), False
        row = ProactiveSuggestion(
            trip_id=trip_id,
            kind=kind,
            dedup_key=dedup_key,
            title=title,
            detail_json=json.dumps(detail, ensure_ascii=False),
            status="pending",
            created_at=now,
        )
        session.add(row)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            existing = (
                session.query(ProactiveSuggestion)
                .filter(
                    ProactiveSuggestion.trip_id == trip_id,
                    ProactiveSuggestion.dedup_key == dedup_key,
                )
                .one_or_none()
            )
            if existing is not None:
                return _serialize_suggestion(existing), False
            raise
        session.refresh(row)
        return _serialize_suggestion(row), True


def _trip_coords(trip: dict, plan: dict | None) -> tuple[float, float] | None:
    for day in (plan or {}).get("days") or []:
        anchor = day.get("anchor") or {}
        if anchor.get("lat") is not None and anchor.get("lon") is not None:
            return float(anchor["lat"]), float(anchor["lon"])
        for item in day.get("items") or []:
            if item.get("lat") is not None and item.get("lon") is not None:
                return float(item["lat"]), float(item["lon"])
    for code in (trip.get("city_code"), trip.get("destination")):
        if code:
            coords = cities.coords_of(code)
            if coords:
                return coords
    return None


def _check_rain_backup(trip: dict, plan: dict | None) -> list[dict]:
    coords = _trip_coords(trip, plan)
    if not coords:
        return []
    fc = climate.forecast_16d(
        coords[0],
        coords[1],
        start_date=trip.get("depart_date"),
        end_date=trip.get("return_date") or trip.get("depart_date"),
    )
    if not fc.get("available") or not fc.get("heavy_rain_days"):
        return []

    days_by_date = {
        d["date"]: d for d in ((plan or {}).get("days") or []) if d.get("date")
    }
    indoor_cands = [
        {
            "id": c["id"],
            "name": c["name"],
            "kind": c["kind"],
            "place_id": c.get("place_id"),
        }
        for c in ((plan or {}).get("candidates") or [])
        if _is_indoor_item(c)
    ]

    created_or_existing: list[dict] = []
    for rday in fc["heavy_rain_days"]:
        d_str = rday["date"]
        day_obj = days_by_date.get(d_str)
        items = (day_obj or {}).get("items") or []
        outdoor = [
            {
                "id": it["id"],
                "name": it["name"],
                "kind": it["kind"],
                "locked": bool(it.get("locked")),
            }
            for it in items
            if _is_outdoor_item(it)
        ]
        # Skip if day has items and every single one is already indoor
        if items and not outdoor:
            continue

        day_idx = day_obj["day_index"] if day_obj else None
        precip = rday.get("precip_mm")
        prob = rday.get("precip_prob")
        day_label = f"Day {day_idx}（{d_str}）" if day_idx else d_str
        title = (
            f"{day_label} 預報強降雨（{precip:.0f}mm），建議改為室內雨天備案"
            if precip is not None
            else f"{day_label} 預報豪雨，建議改為室內雨天備案"
        )
        detail = {
            "day_index": day_idx,
            "date": d_str,
            "precip_mm": precip,
            "precip_prob": prob,
            "weathercode": rday.get("weathercode"),
            "outdoor_items": outdoor,
            "indoor_candidates": indoor_cands[:5],
            "preview": (
                f"將移除 {len(outdoor)} 個戶外景點"
                + (f"並替換為 {min(len(outdoor), len(indoor_cands))} 個室內備案" if indoor_cands else "（已保留行程版本快照可還原）")
            ),
        }
        suggestion, is_new = _upsert_suggestion(
            trip["id"],
            kind="rain_backup",
            dedup_key=f"rain:{d_str}",
            title=title,
            detail=detail,
        )
        suggestion["_is_new"] = is_new
        created_or_existing.append(suggestion)
    return created_or_existing


def _check_stay_rebook(trip: dict) -> list[dict]:
    results: list[dict] = []
    today = date.today()
    trip_id = trip["id"]

    # 1) Check stays.opportunities cards linked via stay_track_id, flight_id, or matching dates
    candidate_tracks: list[dict] = []
    seen_track_ids: set[str] = set()
    if trip.get("stay_track_id"):
        t = stay_store.get_track(trip["stay_track_id"])
        if t:
            candidate_tracks.append(t)
            seen_track_ids.add(t["id"])

    for t in stay_store.list_tracks(kind="property"):
        if t["id"] in seen_track_ids or t.get("paused"):
            continue
        if (trip.get("flight_id") and t.get("flight_id") == trip["flight_id"]) or (
            t.get("city_code") == (trip.get("city_code") or trip.get("destination"))
            and t.get("checkin") == trip.get("depart_date")
        ):
            candidate_tracks.append(t)
            seen_track_ids.add(t["id"])

    for track in candidate_tracks:
        c = stay_opportunities.card(track)
        if not c:
            continue
        adv = c.get("advice") or {}
        if adv.get("action") != "REBOOK":
            continue
        stats = adv.get("stats") or {}
        booking = adv.get("booking") or {}
        booked = booking.get("booked_twd") or booking.get("booked_price")
        current = stats.get("current")
        if not booked or not current or booked <= 0:
            continue
        discount_pct = round((booked - current) / booked * 100.0, 1)
        if discount_pct < REBOOK_MIN_DISCOUNT_PCT:
            continue
        prop_name = (c.get("property") or {}).get("name") or "追蹤住宿"
        savings = adv.get("savings_twd") or round((booked - current) * (stats.get("nights") or 1) * (stats.get("rooms") or 1))
        title = f"{prop_name} 降價 {discount_pct:.0f}%（可省 NT${savings:,}），建議免費取消重訂"
        detail = {
            "track_id": track["id"],
            "property_id": track.get("property_id"),
            "property_name": prop_name,
            "booked_nightly_twd": booked,
            "current_nightly_twd": current,
            "discount_pct": discount_pct,
            "savings_twd": savings,
            "free_cancel_until": adv.get("free_cancel_until"),
            "deep_link": (c.get("property") or {}).get("deep_link"),
        }
        sug, is_new = _upsert_suggestion(
            trip_id,
            kind="stay_rebook",
            dedup_key=f"rebook:track:{track['id']}",
            title=title,
            detail=detail,
        )
        sug["_is_new"] = is_new
        results.append(sug)

    # 2) Also check TripStay rows directly against StayPropertyQuote refundable rates
    stays = trip_bookings.stays(trip_id)
    for stay in stays:
        booked_total = stay.get("price_twd")
        cancel_until = stay.get("free_cancel_until")
        if not booked_total or booked_total <= 0 or not cancel_until:
            continue
        try:
            deadline = date.fromisoformat(cancel_until[:10])
        except ValueError:
            continue
        if deadline < today:
            continue
        nights = stay.get("nights") or 1
        booked_nightly = booked_total / max(1, nights)
        city_code = trip.get("city_code") or trip.get("destination")
        with get_session() as session:
            q = (
                session.query(StayPropertyQuote, StayProperty)
                .join(StayProperty, StayProperty.id == StayPropertyQuote.property_id)
                .filter(
                    StayProperty.city_code == city_code,
                    StayPropertyQuote.checkin == stay["checkin_date"],
                    StayPropertyQuote.nights == nights,
                    StayPropertyQuote.refundable == 1,
                )
                .order_by(StayPropertyQuote.fetched_at.desc())
                .all()
            )
            best_offer = None
            for quote, prop in q:
                # Match same property name (case-insensitive substring) if multiple properties exist
                if stay["name"].strip().lower() not in prop.name.strip().lower() and prop.name.strip().lower() not in stay["name"].strip().lower():
                    continue
                price_twd = quote.price_twd or quote.price
                if not price_twd or price_twd <= 0:
                    continue
                if best_offer is None or price_twd < best_offer[0]:
                    best_offer = (price_twd, quote, prop)
            if best_offer:
                offer_nightly, quote, prop = best_offer
                discount_pct = round((booked_nightly - offer_nightly) / booked_nightly * 100.0, 1)
                if discount_pct >= REBOOK_MIN_DISCOUNT_PCT:
                    savings = round((booked_nightly - offer_nightly) * nights)
                    title = f"{stay['name']} 發現更低可免費取消價（省 {discount_pct:.0f}% / NT${savings:,}）"
                    detail = {
                        "stay_id": stay["id"],
                        "property_id": prop.id,
                        "property_name": prop.name,
                        "booked_total_twd": booked_total,
                        "offer_nightly_twd": offer_nightly,
                        "offer_total_twd": round(offer_nightly * nights),
                        "discount_pct": discount_pct,
                        "savings_twd": savings,
                        "free_cancel_until": cancel_until,
                        "provider": quote.provider,
                    }
                    sug, is_new = _upsert_suggestion(
                        trip_id,
                        kind="stay_rebook",
                        dedup_key=f"rebook:stay:{stay['id']}",
                        title=title,
                        detail=detail,
                    )
                    sug["_is_new"] = is_new
                    results.append(sug)
    return results


def _notify_new_suggestions(trip: dict, suggestions: list[dict]) -> int:
    sent = 0
    for sug in suggestions:
        if not sug.get("_is_new"):
            continue
        msg = (
            f"🛡️ <b>出遊護航提醒｜{trip.get('name') or trip['id']}</b>\n"
            f"{sug['title']}\n"
            f"開啟旅程頁即可一鍵檢視或套用。"
        )
        ok, err = notify.send(msg)
        savings = (sug.get("detail") or {}).get("savings_twd")
        notify.record(
            trip["id"],
            tier=1,
            tag=sug["kind"],
            price=float(savings) if savings is not None else None,
            delivered=ok,
            error=err,
            kind="guardian",
        )
        if ok:
            sent += 1
    return sent


def list_suggestions(trip_id: str, *, status: str | None = None) -> list[dict]:
    with get_session() as session:
        q = session.query(ProactiveSuggestion).filter(ProactiveSuggestion.trip_id == trip_id)
        if status:
            q = q.filter(ProactiveSuggestion.status == status)
        rows = q.order_by(ProactiveSuggestion.created_at.desc(), ProactiveSuggestion.id.desc()).all()
        return [_serialize_suggestion(r) for r in rows]


def check_trip(trip_id: str, *, notify_user: bool = False) -> dict:
    """Run proactive rain-backup and stay-rebook checks for one trip."""
    trip = trips.get(trip_id)
    if trip is None:
        return {"error": "找不到這趟旅程", "status": 404}

    plan = itinerary.plan(trip_id)
    found: list[dict] = []
    found.extend(_check_rain_backup(trip, plan))
    found.extend(_check_stay_rebook(trip))

    notified = _notify_new_suggestions(trip, found) if notify_user else 0
    new_count = sum(1 for s in found if s.get("_is_new"))
    for s in found:
        s.pop("_is_new", None)

    all_suggestions = list_suggestions(trip_id)
    return {
        "trip_id": trip_id,
        "new_count": new_count,
        "notified": notified,
        "suggestions": all_suggestions,
    }


def run_checks(*, within_days: int = 16, notify_user: bool = True) -> dict:
    """Scan upcoming trips departing within `within_days` days."""
    today = date.today()
    cutoff = (today + timedelta(days=max(1, int(within_days)))).isoformat()
    today_iso = today.isoformat()

    checked: list[dict] = []
    total_notified = 0
    for trip in trips.listing(include_past=False):
        dep = trip.get("depart_date") or ""
        ret = trip.get("return_date") or dep
        if not dep:
            continue
        if dep <= cutoff and ret >= today_iso:
            res = check_trip(trip["id"], notify_user=notify_user)
            checked.append({
                "trip_id": trip["id"],
                "suggestions": len(res.get("suggestions") or []),
                "notified": res.get("notified") or 0,
            })
            total_notified += res.get("notified") or 0

    return {"checked_trips": len(checked), "notified": total_notified, "results": checked}


def apply_suggestion(trip_id: str, suggestion_id: int) -> dict:
    """Apply a proactive suggestion (creates an itinerary checkpoint before rain swap)."""
    with get_session() as session:
        row = (
            session.query(ProactiveSuggestion)
            .filter(
                ProactiveSuggestion.id == suggestion_id,
                ProactiveSuggestion.trip_id == trip_id,
            )
            .one_or_none()
        )
        if row is None:
            return {"error": "找不到這筆護航建議", "status": 404}
        if row.status == "dismissed":
            return {"error": "這筆建議已經略過，無法套用", "status": 409}
        kind = row.kind
        detail = json.loads(row.detail_json) if row.detail_json else {}

    applied_detail: dict = {}
    if kind == "rain_backup":
        day_index = detail.get("day_index")
        outdoor_items = detail.get("outdoor_items") or []
        indoor_candidates = detail.get("indoor_candidates") or []
        with itinerary_versions.checkpoint(trip_id, "guardian_rain_backup"):
            moved_to_candidates = []
            swapped_in = []
            for out_it in outdoor_items:
                if out_it.get("locked"):
                    continue
                res = itinerary.move_item(out_it["id"], None)
                if res:
                    moved_to_candidates.append(out_it["name"])
            if day_index is not None:
                for cand in indoor_candidates[: max(1, len(moved_to_candidates))]:
                    res = itinerary.move_item(cand["id"], day_index)
                    if res:
                        swapped_in.append(cand["name"])
                rain_note = f"雨天備案（{detail.get('date') or ''}）：優先安排室內活動"
                if swapped_in:
                    rain_note += f"（已排入 {'、'.join(swapped_in)}）"
                itinerary.update_day(trip_id, day_index, note=rain_note)
                itinerary.schedule_day(trip_id, day_index, optimise=True)
            applied_detail = {
                "day_index": day_index,
                "moved_to_candidates": moved_to_candidates,
                "swapped_in": swapped_in,
                "checkpoint_created": True,
            }
    elif kind == "stay_rebook":
        applied_detail = {
            "action": "rebook_acknowledged",
            "property_name": detail.get("property_name"),
            "savings_twd": detail.get("savings_twd"),
            "deep_link": detail.get("deep_link"),
        }

    with get_session() as session:
        row = session.get(ProactiveSuggestion, suggestion_id)
        if row is not None:
            row.status = "applied"
            row.acted_at = _utcnow()
            session.commit()
            session.refresh(row)
            serialized = _serialize_suggestion(row)
        else:
            serialized = {"id": suggestion_id, "status": "applied"}

    return {"ok": True, "suggestion": serialized, "applied": applied_detail}


def dismiss_suggestion(trip_id: str, suggestion_id: int) -> dict:
    with get_session() as session:
        row = (
            session.query(ProactiveSuggestion)
            .filter(
                ProactiveSuggestion.id == suggestion_id,
                ProactiveSuggestion.trip_id == trip_id,
            )
            .one_or_none()
        )
        if row is None:
            return {"error": "找不到這筆護航建議", "status": 404}
        row.status = "dismissed"
        row.acted_at = _utcnow()
        session.commit()
        session.refresh(row)
        return {"ok": True, "suggestion": _serialize_suggestion(row)}


# ---------- Wave 2 TOOL_SPECS (registered in M3 tool_registry.py) ----------

def _tool_get_guardian_suggestions(trip_id: str) -> dict:
    return check_trip(trip_id, notify_user=False)


TOOL_SPECS: list[dict[str, Any]] = [
    {
        "schema": {
            "type": "function",
            "function": {
                "name": "get_guardian_suggestions",
                "description": "檢查這趟旅程未來 16 天是否有強降雨預報（建議雨天備案）或可免費取消的住宿降價 >=15%（建議重訂省錢）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "trip_id": {"type": "string", "description": "旅程 ID"},
                    },
                    "required": ["trip_id"],
                },
            },
        },
        "impl": _tool_get_guardian_suggestions,
        "label": lambda a: "🛡️ 檢查出遊護航建議",
        "mutating": False,
    }
]
