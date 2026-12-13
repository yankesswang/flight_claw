"""我的旅程：訂完票之後，這個 App 還有沒有用。

比價工具的通病是**訂完就沒用了**。使用者花兩週每天打開看價格，按下購買的那一
刻，這個產品對他的價值歸零 —— 而那一刻其實才是問題最多的時候：報到什麼時候開、
簽證辦了沒、住宿免費取消到哪天、落地那天幾點天黑、機場到市區怎麼走。

所以「追蹤」與「旅程」是同一列資料的兩個階段，不是兩個功能。`trips.status`
從 planning 變成 booked，同一列繼續活著，價格歷史也留著 —— 那份歷史正是
訂完之後唯一還值得看的價格資訊：**你訂得好不好**。

清單是**生成的，不是範本**。每一項都從這趟旅行自己的事實推出來，並且帶著日期：

    護照效期        ← 目的地國家的入境規定
    ESTA／eTA       ← costs.visa_for_airport 說要事先辦才會出現
    線上報到        ← 出發前 48 小時（多數航空公司）
    住宿免費取消     ← stay_bookings.free_cancel_until，這是有截止日的錢
    保暖衣物         ← climate.outlook 說當地會低於 10°C 才出現
    當地活動        ← events.during 說那幾天有祭典或休市

沒有依據的項目就不生成。一張二十項的通用清單跟沒有清單一樣，因為它沒有告訴你
**這一趟**有什麼不一樣。
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta, timezone

try:
    from . import (
        airlines, airports, cities, climate, costs, events, preflight, pricebook,
        trip_bookings, trip_cost, trip_expenses, trip_shopping,
    )
    from .database import StayBooking, StayTrack, TrackedFlight, get_session
    from .trip_models import (
        ProactiveSuggestion, Trip, TripChecklistItem, TripCostSnapshot,
        TripMemory, TripRetrospective, TripShare, TripShareVote,
    )
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import airlines
    import airports
    import cities
    import climate
    import costs
    import events
    import preflight
    import pricebook
    import trip_bookings
    import trip_cost
    import trip_expenses
    import trip_shopping
    from database import StayBooking, StayTrack, TrackedFlight, get_session
    from trip_models import (
        ProactiveSuggestion, Trip, TripChecklistItem, TripCostSnapshot,
        TripMemory, TripRetrospective, TripShare, TripShareVote,
    )

PLANNING, BOOKED, DONE = "planning", "booked", "done"

# 多數航空公司開放線上報到的時間。有例外（廉航常常更早、部分美國線 24 小時），
# 所以清單上寫的是「約」，並且要使用者去確認 —— 一個講死的時間會讓人錯過。
CHECKIN_HOURS_BEFORE = 48


def _utcnow():
    return datetime.now(timezone.utc)


def _new_id(origin, destination, depart) -> str:
    return f"{origin}-{destination}-{depart}-{uuid.uuid4().hex[:6]}"


def _serialize(trip: Trip) -> dict:
    today = date.today()
    try:
        depart = date.fromisoformat(trip.depart_date)
        back = date.fromisoformat(trip.return_date) if trip.return_date else None
    except (TypeError, ValueError):
        depart, back = None, None

    days_to_go = (depart - today).days if depart else None
    phase = trip.status
    if trip.status == BOOKED and depart:
        if back and today > back:
            phase = DONE
        elif today >= depart:
            phase = "travelling"

    return {
        "id": trip.id,
        "name": trip.name,
        "origin": trip.origin,
        "destination": trip.destination,
        "origin_label": airports.label(trip.origin),
        "destination_label": airports.label(trip.destination),
        "city_code": trip.city_code,
        "city_name": cities.name(trip.city_code) if trip.city_code else None,
        "depart_date": trip.depart_date,
        "return_date": trip.return_date,
        "nights": (back - depart).days if depart and back else None,
        "adults": trip.adults,
        "rooms": trip.rooms,
        "status": trip.status,
        "phase": phase,
        "days_to_go": days_to_go,
        "countdown": _countdown(days_to_go, phase),
        "flight_id": trip.flight_id,
        "stay_track_id": trip.stay_track_id,
        "booked_at": trip.booked_at.isoformat() if trip.booked_at else None,
        "booked_flight_twd": trip.booked_flight_twd,
        "booked_stay_twd": trip.booked_stay_twd,
        "pnr": trip.pnr,
        "airline": trip.airline,
        "airline_zh": airlines.AIRLINE_ZH.get(trip.airline or "", trip.airline),
        "platform": trip.platform,
        "outbound_dep": trip.outbound_dep,
        "outbound_arr": trip.outbound_arr,
        "inbound_dep": trip.inbound_dep,
        "inbound_arr": trip.inbound_arr,
        "outbound_terminal": trip.outbound_terminal,
        "stay_name": trip.stay_name,
        "stay_free_cancel_until": trip.stay_free_cancel_until,
        "cost_overrides": json.loads(trip.cost_overrides_json or "{}"),
        "travelers": json.loads(trip.travelers_json or "[]"),
        "trip_type": getattr(trip, "trip_type", None) or "roundtrip",
        "open_jaw_return_origin": getattr(trip, "open_jaw_return_origin", None),
        "multi_city": json.loads(getattr(trip, "multi_city_json", None) or "[]"),
        "notes": trip.notes,
        "created_at": trip.created_at.isoformat() if trip.created_at else None,
        "updated_at": trip.updated_at.isoformat() if trip.updated_at else None,
    }


def _countdown(days: int | None, phase: str) -> str:
    if days is None:
        return ""
    if phase == DONE:
        return "已經回來了"
    if phase == "travelling":
        return "旅行中"
    if days == 0:
        return "今天出發"
    if days == 1:
        return "明天出發"
    if days < 0:
        return "出發日已過"
    if days <= 7:
        return f"還有 {days} 天出發"
    if days <= 60:
        return f"還有 {days} 天（約 {days // 7} 週）"
    return f"還有 {days} 天（約 {days // 30} 個月）"


# ---------- CRUD ----------

def create(origin: str, destination: str, depart: str, return_date: str | None,
           name: str | None = None, adults: int = 2, rooms: int = 1,
           flight_id: str | None = None, stay_track_id: str | None = None,
           status: str = PLANNING,
           trip_type: str = "roundtrip",
           open_jaw_return_origin: str | None = None,
           multi_city: list[dict] | None = None) -> dict:
    origin, destination = (origin or "").upper(), (destination or "").upper()
    return_origin = (open_jaw_return_origin or "").strip().upper() or None
    mc_list = list(multi_city) if multi_city else []
    eff_type = (trip_type or "roundtrip").strip() or "roundtrip"
    if eff_type == "roundtrip":
        if return_origin and return_origin != destination:
            eff_type = "open_jaw"
        elif mc_list and len(mc_list) >= 2:
            eff_type = "multi_city"
    city_code = cities.for_airport(destination) or destination
    trip_id = _new_id(origin, destination, depart)
    default_name = (
        f"{airports.name(origin)} → {airports.name(destination)} / {airports.name(return_origin)} → {airports.name(origin)}"
        if return_origin and return_origin != destination
        else f"{airports.name(origin)} → {airports.name(destination)}"
    )
    with get_session() as session:
        trip = Trip(
            id=trip_id,
            name=name or default_name,
            origin=origin, destination=destination, city_code=city_code,
            depart_date=depart, return_date=return_date,
            adults=max(1, adults), rooms=max(1, rooms),
            status=status, flight_id=flight_id, stay_track_id=stay_track_id,
            trip_type=eff_type,
            open_jaw_return_origin=return_origin,
            multi_city_json=json.dumps(mc_list, ensure_ascii=False) if mc_list else None,
        )
        session.add(trip)
        session.commit()
    regenerate_checklist(trip_id)
    snapshot_cost(trip_id)
    return get(trip_id)


def from_tracked(flight_id: str, adults: int = 2, rooms: int = 1,
                 name: str | None = None) -> dict:
    """把一條追蹤中的航線變成一趟旅程 —— 「追蹤」到「我要去」的那一步。"""
    with get_session() as session:
        flight = session.get(TrackedFlight, flight_id)
        if flight is None:
            raise ValueError(f"找不到追蹤 {flight_id}")
        existing = (
            session.query(Trip).filter(Trip.flight_id == flight_id).first()
        )
        if existing:
            return _serialize(existing)
        origin, destination = flight.origin, flight.destination
        depart, back = flight.date, flight.return_date
        board = flight.board
        # 同一條航線、同一組日期已經有一趟了 —— 接到那一趟上去，不要長出第二份。
        #
        # 只比對 `flight_id` 不夠：使用者先在「行程規劃」按了建立旅程（那一趟的
        # flight_id 是空的），再從機票列表按「排行程」，於是同一趟大阪出現兩份。
        # 而兩份長得一模一樣，他分不出哪一份排過行程 —— 上一輪那個 17 天、
        # 0 個地點的空行程就是這樣來的。
        twin = session.query(Trip).filter(
            Trip.origin == origin, Trip.destination == destination,
            Trip.depart_date == depart, Trip.return_date == back,
            (Trip.flight_id.is_(None)) | (Trip.flight_id == "")).first()
        if twin:
            twin.flight_id = flight_id
            twin.updated_at = _utcnow()
            session.commit()
            return _serialize(twin)
    return create(origin, destination, depart, back,
                  name=name or f"{board}｜{airports.name(destination)}",
                  adults=adults, rooms=rooms, flight_id=flight_id)


def get(trip_id: str) -> dict | None:
    with get_session() as session:
        trip = session.get(Trip, trip_id)
        return _serialize(trip) if trip else None


def listing(status: str | None = None, include_past: bool = False) -> list[dict]:
    today = date.today().isoformat()
    with get_session() as session:
        query = session.query(Trip)
        if status:
            query = query.filter(Trip.status == status)
        rows = query.order_by(Trip.depart_date).all()
        trips = [_serialize(row) for row in rows]
    if not include_past:
        trips = [t for t in trips if (t["return_date"] or t["depart_date"]) >= today]
    # 快出發的排前面，那才是還需要動作的那一趟。
    trips.sort(key=lambda t: (t["phase"] == DONE, t["depart_date"]))
    return trips


_EDITABLE = {
    "name", "adults", "rooms", "status", "pnr", "airline", "platform",
    "outbound_dep", "outbound_arr", "inbound_dep", "inbound_arr",
    "outbound_terminal", "stay_name", "stay_free_cancel_until", "notes",
    "booked_flight_twd", "booked_stay_twd", "flight_id", "stay_track_id",
    "depart_date", "return_date", "trip_type", "open_jaw_return_origin",
}


def update(trip_id: str, **fields) -> dict | None:
    dates_changed = False
    with get_session() as session:
        trip = session.get(Trip, trip_id)
        if trip is None:
            return None
        for key, value in fields.items():
            if key not in _EDITABLE or value is None:
                continue
            if key in ("depart_date", "return_date") and getattr(trip, key) != value:
                dates_changed = True
            if key == "open_jaw_return_origin" and isinstance(value, str):
                value = value.strip().upper() or None
            setattr(trip, key, value)
        if fields.get("status") == BOOKED and trip.booked_at is None:
            trip.booked_at = _utcnow()
        if fields.get("cost_overrides") is not None:
            trip.cost_overrides_json = json.dumps(fields["cost_overrides"],
                                                  ensure_ascii=False)
        if fields.get("multi_city") is not None:
            mc = fields["multi_city"]
            trip.multi_city_json = json.dumps(mc, ensure_ascii=False) if mc else None
            if mc and len(mc) >= 2 and trip.trip_type == "roundtrip":
                trip.trip_type = "multi_city"
        trip.updated_at = _utcnow()
        session.commit()
    # 舊的單一住宿欄位（iOS App、訂位表單還會送）轉成住宿列。在重生成清單之前做，
    # 清單讀的是住宿列。
    trip_bookings.absorb_legacy_fields(trip_id, fields)
    # 日期一改，所有帶日期的清單項目就過期了 —— 重生成而不是留著錯的。
    regenerate_checklist(trip_id)
    if dates_changed:
        # 當地行程的天數也跟著重建。縮短行程時多出來的那幾天，裡面的點會退回
        # 候選池而不是被刪掉 —— 使用者查過的地方不該因為改了回程日就消失。
        # 延後 import：itinerary 只在有行程資料時才需要，而它 import trip_models。
        try:
            from . import itinerary
        except ImportError:
            import itinerary
        itinerary.rebuild_days(trip_id)
        # 天數或日期換了，每天前一晚住哪裡也跟著換。
        trip_bookings.sync_anchors(trip_id)
    return get(trip_id)


def mark_booked(trip_id: str, **booking) -> dict | None:
    return update(trip_id, status=BOOKED, **booking)


def delete(trip_id: str) -> bool:
    with get_session() as session:
        trip = session.get(Trip, trip_id)
        if trip is None:
            return False
        session.query(TripChecklistItem).filter(
            TripChecklistItem.trip_id == trip_id).delete(synchronize_session=False)
        session.query(TripCostSnapshot).filter(
            TripCostSnapshot.trip_id == trip_id).delete(synchronize_session=False)
        share_tokens = [
            row[0]
            for row in session.query(TripShare.token).filter(TripShare.trip_id == trip_id).all()
        ]
        if share_tokens:
            session.query(TripShareVote).filter(
                TripShareVote.token.in_(share_tokens)).delete(synchronize_session=False)
        session.query(TripShare).filter(
            TripShare.trip_id == trip_id).delete(synchronize_session=False)
        session.query(ProactiveSuggestion).filter(
            ProactiveSuggestion.trip_id == trip_id).delete(synchronize_session=False)
        session.query(TripRetrospective).filter(
            TripRetrospective.trip_id == trip_id).delete(synchronize_session=False)
        session.query(TripMemory).filter(
            TripMemory.trip_id == trip_id).delete(synchronize_session=False)
        session.delete(trip)
        session.commit()
    # 當地行程也要跟著走。外鍵上寫著 CASCADE，但 SQLite 沒開 foreign_keys，
    # 所以那句話不會自己發生 —— 見 `itinerary.purge`。
    try:
        from . import itinerary
    except ImportError:
        import itinerary
    itinerary.purge(trip_id)
    trip_bookings.purge(trip_id)
    trip_expenses.purge(trip_id)
    trip_shopping.purge(trip_id)
    return True


# ---------- 清單 ----------

def _auto_items(trip: dict) -> list[dict]:
    """從這趟旅行自己的事實推出來的待辦，每一項都帶日期。"""
    items: list[dict] = []
    try:
        depart = date.fromisoformat(trip["depart_date"])
    except (TypeError, ValueError):
        return items
    back = None
    if trip["return_date"]:
        try:
            back = date.fromisoformat(trip["return_date"])
        except ValueError:
            back = None

    def add(key, label, kind, due, detail=None, order=100):
        items.append({"key": key, "label": label, "kind": kind,
                      "due_date": due.isoformat() if isinstance(due, date) else due,
                      "detail": detail, "sort_order": order})

    # --- 證件 ---
    visa = costs.visa_for_airport(trip["destination"])
    country = airports.country_of(trip["destination"]) or "目的地"
    add("passport", "確認護照效期至少還有 6 個月", "doc", depart - timedelta(days=45),
        f"多數國家（含{country}）要求入境時護照效期 6 個月以上。護照換發約需 4 個工作天。",
        order=5)
    if visa and visa["advance_required"]:
        lead = max(visa.get("apply_days_before") or 7, 7)
        add("visa", f"辦好{visa['label']}", "doc", depart - timedelta(days=lead),
            f"{visa['note']}（出處：{visa.get('source') or '—'}）", order=1)
    elif visa and visa["requirement"] not in ("home", "unknown"):
        add("visa_check", f"確認{visa['label']}條件", "doc", depart - timedelta(days=30),
            visa.get("note") or "", order=10)

    # --- 保險與錢 ---
    add("insurance", "買旅平險與不便險", "money", depart - timedelta(days=7),
        "班機延誤與行李延誤的理賠通常來自不便險，刷卡附贈的那份多半只有意外險。",
        order=20)
    profile = costs.city_profile(trip["city_code"] or trip["destination"])
    if profile:
        add("cash", "換一點當地現金", "money", depart - timedelta(days=5),
            f"{profile.get('transfer_label') or '機場交通'}與小店常常只收現金。", order=25)

    # --- 報到 ---
    add("checkin", "線上報到", "checkin", depart - timedelta(days=2),
        f"多數航空公司在起飛前約 {CHECKIN_HOURS_BEFORE} 小時開放；"
        "廉航常常更早，而且晚報到要收錢。", order=30)
    if back:
        add("checkin_return", "回程線上報到", "checkin", back - timedelta(days=2),
            "回程一樣要報到，很多人只記得去程。", order=31)

    # --- 住宿與訂位 ---
    # 每段住宿各自的免費取消、還沒訂的晚上、待確認的訂位，由 trip_bookings 生成。
    booked = trip_bookings.checklist_items(trip["id"])
    items.extend(booked)
    has_stay_deadline = any(i["key"].startswith("stay_cancel_") for i in booked)
    if trip.get("stay_free_cancel_until") and not has_stay_deadline:
        # 只填了期限、沒填住宿名稱的舊資料：沒有住宿列可以掛，照舊用 trip 上的欄位。
        try:
            deadline = date.fromisoformat(trip["stay_free_cancel_until"][:10])
            add("stay_cancel", "住宿免費取消的最後一天", "stay",
                deadline - timedelta(days=1),
                f"{trip['stay_free_cancel_until']} 之後就不能免費取消了。"
                "過期前再確認一次有沒有更便宜、或行程有沒有變。", order=2)
        except ValueError:
            pass

    # --- 交通 ---
    if profile and profile.get("transfer_label"):
        add("airport_transfer", f"查好機場到市區：{profile['transfer_label']}", "transport",
            depart - timedelta(days=3),
            f"約 {profile.get('transfer_min')} 分鐘，單程每人約 NT${round(profile['transfer'])}。"
            "有些票線上買比較便宜。", order=40)

    # --- 天氣與智慧打包行李（P2-1） ---
    shop_weight = 0.0
    try:
        shop_weight = float(trip_shopping.baggage_rollup(trip["id"]).get("shopping_weight_kg") or 0.0)
    except Exception:
        shop_weight = 0.0
    packing = preflight.smart_packing(
        trip["origin"], trip["destination"],
        trip["depart_date"], trip["return_date"],
        airline=trip.get("airline"),
        adults=trip.get("adults") or 1,
        city_code=trip.get("city_code") or trip["destination"],
        shopping_weight_kg=shop_weight,
    )
    items.extend(packing.get("items") or [])
    outlook = climate.outlook(trip["city_code"] or trip["destination"],
                              trip["depart_date"], trip["return_date"] or trip["depart_date"])
    if outlook.get("available") and outlook.get("sunset"):
        add("daylight", f"當地日落約 {outlook['sunset']}", "weather",
            depart - timedelta(days=7),
            "排戶外行程時把這個算進去 —— 天黑之後很多景點就沒得看了。", order=60)
    for risk in outlook.get("risks") or []:
        if risk.get("severity") == "high":
            add(f"risk_{risk['risk']}", f"注意{risk['label']}", "weather",
                depart - timedelta(days=14), f"{risk['note']}（出處：{risk.get('source')}）",
                order=15)

    # --- 當地活動 ---
    for item in events.during(trip["city_code"] or trip["destination"],
                              trip["depart_date"], trip["return_date"] or trip["depart_date"]):
        if item["tone"] == "warn":
            add(f"event_{item['name']}", f"當地有{item['name']}（{item['display']}）",
                "weather", depart - timedelta(days=21),
                f"{item['note']}（{item['impact_effect']}）", order=12)
        elif item["tone"] == "good" and item["kind"] in ("festival", "sports"):
            add(f"event_{item['name']}", f"剛好遇上{item['name']}（{item['display']}）",
                "custom", depart - timedelta(days=14), item.get("note"), order=70)

    # --- 出發當天 ---
    add("depart_day", "出發日：提早 3 小時到機場", "transport", depart,
        "國際線報到與安檢在旺季常常要一小時以上。", order=90)
    return items


def regenerate_checklist(trip_id: str) -> list[dict]:
    """重生成自動項目，保留使用者改過的與自己加的。

    `key` 唯一，所以是更新而不是堆疊 —— 一份改三次就有三份重複項目的清單，
    第四次就不會有人再打開了。
    """
    trip = get(trip_id)
    if not trip:
        return []
    generated = {item["key"]: item for item in _auto_items(trip)}
    with get_session() as session:
        existing = (session.query(TripChecklistItem)
                    .filter(TripChecklistItem.trip_id == trip_id).all())
        by_key = {row.key: row for row in existing}

        for key, item in generated.items():
            row = by_key.get(key)
            if row is None:
                session.add(TripChecklistItem(trip_id=trip_id, auto=1, **item))
            elif row.auto:
                row.label = item["label"]
                row.detail = item["detail"]
                row.due_date = item["due_date"]
                row.kind = item["kind"]
                row.sort_order = item["sort_order"]
        # 條件不再成立的自動項目（改了日期之後不再會冷了）要撤掉，
        # 但打過勾的留著 —— 那是做過的事的紀錄。
        for key, row in by_key.items():
            if row.auto and not row.done and key not in generated:
                session.delete(row)
        session.commit()
    return checklist(trip_id)


def checklist(trip_id: str) -> list[dict]:
    today = date.today()
    with get_session() as session:
        # 旅程結束之後不再有「逾期」：沒打勾的行前待辦是當時沒記得勾，不是現在要補的事。
        # 一趟回來的旅程掛著「逾期 34」，只會讓真正還沒出發那幾趟的逾期被看漏。
        trip = session.get(Trip, trip_id)
        ended = False
        if trip is not None:
            try:
                ended = date.fromisoformat(trip.return_date or trip.depart_date) < today
            except (TypeError, ValueError):
                ended = False
        rows = (session.query(TripChecklistItem)
                .filter(TripChecklistItem.trip_id == trip_id)
                .order_by(TripChecklistItem.due_date, TripChecklistItem.sort_order)
                .all())
        out = []
        for row in rows:
            overdue = False
            days_left = None
            if row.due_date:
                try:
                    due = date.fromisoformat(row.due_date)
                    days_left = (due - today).days
                    overdue = days_left < 0 and not row.done and not ended
                except ValueError:
                    pass
            out.append({
                "id": row.id, "key": row.key, "label": row.label, "detail": row.detail,
                "kind": row.kind, "due_date": row.due_date, "done": bool(row.done),
                "auto": bool(row.auto), "days_left": days_left, "overdue": overdue,
            })
    return out


def set_checklist_done(item_id: int, done: bool) -> bool:
    with get_session() as session:
        row = session.get(TripChecklistItem, item_id)
        if row is None:
            return False
        row.done = 1 if done else 0
        session.commit()
        return True


def add_checklist_item(trip_id: str, label: str, due_date: str | None = None,
                       detail: str | None = None) -> dict:
    with get_session() as session:
        row = TripChecklistItem(
            trip_id=trip_id, key=f"custom-{uuid.uuid4().hex[:8]}", label=label,
            detail=detail, kind="custom", due_date=due_date, auto=0, sort_order=200)
        session.add(row)
        session.commit()
        return {"id": row.id, "key": row.key, "label": row.label,
                "due_date": row.due_date, "done": False, "auto": False}


def delete_checklist_item(item_id: int) -> bool:
    with get_session() as session:
        row = session.get(TripChecklistItem, item_id)
        if row is None:
            return False
        session.delete(row)
        session.commit()
        return True


# ---------- 成本快照與整趟變化 ----------

def cost_now(trip_id: str, style: str = "standard") -> dict | None:
    trip = get(trip_id)
    if not trip:
        return None
    return trip_cost.estimate(
        trip["origin"], trip["destination"], trip["depart_date"], trip["return_date"],
        adults=trip["adults"], rooms=trip["rooms"], style=style,
        flight_twd=trip["booked_flight_twd"],
        airline=trip["airline"],
        stay_track_id=trip["stay_track_id"],
        overrides=trip["cost_overrides"],
        trip_type=trip.get("trip_type") or "roundtrip",
        open_jaw_return_origin=trip.get("open_jaw_return_origin"),
        multi_city=trip.get("multi_city"),
        trip_id=trip_id,
    )


def snapshot_cost(trip_id: str) -> dict | None:
    """把現在的總成本記一筆，讓「整趟變便宜多少」問得出來。"""
    cost = cost_now(trip_id)
    if not cost:
        return None
    flight = next((l["mid"] for l in cost["lines"] if l["key"] == "flight"), None)
    stay = next((l["mid"] for l in cost["lines"] if l["key"] == "stay"), None)
    other = cost["total"]["mid"] - (flight or 0) - (stay or 0)
    basis = ("observed" if cost["estimated_share"] < 15
             else "estimated" if cost["estimated_share"] > 70 else "mixed")
    with get_session() as session:
        session.add(TripCostSnapshot(
            trip_id=trip_id, flight_twd=flight, stay_twd=stay,
            other_twd=other, total_twd=cost["total"]["mid"], basis=basis))
        session.commit()
    return {"total_twd": cost["total"]["mid"], "flight_twd": flight,
            "stay_twd": stay, "basis": basis}


def cost_history(trip_id: str, limit: int = 90) -> list[dict]:
    with get_session() as session:
        rows = (session.query(TripCostSnapshot)
                .filter(TripCostSnapshot.trip_id == trip_id)
                .order_by(TripCostSnapshot.captured_at.desc())
                .limit(limit).all())
    return [
        {"captured_at": row.captured_at.isoformat() if row.captured_at else None,
         "flight_twd": row.flight_twd, "stay_twd": row.stay_twd,
         "other_twd": row.other_twd, "total_twd": row.total_twd, "basis": row.basis}
        for row in reversed(rows)
    ]


def cost_movement(trip_id: str) -> dict | None:
    """整趟成本自從上一次以來怎麼動的 —— 通知要說的那句話就是這個。

    「機票下降 NT$1,100，但住宿上漲 NT$900，整趟只便宜 NT$200」。少了後半句的
    通知會促成一個只看了一半證據的購買決定，那比不通知更糟。
    """
    history = cost_history(trip_id, limit=2)
    if len(history) < 2:
        return None
    previous, current = history[-2], history[-1]
    delta_total = (current["total_twd"] or 0) - (previous["total_twd"] or 0)
    delta_flight = (current["flight_twd"] or 0) - (previous["flight_twd"] or 0)
    delta_stay = (current["stay_twd"] or 0) - (previous["stay_twd"] or 0)
    return {
        "total_twd": current["total_twd"],
        "delta_total": round(delta_total),
        "delta_flight": round(delta_flight),
        "delta_stay": round(delta_stay),
        "line": _movement_line(delta_flight, delta_stay, delta_total),
        "direction": "down" if delta_total < 0 else "up" if delta_total > 0 else "flat",
    }


def _movement_line(flight: float, stay: float, total: float) -> str:
    def phrase(label, value):
        if abs(value) < 50:
            return None
        return f"{label}{'下降' if value < 0 else '上漲'} NT${abs(round(value)):,}"

    parts = [p for p in (phrase("機票", flight), phrase("住宿", stay)) if p]
    if not parts:
        return "整趟成本沒有明顯變化。"
    head = "，但".join(parts) if len(parts) == 2 and (flight < 0) != (stay < 0) \
        else "，".join(parts)
    if abs(total) < 200:
        return f"{head}，整趟只便宜 NT${abs(round(total)):,}，暫時不用急。" \
            if total < 0 else f"{head}，整趟幾乎沒變。"
    verb = "便宜" if total < 0 else "貴"
    return f"{head}，整趟{verb} NT${abs(round(total)):,}。"


def dashboard(trip_id: str, style: str = "standard") -> dict | None:
    """一趟旅程的完整頁面資料：倒數、清單、成本、天氣、當地活動。"""
    trip = get(trip_id)
    if not trip:
        return None
    city = trip["city_code"] or trip["destination"]
    tasks = checklist(trip_id)
    cost = cost_now(trip_id, style)
    return {
        "trip": trip,
        "checklist": tasks,
        "checklist_summary": {
            "total": len(tasks),
            "done": sum(1 for t in tasks if t["done"]),
            "overdue": sum(1 for t in tasks if t["overdue"]),
            "next": next((t for t in tasks if not t["done"]), None),
        },
        "cost": cost,
        "ledger": trip_expenses.summary(trip_id, cost=cost),
        "shopping": trip_shopping.list_items(trip_id),
        "stays": trip_bookings.stays(trip_id),
        "stay_coverage": trip_bookings.coverage(trip_id),
        "reservations": trip_bookings.reservations(trip_id),
        "reservation_kinds": trip_bookings.RESERVATION_KINDS,
        "cost_movement": cost_movement(trip_id),
        "weather": climate.outlook(city, trip["depart_date"],
                                   trip["return_date"] or trip["depart_date"]),
        "events": events.during(city, trip["depart_date"],
                                trip["return_date"] or trip["depart_date"]),
        "transfer": costs.city_profile(city),
    }
