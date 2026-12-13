"""必買伴手禮與購物清單（P1-6）：免稅門檻凑單 × 行程商圈順路提醒 × 預算與行李額度聯動。"""

from __future__ import annotations

from datetime import datetime, timezone

try:
    from . import fx, itinerary, trip_cost
    from .database import get_session
    from .trip_models import Trip, TripShopping
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import fx
    import itinerary
    import trip_cost
    from database import get_session
    from trip_models import Trip, TripShopping

JP_TAX_FREE_JPY = 5000.0
JP_CONSUMPTION_TAX_RATE = 0.10

CATEGORIES = {
    "souvenir": "伴手禮",
    "cosmetics": "藥妝",
    "snack": "零食點心",
    "apparel": "服飾",
    "electronics": "電器",
    "other": "其他",
}

_FIELDS = {
    "title", "category", "area_name", "store_name", "recipient",
    "est_jpy", "est_twd", "tax_free_eligible", "bought", "actual_twd",
    "weight_kg", "notes",
}


def _utcnow():
    return datetime.now(timezone.utc)


def _jpy_to_twd(est_jpy: float | None) -> float | None:
    if est_jpy is None or est_jpy <= 0:
        return None
    conv = fx.convert(est_jpy, "JPY")
    if conv.twd is not None and conv.fx_source != "unknown":
        return float(conv.twd)
    rate = fx.DEFAULT_TWD_RATES.get("JPY", 0.21)
    return float(round(est_jpy * rate))


def _serialize(row: TripShopping) -> dict:
    return {
        "id": row.id,
        "trip_id": row.trip_id,
        "title": row.title,
        "category": row.category or "souvenir",
        "category_label": CATEGORIES.get(row.category or "souvenir", "其他"),
        "area_name": row.area_name,
        "store_name": row.store_name,
        "recipient": row.recipient,
        "est_jpy": row.est_jpy,
        "est_twd": row.est_twd,
        "tax_free_eligible": bool(row.tax_free_eligible),
        "bought": bool(row.bought),
        "actual_twd": row.actual_twd,
        "weight_kg": row.weight_kg,
        "notes": row.notes,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _clean(fields: dict) -> dict:
    out: dict = {}
    for key, value in fields.items():
        if key not in _FIELDS:
            continue
        if isinstance(value, str):
            value = value.strip() or None
        out[key] = value
    return out


def tax_free_bundles(items: list[dict]) -> list[dict]:
    """依店家或商圈彙總符合日本退稅條件的未購買項目，檢查是否達 ¥5,000 免稅門檻。"""
    groups: dict[str, list[dict]] = {}
    for item in items:
        if item.get("bought"):
            continue
        jpy = item.get("est_jpy") or 0.0
        if jpy <= 0:
            continue
        if not item.get("tax_free_eligible"):
            continue
        group_key = item.get("store_name") or item.get("area_name") or "未指定店家"
        groups.setdefault(group_key, []).append(item)

    bundles: list[dict] = []
    for place, group_items in sorted(groups.items(), key=lambda kv: -sum(i.get("est_jpy") or 0 for i in kv[1])):
        total_jpy = round(sum(float(i.get("est_jpy") or 0) for i in group_items), 2)
        meets = total_jpy >= JP_TAX_FREE_JPY
        shortfall = round(max(0.0, JP_TAX_FREE_JPY - total_jpy), 2)
        bundles.append({
            "group": place,
            "bundle_jpy": total_jpy,
            "threshold_jpy": JP_TAX_FREE_JPY,
            "meets_threshold": meets,
            "shortfall_jpy": shortfall,
            "est_tax_saved_jpy": round(total_jpy * JP_CONSUMPTION_TAX_RATE) if meets else 0,
            "items": [{"id": i["id"], "title": i["title"], "est_jpy": i["est_jpy"]} for i in group_items],
        })
    return bundles


def district_reminders(trip_id: str, items: list[dict] | None = None) -> list[dict]:
    """比對尚未購買的清單項目與每日行程區域／景點，產出順路購買提醒。"""
    if items is None:
        with get_session() as session:
            rows = (
                session.query(TripShopping)
                .filter(TripShopping.trip_id == trip_id)
                .order_by(TripShopping.id)
                .all()
            )
            items = [_serialize(r) for r in rows]

    pending = [i for i in items if not i.get("bought") and (i.get("area_name") or i.get("store_name"))]
    if not pending:
        return []

    plan = itinerary.plan(trip_id)
    if not plan:
        return []

    reminders: list[dict] = []
    for day in plan.get("days", []):
        area = day.get("area") or {}
        area_name = (area.get("name") or "").strip()
        haystack_parts = [area_name, (area.get("query") or "").strip()]
        for stop in day.get("items", []):
            haystack_parts.append(stop.get("name") or "")
            haystack_parts.append(stop.get("address") or "")
        haystack = " ".join(p for p in haystack_parts if p).casefold()
        if not haystack:
            continue

        matched = []
        for item in pending:
            area_kw = (item.get("area_name") or "").strip().casefold()
            store_kw = (item.get("store_name") or "").strip().casefold()
            if (area_kw and area_kw in haystack) or (store_kw and store_kw in haystack):
                matched.append({"id": item["id"], "title": item["title"],
                                "area_name": item.get("area_name"),
                                "store_name": item.get("store_name")})
        if matched:
            names = "、".join(m["title"] for m in matched[:5])
            area_label = area_name or f"Day {day['day_index']}"
            reminders.append({
                "day_index": day["day_index"],
                "date": day.get("date"),
                "area_name": area_label,
                "items": matched,
                "message": f"Day {day['day_index']}（{area_label}）可順路購買：{names}",
            })
    return reminders


def baggage_rollup(trip_id: str, items: list[dict] | None = None) -> dict:
    """彙總購物清單重量，對照航班行李額度（airline_policy.csv）檢查是否可能超重。"""
    if items is None:
        with get_session() as session:
            rows = (
                session.query(TripShopping)
                .filter(TripShopping.trip_id == trip_id)
                .order_by(TripShopping.id)
                .all()
            )
            items = [_serialize(r) for r in rows]

    with get_session() as session:
        trip = session.get(Trip, trip_id)
        airline = trip.airline if trip else None
        adults = max(1, trip.adults or 1) if trip else 1

    total_weight = round(sum(float(i.get("weight_kg") or 0) for i in items), 2)
    unbought_weight = round(
        sum(float(i.get("weight_kg") or 0) for i in items if not i.get("bought")), 2
    )
    policy = trip_cost.airline_policy(airline) if airline else None
    checked_per_person = policy["checked_kg"] if policy else None
    carry_on_per_person = policy["carry_on_kg"] if policy else None

    checked_total = checked_per_person * adults if checked_per_person is not None else None
    carry_on_total = carry_on_per_person * adults if carry_on_per_person is not None else None

    effective_limit = None
    if checked_total is not None:
        effective_limit = checked_total if checked_total > 0 else (carry_on_total or 0)

    overweight = bool(effective_limit is not None and total_weight > effective_limit)
    overweight_kg = round(max(0.0, total_weight - effective_limit), 2) if effective_limit is not None else 0.0
    warning = None
    if policy and policy.get("type") == "LCC" and (checked_per_person or 0) == 0 and total_weight > 0:
        if carry_on_total is not None and total_weight > carry_on_total:
            warning = (
                f"{policy.get('airline_zh') or airline} 基本票不含託運且手提限 {carry_on_per_person}kg/人，"
                f"目前購物預估 {total_weight:.1f}kg 已超過手提上限，建議加購託運行李。"
            )
        else:
            warning = (
                f"{policy.get('airline_zh') or airline} 基本票不含託運（手提上限 {carry_on_per_person}kg/人），"
                f"目前購物重 {total_weight:.1f}kg，請預留隨身衣物空間。"
            )
    elif overweight:
        warning = (
            f"購物預估總重 {total_weight:.1f}kg，已超過 {airline} 託運額度 {effective_limit}kg"
            f"（超出 {overweight_kg:.1f}kg）。"
        )

    return {
        "airline": airline,
        "airline_type": policy.get("type") if policy else None,
        "adults": adults,
        "checked_kg_per_person": checked_per_person,
        "carry_on_kg_per_person": carry_on_per_person,
        "checked_kg_total": checked_total,
        "carry_on_kg_total": carry_on_total,
        "shopping_weight_kg": total_weight,
        "unbought_weight_kg": unbought_weight,
        "remaining_kg": round(effective_limit - total_weight, 2) if effective_limit is not None else None,
        "overweight": overweight,
        "overweight_kg": overweight_kg,
        "warning": warning,
    }


def shopping_budget_twd(trip_id: str) -> float:
    """回傳整趟伴手禮與購物清單預估總額（TWD），供 trip_cost 動態預算聯動。"""
    with get_session() as session:
        rows = session.query(TripShopping).filter(TripShopping.trip_id == trip_id).all()
        total = 0.0
        for row in rows:
            if row.bought and row.actual_twd is not None:
                total += float(row.actual_twd)
            elif row.est_twd is not None:
                total += float(row.est_twd)
            elif row.est_jpy is not None:
                total += float(_jpy_to_twd(row.est_jpy) or 0.0)
        return round(total)


def list_items(trip_id: str) -> dict:
    with get_session() as session:
        trip = session.get(Trip, trip_id)
        if trip is None:
            return {"error": "找不到這趟旅程", "status": 404}
        rows = (
            session.query(TripShopping)
            .filter(TripShopping.trip_id == trip_id)
            .order_by(TripShopping.bought, TripShopping.id)
            .all()
        )
        items = [_serialize(r) for r in rows]

    est_jpy_total = round(sum(float(i.get("est_jpy") or 0) for i in items))
    est_twd_total = round(sum(
        float(i["actual_twd"]) if i.get("bought") and i.get("actual_twd") is not None
        else float(i.get("est_twd") or 0)
        for i in items
    ))
    bundles = tax_free_bundles(items)
    reminders = district_reminders(trip_id, items=items)
    baggage = baggage_rollup(trip_id, items=items)

    return {
        "trip_id": trip_id,
        "items": items,
        "categories": CATEGORIES,
        "summary": {
            "total_count": len(items),
            "bought_count": sum(1 for i in items if i["bought"]),
            "pending_count": sum(1 for i in items if not i["bought"]),
            "est_jpy_total": est_jpy_total,
            "est_twd_total": est_twd_total,
            "tax_free_bundles": bundles,
            "district_reminders": reminders,
            "baggage": baggage,
        },
    }


def add_item(
    trip_id: str,
    title: str,
    *,
    category: str = "souvenir",
    area_name: str | None = None,
    store_name: str | None = None,
    recipient: str | None = None,
    est_jpy: float | None = None,
    est_twd: float | None = None,
    tax_free_eligible: bool = False,
    bought: bool = False,
    actual_twd: float | None = None,
    weight_kg: float | None = None,
    notes: str | None = None,
) -> dict:
    clean_title = (title or "").strip()
    if not clean_title:
        return {"error": "購物項目名稱不能是空的"}
    cat = (category or "souvenir").strip() or "souvenir"
    if cat not in CATEGORIES:
        cat = "other"
    if est_jpy is not None and float(est_jpy) < 0:
        return {"error": "日幣預估金額不能為負數"}
    if weight_kg is not None and float(weight_kg) < 0:
        return {"error": "重量不能為負數"}

    computed_twd = est_twd
    if computed_twd is None and est_jpy is not None:
        computed_twd = _jpy_to_twd(float(est_jpy))

    with get_session() as session:
        if session.get(Trip, trip_id) is None:
            return {"error": "找不到這趟旅程", "status": 404}
        now = _utcnow()
        row = TripShopping(
            trip_id=trip_id,
            title=clean_title,
            category=cat,
            area_name=(area_name or "").strip() or None,
            store_name=(store_name or "").strip() or None,
            recipient=(recipient or "").strip() or None,
            est_jpy=float(est_jpy) if est_jpy is not None else None,
            est_twd=float(computed_twd) if computed_twd is not None else None,
            tax_free_eligible=1 if tax_free_eligible else 0,
            bought=1 if bought else 0,
            actual_twd=float(actual_twd) if actual_twd is not None else None,
            weight_kg=float(weight_kg) if weight_kg is not None else None,
            notes=(notes or "").strip() or None,
            created_at=now,
            updated_at=now,
        )
        session.add(row)
        session.commit()
        created = _serialize(row)
    return {"item": created}


def update_item(item_id: int, **fields) -> dict:
    data = _clean(fields)
    with get_session() as session:
        row = session.get(TripShopping, item_id)
        if row is None:
            return {"error": "找不到這個購物項目", "status": 404}
        if "title" in data and not data["title"]:
            return {"error": "購物項目名稱不能是空的"}
        if "category" in data and data["category"] not in CATEGORIES:
            data["category"] = "other"
        if "est_jpy" in data and data["est_jpy"] is not None and float(data["est_jpy"]) < 0:
            return {"error": "日幣預估金額不能為負數"}
        if "weight_kg" in data and data["weight_kg"] is not None and float(data["weight_kg"]) < 0:
            return {"error": "重量不能為負數"}

        for key, value in data.items():
            if key in ("tax_free_eligible", "bought"):
                setattr(row, key, 1 if value else 0)
            else:
                setattr(row, key, value)
        if "est_jpy" in data and "est_twd" not in data and row.est_jpy is not None:
            row.est_twd = _jpy_to_twd(float(row.est_jpy))
        row.updated_at = _utcnow()
        session.commit()
        return {"item": _serialize(row)}


def toggle_bought(item_id: int, bought: bool | None = None, actual_twd: float | None = None) -> dict:
    with get_session() as session:
        row = session.get(TripShopping, item_id)
        if row is None:
            return {"error": "找不到這個購物項目", "status": 404}
        next_state = (not bool(row.bought)) if bought is None else bool(bought)
        row.bought = 1 if next_state else 0
        if actual_twd is not None:
            row.actual_twd = float(actual_twd)
        row.updated_at = _utcnow()
        session.commit()
        return {"item": _serialize(row)}


def delete_item(item_id: int) -> dict:
    with get_session() as session:
        row = session.get(TripShopping, item_id)
        if row is None:
            return {"error": "找不到這個購物項目", "status": 404}
        session.delete(row)
        session.commit()
    return {"deleted": item_id}


def purge(trip_id: str) -> None:
    with get_session() as session:
        session.query(TripShopping).filter(TripShopping.trip_id == trip_id).delete(
            synchronize_session=False
        )
        session.commit()


def manage_shopping(
    trip_id: str,
    action: str,
    item_id: int | None = None,
    title: str | None = None,
    category: str = "souvenir",
    area_name: str | None = None,
    store_name: str | None = None,
    recipient: str | None = None,
    est_jpy: float | None = None,
    est_twd: float | None = None,
    tax_free_eligible: bool | None = None,
    bought: bool | None = None,
    actual_twd: float | None = None,
    weight_kg: float | None = None,
    notes: str | None = None,
) -> dict:
    """Chat-tool entrypoint for shopping wishlist CRUD & tax-free/baggage rollups."""
    act = (action or "list").strip().lower()
    trip_id = (trip_id or "").strip()
    if act == "list":
        return list_items(trip_id)
    if act == "add":
        if not title:
            return {"error": "add 必須提供 title"}
        res = add_item(
            trip_id, title, category=category, area_name=area_name, store_name=store_name,
            recipient=recipient, est_jpy=est_jpy, est_twd=est_twd,
            tax_free_eligible=bool(tax_free_eligible), bought=bool(bought),
            actual_twd=actual_twd, weight_kg=weight_kg, notes=notes,
        )
        if res.get("error"):
            return res
        return {**res, "summary": list_items(trip_id).get("summary")}
    if act == "toggle":
        if item_id is None:
            return {"error": "toggle 必須提供 item_id"}
        res = toggle_bought(int(item_id), bought=bought, actual_twd=actual_twd)
        if res.get("error"):
            return res
        return {**res, "summary": list_items(trip_id).get("summary")}
    if act == "update":
        if item_id is None:
            return {"error": "update 必須提供 item_id"}
        patch = {
            k: v for k, v in {
                "title": title, "category": category if title or category != "souvenir" else None,
                "area_name": area_name, "store_name": store_name, "recipient": recipient,
                "est_jpy": est_jpy, "est_twd": est_twd,
                "tax_free_eligible": tax_free_eligible, "bought": bought,
                "actual_twd": actual_twd, "weight_kg": weight_kg, "notes": notes,
            }.items() if v is not None
        }
        res = update_item(int(item_id), **patch)
        if res.get("error"):
            return res
        return {**res, "summary": list_items(trip_id).get("summary")}
    if act == "delete":
        if item_id is None:
            return {"error": "delete 必須提供 item_id"}
        res = delete_item(int(item_id))
        if res.get("error"):
            return res
        return {**res, "summary": list_items(trip_id).get("summary")}
    return {"error": "action 只能是 list、add、update、toggle 或 delete"}


TOOL_SPECS = [
    {
        "schema": {
            "type": "function",
            "function": {
                "name": "manage_shopping",
                "description": (
                    "管理旅程的必買伴手禮與購物清單：列出、新增、勾選已購買、修改或刪除，"
                    "同時自動計算日本 ¥5,000 免稅湊單、對應行程當日商圈提醒與行李限重。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "trip_id": {"type": "string", "description": "旅程 id"},
                        "action": {
                            "type": "string",
                            "enum": ["list", "add", "update", "toggle", "delete"],
                            "description": "操作類型",
                        },
                        "item_id": {"type": "integer", "description": "購物項目 id（update/toggle/delete 時必填）"},
                        "title": {"type": "string", "description": "商品名稱"},
                        "category": {
                            "type": "string",
                            "enum": ["souvenir", "cosmetics", "snack", "apparel", "electronics", "other"],
                        },
                        "area_name": {"type": "string", "description": "商圈或區域名稱，例如 新宿、嵐山、心齋橋"},
                        "store_name": {"type": "string", "description": "店家或百貨名稱，例如 唐吉訶德、松本清"},
                        "recipient": {"type": "string", "description": "送禮對象"},
                        "est_jpy": {"type": "number", "description": "預估日幣金額"},
                        "est_twd": {"type": "number", "description": "預估台幣金額"},
                        "tax_free_eligible": {"type": "boolean", "description": "是否適用日本 ¥5,000 免稅"},
                        "bought": {"type": "boolean", "description": "是否已購買"},
                        "actual_twd": {"type": "number", "description": "實際花費台幣"},
                        "weight_kg": {"type": "number", "description": "預估重量（公斤）"},
                        "notes": {"type": "string", "description": "備註"},
                    },
                    "required": ["trip_id", "action"],
                },
            },
        },
        "impl": manage_shopping,
        "label": "管理購物清單",
        "mutating": True,
    },
]
