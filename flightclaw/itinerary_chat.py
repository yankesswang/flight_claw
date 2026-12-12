"""Context-safe itinerary tools used by the conversational agent.

The web editor and these helpers intentionally call the same ``itinerary``
functions.  There is no second agent-owned itinerary representation: every
mutation is committed first, then the affected day is scheduled again and a
fresh snapshot is returned.
"""

from __future__ import annotations

import re

try:
    from . import itinerary, trips
    from .maps import places as maps_places
except ImportError:
    import itinerary
    import trips
    from maps import places as maps_places


def _brief(plan: dict) -> dict:
    """Trim a plan to the facts an LLM needs to identify and change items."""
    return {
        "trip": plan["trip"],
        "days": [
            {
                "day_index": day["day_index"],
                "date": day.get("date"),
                "window_start": day.get("window_start"),
                "window_end": day.get("window_end"),
                "pace": day.get("pace"),
                "items": [
                    {
                        "id": item["id"],
                        "name": item["name"],
                        "kind": item.get("kind"),
                        "planned_start": item.get("planned_start"),
                        "planned_end": item.get("planned_end"),
                        "dwell_min": item.get("dwell_min"),
                        "locked": item.get("locked"),
                        "note": item.get("note"),
                    }
                    for item in day.get("items", [])
                ],
                "overflow": [
                    {"id": item["id"], "name": item["name"],
                     "reason": item.get("reason")}
                    for item in day.get("overflow", [])
                ],
                "warnings": day.get("warnings", []),
            }
            for day in plan.get("days", [])
        ],
        "candidates": [
            {"id": item["id"], "name": item["name"], "kind": item.get("kind")}
            for item in plan.get("candidates", [])
        ],
        "stats": plan.get("stats", {}),
    }


def list_itineraries(include_past: bool = False) -> dict:
    rows = trips.listing(include_past=bool(include_past))
    return {
        "trips": [
            {
                "trip_id": row["id"],
                "name": row.get("name"),
                "destination": row.get("destination_label") or row.get("destination"),
                "depart_date": row.get("depart_date"),
                "return_date": row.get("return_date"),
                "status": row.get("status"),
            }
            for row in rows
        ]
    }


def get_itinerary(trip_id: str) -> dict:
    plan = itinerary.plan((trip_id or "").strip())
    if plan is None:
        return {"error": "找不到這趟旅程，請先用 list_itineraries 取得 trip_id"}
    return _brief(plan)


def _all_items(plan: dict) -> list[tuple[int | None, dict]]:
    rows: list[tuple[int | None, dict]] = []
    for day in plan.get("days", []):
        rows.extend((day["day_index"], item) for item in day.get("items", []))
        rows.extend((day["day_index"], item) for item in day.get("overflow", []))
    rows.extend((None, item) for item in plan.get("candidates", []))
    return rows


def _resolve_item(plan: dict, item_id: int | None, item_name: str | None):
    rows = _all_items(plan)
    if item_id is not None:
        hit = next(((day, item) for day, item in rows if item["id"] == int(item_id)), None)
        return hit, None if hit else f"這趟行程裡沒有 item_id {item_id}"

    wanted = (item_name or "").strip().casefold()
    if not wanted:
        return None, "item_id 或 item_name 至少要給一個"
    exact = [(day, item) for day, item in rows if item["name"].strip().casefold() == wanted]
    matches = exact or [(day, item) for day, item in rows if wanted in item["name"].casefold()]
    if len(matches) == 1:
        return matches[0], None
    if not matches:
        return None, f"行程裡找不到「{item_name}」"
    choices = "、".join(f"{item['name']}（Day {day or '候選池'}，id {item['id']}）"
                       for day, item in matches[:6])
    return None, f"「{item_name}」對到多個項目：{choices}。請改用 item_id"


def _schedule(trip_id: str, day_indexes: set[int | None]) -> None:
    for day_index in sorted(d for d in day_indexes if d is not None):
        itinerary.schedule_day(trip_id, day_index, optimise=False)


def edit_itinerary_item(
    trip_id: str,
    action: str,
    item_id: int | None = None,
    item_name: str | None = None,
    target_day: int | None = None,
    position: int | None = None,
    name: str | None = None,
    kind: str | None = None,
    dwell_min: int | None = None,
    note: str | None = None,
    locked: bool | None = None,
) -> dict:
    """Update, move, or delete one existing stop and reschedule affected days."""
    trip_id = (trip_id or "").strip()
    plan = itinerary.plan(trip_id)
    if plan is None:
        return {"error": "找不到這趟旅程"}
    resolved, error = _resolve_item(plan, item_id, item_name)
    if error:
        return {"error": error}
    old_day, item = resolved
    action = (action or "update").strip().lower()

    if action == "delete":
        itinerary.delete_item(item["id"])
        _schedule(trip_id, {old_day})
        return {"ok": True, "change": f"已刪除 {item['name']}",
                "itinerary": _brief(itinerary.plan(trip_id))}

    if action not in {"update", "move"}:
        return {"error": "action 只能是 update、move 或 delete"}

    valid_days = {day["day_index"] for day in plan.get("days", [])}
    if action == "move" and target_day is None:
        return {"error": "move 必須提供 target_day"}
    if target_day is not None and target_day not in valid_days:
        return {"error": f"沒有 Day {target_day}"}

    changed_days = {old_day}
    new_day = old_day
    if target_day is not None and target_day != old_day:
        itinerary.move_item(item["id"], target_day)
        new_day = target_day
        changed_days.add(target_day)

    patch = {key: value for key, value in {
        "name": name, "kind": kind, "dwell_min": dwell_min,
        "note": note, "locked": locked,
    }.items() if value is not None}
    if patch:
        itinerary.update_item(item["id"], **patch)

    if position is not None and new_day is not None:
        refreshed = itinerary.plan(trip_id)
        day = next(d for d in refreshed["days"] if d["day_index"] == new_day)
        ids = [row["id"] for row in day["items"] if row["id"] != item["id"]]
        index = max(0, min(int(position) - 1, len(ids)))
        ids.insert(index, item["id"])
        itinerary.reorder_day(trip_id, new_day, ids)

    _schedule(trip_id, changed_days)
    current = itinerary.plan(trip_id)
    updated = next(row for _day, row in _all_items(current) if row["id"] == item["id"])
    return {"ok": True, "change": f"已更新 {updated['name']}",
            "item": updated, "itinerary": _brief(current)}


def update_itinerary_day(
    trip_id: str,
    day_index: int,
    window_start: str | None = None,
    window_end: str | None = None,
    pace: str | None = None,
    note: str | None = None,
) -> dict:
    plan = itinerary.plan((trip_id or "").strip())
    if plan is None:
        return {"error": "找不到這趟旅程"}
    day = next((row for row in plan["days"] if row["day_index"] == int(day_index)), None)
    if day is None:
        return {"error": f"沒有 Day {day_index}"}

    clock = re.compile(r"^(?:[01]?\d|2[0-3]):[0-5]\d$")
    for label, value in (("window_start", window_start), ("window_end", window_end)):
        if value is not None and not clock.fullmatch(value):
            return {"error": f"{label} 要用 HH:MM，例如 09:30"}
    start = window_start or day.get("window_start")
    end = window_end or day.get("window_end")
    if start and end and start >= end:
        return {"error": "開始時間必須早於結束時間"}
    if pace is not None and pace not in itinerary.PACE:
        return {"error": "pace 只能是 relaxed、normal 或 packed"}

    fields = {key: value for key, value in {
        "window_start": window_start, "window_end": window_end,
        "pace": pace, "note": note,
    }.items() if value is not None}
    itinerary.update_day(trip_id, int(day_index), **fields)
    itinerary.schedule_day(trip_id, int(day_index), optimise=False)
    return {"ok": True, "change": f"已更新 Day {day_index}",
            "itinerary": _brief(itinerary.plan(trip_id))}


def add_itinerary_place(
    trip_id: str,
    place_name: str,
    day_index: int,
    kind: str = "sight",
    dwell_min: int | None = None,
) -> dict:
    """Find an explicitly named place, add the verified Google result, then schedule it."""
    plan = itinerary.plan((trip_id or "").strip())
    if plan is None:
        return {"error": "找不到這趟旅程"}
    if int(day_index) not in {day["day_index"] for day in plan["days"]}:
        return {"error": f"沒有 Day {day_index}"}
    destination = (
        plan["trip"].get("destination_label")
        or plan["trip"].get("destination")
        or plan["trip"].get("name")
        or ""
    )
    result = maps_places.search(
        f"{destination} {place_name}", limit=5, expected_name=place_name, trip_id=trip_id)
    wanted = place_name.strip().casefold()
    matches = [p for p in result.get("places", [])
               if wanted in (p.get("name") or "").casefold()
               or (p.get("name") or "").casefold() in wanted]
    if not matches:
        alternatives = "、".join(p.get("name") or "" for p in result.get("places", [])[:4])
        return {"error": result.get("name_note") or f"找不到「{place_name}」",
                "alternatives": alternatives}
    place = maps_places.details(matches[0]["place_id"], trip_id=trip_id) or matches[0]
    created = itinerary.add_item(
        trip_id, place["name"], day_index=int(day_index), kind=kind,
        lat=place.get("lat"), lon=place.get("lon"), address=place.get("address"),
        place_id=place.get("place_id"), dwell_min=dwell_min,
        hours_json=place.get("hours_json"), source="agent", place_payload=place,
    )
    if created is None or created.get("error"):
        return {"error": (created or {}).get("error") or "加入失敗"}
    itinerary.schedule_day(trip_id, int(day_index), optimise=False)
    return {"ok": True, "change": f"已把 {created['name']} 加到 Day {day_index}",
            "item": created, "itinerary": _brief(itinerary.plan(trip_id))}
