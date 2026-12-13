"""訂好的東西：住哪幾晚、搭哪班車、幾點有訂位。

`trips` 一列只裝得下一間飯店跟一組去回程。這對「大阪四晚」是對的，對「大阪三晚
→ 京都兩晚」就是錯的 —— 而後者正是答案最重要的那種行程：排程器每天的第一段路
從飯店畫出去，只有一間飯店的時候，京都那兩天每天早上都從大阪出門，五十分鐘的
通勤沒有人訂過，畫面上卻每一段都有分鐘數，看起來完全正常。

所以這個模組做三件事：

    1. 多段住宿（trip_stays）與其他訂位（trip_reservations）的增刪改
    2. 住宿一改，**每一天的起點跟終點跟著換**（`sync_anchors`）——
       早上從前一晚住的地方出門，晚上回今晚住的地方
    3. 把它們說給其他模組聽：行前清單（每段住宿各自的免費取消期限、哪幾晚還沒
       訂）、當地行程的時間軸（那天幾點入住、幾點有訂位）

起點換了**不自動重排**。重排一天要查一次路線矩陣，那是錢，要由按下去的人決定花
（跟「幫我排」同一條規則）；這裡回傳哪幾天的起點換了，畫面去講。

`trips.stay_name` / `stay_free_cancel_until` / `booked_stay_twd` 保留成摘要，
由這裡回寫 —— iOS App 跟訊號只認得舊欄位，它們應該繼續讀到真的東西。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

try:
    from .database import get_session
    from .itinerary_models import ItineraryDay
    from .trip_models import Trip, TripReservation, TripStay
except ImportError:  # loaded via sys.path, which is how every entry point runs
    from database import get_session
    from itinerary_models import ItineraryDay
    from trip_models import Trip, TripReservation, TripStay

RESERVATION_KINDS = {
    "flight": "航班",
    "train": "火車",
    "bus": "巴士",
    "ferry": "船",
    "car": "租車",
    "taxi": "計程車",
    "restaurant": "餐廳",
    "activity": "活動",
    "other": "其他",
}
RESERVATION_STATUSES = ("pending", "confirmed", "cancelled")

# 同步只管這幾種起點。airport / custom 是使用者指定的，蓋掉它等於替他改主意。
# `stay` 是舊流程寫的（agent 從唯一那間住宿推出來的），有了 trip_stays 之後它就是
# 過期的同一份資訊；`city` 是「還沒選住宿」的暫定起點，本來就等著被換掉。
SYNCED_ANCHOR_KINDS = {"none", "city", "stay", "booked"}

_STAY_FIELDS = {
    "name", "checkin_date", "checkout_date", "checkin_time", "checkout_time",
    "address", "lat", "lon", "place_id", "confirmation", "platform", "price_twd",
    "free_cancel_until", "notes",
}
_RESERVATION_FIELDS = {
    "kind", "title", "start_at", "end_at", "from_name", "to_name", "location",
    "lat", "lon", "confirmation", "provider", "price_twd", "status", "notes",
}
# 舊客戶端（iOS App、PATCH /api/trips）還會送的住宿欄位。
LEGACY_STAY_FIELDS = ("stay_name", "stay_free_cancel_until", "booked_stay_twd")


def _utcnow():
    return datetime.now(timezone.utc)


def _iso_date(value) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _hhmm(value: str | None) -> str | None:
    """「2027-01-16 08:12」→「08:12」。只有日期就是沒有時間，不補 00:00。"""
    if not value or len(value) < 16:
        return None
    return value[11:16]


def _clean(fields: dict, allowed: set[str]) -> dict:
    out = {}
    for key, value in fields.items():
        if key not in allowed:
            continue
        if isinstance(value, str):
            value = value.strip() or None
        out[key] = value
    return out


# ---------- 序列化 ----------

def _serialize_stay(row: TripStay) -> dict:
    checkin, checkout = _iso_date(row.checkin_date), _iso_date(row.checkout_date)
    return {
        "id": row.id,
        "trip_id": row.trip_id,
        "name": row.name,
        "checkin_date": row.checkin_date,
        "checkout_date": row.checkout_date,
        "nights": (checkout - checkin).days if checkin and checkout else None,
        "checkin_time": row.checkin_time,
        "checkout_time": row.checkout_time,
        "address": row.address,
        "lat": row.lat,
        "lon": row.lon,
        "located": row.lat is not None and row.lon is not None,
        "place_id": row.place_id,
        "confirmation": row.confirmation,
        "platform": row.platform,
        "price_twd": row.price_twd,
        "free_cancel_until": row.free_cancel_until,
        "notes": row.notes,
        "source": row.source,
    }


def _serialize_reservation(row: TripReservation) -> dict:
    return {
        "id": row.id,
        "trip_id": row.trip_id,
        "kind": row.kind,
        "kind_label": RESERVATION_KINDS.get(row.kind, "其他"),
        "title": row.title,
        "start_at": row.start_at,
        "end_at": row.end_at,
        "date": row.start_at[:10] if row.start_at else None,
        "time": _hhmm(row.start_at),
        "end_time": _hhmm(row.end_at),
        "from_name": row.from_name,
        "to_name": row.to_name,
        "location": row.location,
        "lat": row.lat,
        "lon": row.lon,
        "confirmation": row.confirmation,
        "provider": row.provider,
        "price_twd": row.price_twd,
        "status": row.status,
        "notes": row.notes,
    }


# ---------- 住宿 ----------

def _adopt_legacy(session, trip: Trip) -> None:
    """舊資料只有 `trips.stay_name`：第一次被讀到時搬成一段住宿。

    在這裡做而不是在 migration 做，理由寫在 m026。搬過去之後摘要欄位由
    `_mirror` 接手，所以這段只會在「有名字、卻一段住宿都沒有」時發生一次 ——
    刪光住宿的時候 `_mirror` 會把名字一起清掉，免得被搬回來。
    """
    if not trip.stay_name:
        return
    exists = session.query(TripStay.id).filter(TripStay.trip_id == trip.id).first()
    if exists:
        return
    checkin = _iso_date(trip.depart_date)
    if checkin is None:
        return
    checkout = _iso_date(trip.return_date) or checkin + timedelta(days=1)
    if checkout <= checkin:
        checkout = checkin + timedelta(days=1)
    session.add(TripStay(
        trip_id=trip.id, name=trip.stay_name,
        checkin_date=checkin.isoformat(), checkout_date=checkout.isoformat(),
        free_cancel_until=trip.stay_free_cancel_until,
        price_twd=trip.booked_stay_twd, source="legacy",
    ))
    session.flush()


def _stay_rows(session, trip_id: str) -> list[TripStay]:
    return (session.query(TripStay).filter(TripStay.trip_id == trip_id)
            .order_by(TripStay.checkin_date, TripStay.id).all())


def stays(trip_id: str) -> list[dict]:
    with get_session() as session:
        trip = session.get(Trip, trip_id)
        if trip is None:
            return []
        _adopt_legacy(session, trip)
        session.commit()
        return [_serialize_stay(row) for row in _stay_rows(session, trip_id)]


def _validate_stay(data: dict) -> str | None:
    if not data.get("name"):
        return "住宿名稱是必填的"
    checkin, checkout = _iso_date(data.get("checkin_date")), _iso_date(data.get("checkout_date"))
    if checkin is None or checkout is None:
        return "入住與退房日期要用 2027-01-15 這種格式"
    if checkout <= checkin:
        return "退房日要晚於入住日（至少住一晚）"
    if (data.get("lat") is None) != (data.get("lon") is None):
        return "座標要經緯度一起給"
    return None


def add_stay(trip_id: str, **fields) -> dict:
    data = _clean(fields, _STAY_FIELDS)
    error = _validate_stay(data)
    if error:
        return {"error": error}
    with get_session() as session:
        trip = session.get(Trip, trip_id)
        if trip is None:
            return {"error": "找不到這趟旅程", "status": 404}
        _adopt_legacy(session, trip)
        row = TripStay(trip_id=trip_id, source="manual", **data)
        session.add(row)
        session.commit()
        created = _serialize_stay(row)
    return {"stay": created, **_after_stays_changed(trip_id)}


def update_stay(stay_id: int, **fields) -> dict:
    with get_session() as session:
        row = session.get(TripStay, stay_id)
        if row is None:
            return {"error": "找不到這段住宿", "status": 404}
        merged = {**_serialize_stay(row), **_clean(fields, _STAY_FIELDS)}
        error = _validate_stay(merged)
        if error:
            return {"error": error}
        for key in _STAY_FIELDS:
            if key in fields:
                setattr(row, key, merged[key])
        row.updated_at = _utcnow()
        session.commit()
        trip_id, updated = row.trip_id, _serialize_stay(row)
    return {"stay": updated, **_after_stays_changed(trip_id)}


def delete_stay(stay_id: int) -> dict:
    with get_session() as session:
        row = session.get(TripStay, stay_id)
        if row is None:
            return {"error": "找不到這段住宿", "status": 404}
        trip_id = row.trip_id
        session.delete(row)
        session.commit()
    return {"deleted": stay_id, **_after_stays_changed(trip_id)}


def _after_stays_changed(trip_id: str) -> dict:
    """住宿一改，摘要、每天的起點、行前清單全部跟著走。"""
    _mirror(trip_id)
    moved = sync_anchors(trip_id)
    try:
        from . import trips
    except ImportError:
        import trips
    trips.regenerate_checklist(trip_id)
    return {"anchors_changed": moved, "coverage": coverage(trip_id)}


def _mirror(trip_id: str) -> None:
    """把多段住宿收成 `trips` 上的三個舊欄位。

    名字用「→」串起來（App 的旅程卡只有一行）；免費取消取**最近一個還沒過期的**
    期限 —— 那是下一個要動作的日子，也是訊號跟清單以前讀的那個欄位的意思；
    金額有任何一段填了才加總，全部沒填就留空，不寫成 0。
    """
    today = date.today()
    with get_session() as session:
        trip = session.get(Trip, trip_id)
        if trip is None:
            return
        rows = _stay_rows(session, trip_id)
        if not rows:
            trip.stay_name = None
            trip.stay_free_cancel_until = None
            trip.booked_stay_twd = None
        else:
            trip.stay_name = " → ".join(row.name for row in rows)
            deadlines = sorted(row.free_cancel_until for row in rows if row.free_cancel_until)
            upcoming = [d for d in deadlines if (_iso_date(d) or today) >= today]
            trip.stay_free_cancel_until = (upcoming or deadlines or [None])[0]
            prices = [row.price_twd for row in rows if row.price_twd is not None]
            trip.booked_stay_twd = sum(prices) if prices else None
        trip.updated_at = _utcnow()
        session.commit()


def absorb_legacy_fields(trip_id: str, fields: dict) -> None:
    """舊客戶端 PATCH 了 `stay_name` 之類的欄位：轉成住宿列，再回寫摘要。

    一段住宿都沒有 → 建一段蓋住整趟；剛好一段 → 改那一段；超過一段 → 舊欄位
    表達不了是哪一段，**不猜**，摘要照多段的事實重寫。
    """
    touched = {k: fields[k] for k in LEGACY_STAY_FIELDS if fields.get(k) is not None}
    if not touched:
        return
    with get_session() as session:
        trip = session.get(Trip, trip_id)
        if trip is None:
            return
        rows = _stay_rows(session, trip_id)
        if not rows:
            _adopt_legacy(session, trip)
        elif len(rows) == 1:
            row = rows[0]
            if "stay_name" in touched:
                row.name = touched["stay_name"]
            if "stay_free_cancel_until" in touched:
                row.free_cancel_until = touched["stay_free_cancel_until"]
            if "booked_stay_twd" in touched:
                row.price_twd = touched["booked_stay_twd"]
            row.updated_at = _utcnow()
        session.commit()
    _mirror(trip_id)
    sync_anchors(trip_id)


def coverage(trip_id: str) -> dict:
    """哪幾晚有地方睡、哪幾晚沒有、哪幾晚訂了兩間。

    晚數照 [出發日, 回程日) 算。重疊不擋 —— 兩間房、或刻意多留一晚當備案都是真的
    —— 但要講出來，因為更常見的原因是日期打錯。
    """
    with get_session() as session:
        trip = session.get(Trip, trip_id)
        if trip is None:
            return {}
        rows = _stay_rows(session, trip_id)
        start, end = _iso_date(trip.depart_date), _iso_date(trip.return_date)
        stays_ = [(_iso_date(r.checkin_date), _iso_date(r.checkout_date), r.name) for r in rows]
    if start is None or end is None or end <= start:
        return {"nights": 0, "covered": 0, "gaps": [], "overlaps": [], "outside": []}
    nights = [start + timedelta(days=i) for i in range((end - start).days)]
    gaps, overlaps = [], []
    for night in nights:
        here = [name for a, b, name in stays_ if a and b and a <= night < b]
        if not here:
            gaps.append(night.isoformat())
        elif len(here) > 1:
            overlaps.append({"date": night.isoformat(), "stays": here})
    outside = sorted({name for a, b, name in stays_
                      if a and b and (a < start or b > end)})
    return {"nights": len(nights), "covered": len(nights) - len(gaps),
            "gaps": gaps, "overlaps": overlaps, "outside": outside}


def _night_of(rows: list[TripStay], night: date) -> TripStay | None:
    for row in rows:
        a, b = _iso_date(row.checkin_date), _iso_date(row.checkout_date)
        if a and b and a <= night < b:
            return row
    return None


def sync_anchors(trip_id: str) -> list[int]:
    """依住宿重寫每一天的起點與終點。回傳起點或終點真的換了的那幾天。

    第 D 天：早上從「D 前一晚住的地方」出門；抵達日沒有前一晚，就從當晚入住的
    那間出發（跟以前只有一間飯店時的行為一樣）。晚上回「D 當晚住的地方」——
    只有換飯店那天會跟起點不同，那天才寫終點，其餘留空讓排程照舊算回起點。

    沒有座標的住宿不當起點：一個只有名字的錨會讓排程以為今天沒有起點，比暫定的
    市中心更糟。它照樣列在住宿清單上，畫面會請使用者補定位。
    """
    try:
        from . import itinerary
    except ImportError:
        import itinerary
    itinerary.ensure_days(trip_id)
    changed: list[int] = []
    with get_session() as session:
        # 先用**全部**住宿決定「那一晚住哪」，再看那一間有沒有座標。反過來（先濾掉
        # 沒定位的）會讓前一晚住在沒定位的維也納，卻拿到今晚薩爾斯堡的飯店當早上的
        # 起點 —— 一個人不可能從今晚才要入住的飯店出門。
        rows = _stay_rows(session, trip_id)

        def located(stay):
            return stay if stay is not None and stay.lat is not None and stay.lon is not None else None

        days = (session.query(ItineraryDay).filter(ItineraryDay.trip_id == trip_id)
                .order_by(ItineraryDay.day_index).all())
        for day in days:
            if (day.start_anchor_kind or "none") not in SYNCED_ANCHOR_KINDS:
                continue
            today_ = _iso_date(day.date)
            if today_ is None:
                continue
            morning = located(_night_of(rows, today_ - timedelta(days=1))
                              or _night_of(rows, today_))
            evening = located(_night_of(rows, today_))
            before = (day.start_anchor_kind, day.start_anchor_name, day.start_anchor_lat,
                      day.start_anchor_lon, day.end_anchor_name, day.end_anchor_lat,
                      day.end_anchor_lon)
            if morning is not None:
                day.start_anchor_kind = "booked"
                day.start_anchor_name = morning.name
                day.start_anchor_lat, day.start_anchor_lon = morning.lat, morning.lon
            elif day.start_anchor_kind == "booked":
                # 那段住宿被刪了或日期挪走了。退回「沒有起點」，下一次「幫我排」
                # 會照舊補上暫定的市中心 —— 不留一間已經不住的飯店當起點。
                day.start_anchor_kind = "none"
                day.start_anchor_name = None
                day.start_anchor_lat = day.start_anchor_lon = None
            if evening is not None and morning is not None and evening.id != morning.id:
                day.end_anchor_name = evening.name
                day.end_anchor_lat, day.end_anchor_lon = evening.lat, evening.lon
            else:
                day.end_anchor_name = None
                day.end_anchor_lat = day.end_anchor_lon = None
            after = (day.start_anchor_kind, day.start_anchor_name, day.start_anchor_lat,
                     day.start_anchor_lon, day.end_anchor_name, day.end_anchor_lat,
                     day.end_anchor_lon)
            if after != before:
                changed.append(day.day_index)
        session.commit()
    return changed


# ---------- 訂位 ----------

def _validate_reservation(data: dict) -> str | None:
    if not data.get("title"):
        return "訂位要有個名字（例：新幹線 東京→京都）"
    if data.get("kind") and data["kind"] not in RESERVATION_KINDS:
        return f"不認得的類型：{data['kind']}"
    if data.get("status") and data["status"] not in RESERVATION_STATUSES:
        return f"不認得的狀態：{data['status']}"
    for key in ("start_at", "end_at"):
        value = data.get(key)
        if value and _iso_date(value) is None:
            return "時間要用 2027-01-16 08:12 這種格式（當地時間）"
    if data.get("start_at") and data.get("end_at") and data["end_at"] < data["start_at"]:
        return "結束時間早於開始時間"
    return None


def reservations(trip_id: str, include_cancelled: bool = True) -> list[dict]:
    with get_session() as session:
        query = session.query(TripReservation).filter(TripReservation.trip_id == trip_id)
        if not include_cancelled:
            query = query.filter(TripReservation.status != "cancelled")
        rows = query.all()
        out = [_serialize_reservation(row) for row in rows]
    # 沒有時間的排最後：它們是「訂了，但還不知道幾點」，不是「最早的那一個」。
    out.sort(key=lambda r: (r["start_at"] is None, r["start_at"] or "", r["id"]))
    return out


def add_reservation(trip_id: str, **fields) -> dict:
    data = _clean(fields, _RESERVATION_FIELDS)
    data.setdefault("kind", "other")
    data.setdefault("status", "confirmed")
    error = _validate_reservation(data)
    if error:
        return {"error": error}
    with get_session() as session:
        if session.get(Trip, trip_id) is None:
            return {"error": "找不到這趟旅程", "status": 404}
        row = TripReservation(trip_id=trip_id, **data)
        session.add(row)
        session.commit()
        created = _serialize_reservation(row)
    _regenerate(trip_id)
    return {"reservation": created}


def update_reservation(reservation_id: int, **fields) -> dict:
    with get_session() as session:
        row = session.get(TripReservation, reservation_id)
        if row is None:
            return {"error": "找不到這筆訂位", "status": 404}
        current = {k: getattr(row, k) for k in _RESERVATION_FIELDS}
        merged = {**current, **_clean(fields, _RESERVATION_FIELDS)}
        error = _validate_reservation(merged)
        if error:
            return {"error": error}
        for key in _RESERVATION_FIELDS:
            if key in fields:
                setattr(row, key, merged[key])
        row.updated_at = _utcnow()
        session.commit()
        trip_id, updated = row.trip_id, _serialize_reservation(row)
    _regenerate(trip_id)
    return {"reservation": updated}


def delete_reservation(reservation_id: int) -> dict:
    with get_session() as session:
        row = session.get(TripReservation, reservation_id)
        if row is None:
            return {"error": "找不到這筆訂位", "status": 404}
        trip_id = row.trip_id
        session.delete(row)
        session.commit()
    _regenerate(trip_id)
    return {"deleted": reservation_id}


def _regenerate(trip_id: str) -> None:
    try:
        from . import trips
    except ImportError:
        import trips
    trips.regenerate_checklist(trip_id)


def purge(trip_id: str) -> None:
    """旅程被刪時清掉它的住宿與訂位。CASCADE 在 SQLite 沒開，見 itinerary.purge。"""
    with get_session() as session:
        for model in (TripStay, TripReservation):
            session.query(model).filter(model.trip_id == trip_id).delete(
                synchronize_session=False)
        session.commit()


# ---------- 給其他模組 ----------

def checklist_items(trip_id: str) -> list[dict]:
    """行前清單裡跟訂位有關的項目。格式跟 `trips._auto_items` 的 add() 一樣。

    每一段住宿各自一個免費取消期限（key 帶 id，才不會兩段互相覆蓋）；還沒訂到的
    晚上一項（已經登記過住宿時才算）；狀態還是「待確認」的訂位各一項。沒有依據的
    不生成。
    """
    items: list[dict] = []
    with get_session() as session:
        trip = session.get(Trip, trip_id)
        if trip is None:
            return items
        depart = _iso_date(trip.depart_date)
    stay_rows = stays(trip_id)
    for stay in stay_rows:
        deadline = _iso_date(stay["free_cancel_until"])
        if deadline is None:
            continue
        items.append({
            "key": f"stay_cancel_{stay['id']}",
            "label": f"{stay['name']}：免費取消的最後一天",
            "kind": "stay", "due_date": (deadline - timedelta(days=1)).isoformat(),
            "detail": (f"{stay['free_cancel_until']} 之後就不能免費取消了。"
                       "過期前再確認一次有沒有更便宜、或行程有沒有變。"),
            "sort_order": 2,
        })
    # 一段都還沒登記的時候不提：那可能是訂在別處、只是沒填進來，一張每趟都在
    # 喊「沒訂住宿」的清單很快就會被忽略。已經填了一段，剩下沒填的那幾晚才是
    # 真的漏掉的訊號（大阪三晚訂了，京都兩晚還沒）。
    gaps = (coverage(trip_id).get("gaps") or []) if stay_rows else []
    if gaps and depart:
        shown = "、".join(g[5:].replace("-", "/") for g in gaps[:5])
        more = f" 等 {len(gaps)} 晚" if len(gaps) > 5 else ""
        items.append({
            "key": "stay_gap",
            "label": f"還有 {len(gaps)} 晚沒訂住宿",
            "kind": "stay", "due_date": (depart - timedelta(days=21)).isoformat(),
            "detail": f"{shown}{more} 還沒有住宿。熱門日期越晚訂越貴，也越難選到好位置。",
            "sort_order": 3,
        })
    for res in reservations(trip_id, include_cancelled=False):
        if res["status"] != "pending":
            continue
        when = _iso_date(res["start_at"])
        due = (when - timedelta(days=7)) if when else (depart - timedelta(days=7) if depart else None)
        items.append({
            "key": f"reservation_confirm_{res['id']}",
            "label": f"確認訂位：{res['title']}",
            "kind": "transport" if res["kind"] in ("flight", "train", "bus", "ferry", "car", "taxi")
            else "custom",
            "due_date": due.isoformat() if due else None,
            "detail": "這筆還是「待確認」。收到確認信後改成已確認，這一項就會消失。",
            "sort_order": 35,
        })
    return items


def cancel_deadlines(trip_id: str) -> list[dict]:
    """每一段住宿的免費取消期限 —— 訊號用。"""
    return [{"name": s["name"], "deadline": s["free_cancel_until"], "stay_id": s["id"]}
            for s in stays(trip_id) if s["free_cancel_until"]]


def day_bookings(trip_id: str) -> dict[str, list[dict]]:
    """每一天時間軸上「已經訂了、時間固定」的事：{date: [entry, ...]}。

    主航班從 `trips` 讀（它不在 trip_reservations 裡），入住／退房從住宿讀，其他
    從訂位讀。取消的不列。同一天照時間排（沒時間的見 `_timeline_key`）。
    """
    out: dict[str, list[dict]] = {}

    def add(day: str | None, entry: dict):
        if day:
            out.setdefault(day, []).append(entry)

    with get_session() as session:
        trip = session.get(Trip, trip_id)
        if trip is None:
            return out
        return_origin = getattr(trip, "open_jaw_return_origin", None)
        out_label = (f"去程航班（{trip.origin} → {trip.destination}）"
                     if return_origin and return_origin != trip.destination
                     else "去程航班")
        in_label = (f"回程航班（{return_origin} → {trip.origin}）"
                    if return_origin and return_origin != trip.destination
                    else "回程航班")
        flights = [("outbound", trip.outbound_dep, trip.outbound_arr, out_label),
                   ("inbound", trip.inbound_dep, trip.inbound_arr, in_label)]
        airline = trip.airline
    for key, dep, arr, label in flights:
        if not dep:
            continue
        title = f"{label}{f'（{airline}）' if airline else ''}"
        add(dep[:10], {"type": "flight", "id": key, "kind": "flight", "title": title,
                       "time": _hhmm(dep),
                       "detail": f"抵達 {_hhmm(arr) or arr[:16]}" if arr else None})
    for stay in stays(trip_id):
        add(stay["checkin_date"], {
            "type": "checkin", "id": stay["id"], "kind": "stay",
            "title": f"入住 {stay['name']}", "time": stay["checkin_time"],
            "detail": None if stay["located"] else "還沒定位，路線不會從這裡算"})
        add(stay["checkout_date"], {
            "type": "checkout", "id": stay["id"], "kind": "stay",
            "title": f"退房 {stay['name']}", "time": stay["checkout_time"], "detail": None})
    for res in reservations(trip_id, include_cancelled=False):
        place = (f"{res['from_name']} → {res['to_name']}"
                 if res["from_name"] or res["to_name"] else res["location"])
        add(res["date"], {
            "type": "reservation", "id": res["id"], "kind": res["kind"],
            "title": res["title"], "time": res["time"],
            "detail": " · ".join(x for x in (place, res["confirmation"] and
                                             f"確認碼 {res['confirmation']}") if x) or None,
            "pending": res["status"] == "pending"})
    for entries in out.values():
        entries.sort(key=_timeline_key)
    return out


def _timeline_key(entry: dict) -> str:
    """當天的排序位置。沒填時間的入住／退房不排到最後：

    換飯店那天，「退房 大阪飯店」排在 19:00 晚餐後面讀起來就是錯的。沒填時間的退房
    排最前面、入住排在下午三點的位置 —— **只影響順序**，畫面上的時間仍然是「—」，
    不替使用者編一個入住時間。其他沒時間的排最後。
    """
    if entry["time"]:
        return entry["time"]
    if entry["type"] == "checkout":
        return ""
    if entry["type"] == "checkin":
        return "15:00"
    return "99:99"


# ---------- Multi-city / Open-Jaw 城市歸屬 ----------

def city_for_day(trip: dict, day: dict, trip_stays: list[dict] | None = None) -> str | None:
    """Resolve the effective city_code / airport for one itinerary day."""
    day_date = day.get("date")
    day_index = day.get("day_index")
    segments = trip.get("multi_city") or []
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        seg_days = seg.get("days")
        if isinstance(seg_days, list) and day_index in seg_days:
            return seg.get("city_code") or seg.get("airport") or seg.get("city")
        c_in, c_out = seg.get("checkin") or seg.get("start_date"), seg.get("checkout") or seg.get("end_date")
        if day_date and c_in and c_out and c_in <= day_date < c_out:
            return seg.get("city_code") or seg.get("airport") or seg.get("city")
        if day_date and c_in and not c_out and day_date >= c_in:
            return seg.get("city_code") or seg.get("airport") or seg.get("city")
    # If open-jaw return origin is set and this is the final departure day with no multi-city segment
    if (
        trip.get("open_jaw_return_origin")
        and trip.get("return_date")
        and day_date == trip.get("return_date")
    ):
        if trip_stays:
            prev_day = (_iso_date(day_date) - timedelta(days=1)).isoformat() if _iso_date(day_date) else None
            has_stay_here = any(
                s.get("checkin_date") and s.get("checkout_date")
                and (s["checkin_date"] <= day_date < s["checkout_date"]
                     or (prev_day and s["checkin_date"] <= prev_day < s["checkout_date"]))
                for s in trip_stays
            )
            if not has_stay_here:
                return trip.get("open_jaw_return_origin")
    return trip.get("city_code") or trip.get("destination")


# ---------- 對話工具包裝（P0-7） ----------

def manage_trip_stay(
    action: str,
    stay_id: int,
    name: str | None = None,
    checkin_date: str | None = None,
    checkout_date: str | None = None,
    price_twd: float | None = None,
    free_cancel_until: str | None = None,
    address: str | None = None,
    lat: float | None = None,
    lon: float | None = None,
    confirmation: str | None = None,
    platform: str | None = None,
    notes: str | None = None,
) -> dict:
    """Update or delete an existing booked stay segment (re-syncing day anchors)."""
    act = (action or "").strip().lower()
    if act == "delete":
        res = delete_stay(int(stay_id))
        if res.get("error"):
            return res
        return {"ok": True, **res}
    if act == "update":
        patch = {
            k: v for k, v in {
                "name": name, "checkin_date": checkin_date, "checkout_date": checkout_date,
                "price_twd": price_twd, "free_cancel_until": free_cancel_until,
                "address": address, "lat": lat, "lon": lon,
                "confirmation": confirmation, "platform": platform, "notes": notes,
            }.items() if v is not None
        }
        if not patch:
            return {"error": "update 至少要提供一個要修改的欄位"}
        res = update_stay(int(stay_id), **patch)
        if res.get("error"):
            return res
        return {"ok": True, **res}
    return {"error": "action 只能是 update 或 delete"}


def manage_trip_reservation(
    action: str,
    reservation_id: int,
    title: str | None = None,
    start_at: str | None = None,
    end_at: str | None = None,
    status: str | None = None,
    price_twd: float | None = None,
    kind: str | None = None,
    from_name: str | None = None,
    to_name: str | None = None,
    location: str | None = None,
    confirmation: str | None = None,
    provider: str | None = None,
    notes: str | None = None,
) -> dict:
    """Update or delete an existing reservation."""
    act = (action or "").strip().lower()
    if act == "delete":
        res = delete_reservation(int(reservation_id))
        if res.get("error"):
            return res
        return {"ok": True, **res}
    if act == "update":
        patch = {
            k: v for k, v in {
                "title": title, "start_at": start_at, "end_at": end_at,
                "status": status, "price_twd": price_twd, "kind": kind,
                "from_name": from_name, "to_name": to_name, "location": location,
                "confirmation": confirmation, "provider": provider, "notes": notes,
            }.items() if v is not None
        }
        if not patch:
            return {"error": "update 至少要提供一個要修改的欄位"}
        res = update_reservation(int(reservation_id), **patch)
        if res.get("error"):
            return res
        return {"ok": True, **res}
    return {"error": "action 只能是 update 或 delete"}


TOOL_SPECS = [
    {
        "schema": {
            "type": "function",
            "function": {
                "name": "manage_trip_stay",
                "description": "修改或刪除旅程中已登記的一段住宿，改完自動重新同步每天行程起點與行前清單。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["update", "delete"]},
                        "stay_id": {"type": "integer", "description": "住宿段落 id"},
                        "name": {"type": "string"},
                        "checkin_date": {"type": "string", "description": "YYYY-MM-DD"},
                        "checkout_date": {"type": "string", "description": "YYYY-MM-DD"},
                        "price_twd": {"type": "number"},
                        "free_cancel_until": {"type": "string", "description": "YYYY-MM-DD"},
                        "address": {"type": "string"},
                        "lat": {"type": "number"},
                        "lon": {"type": "number"},
                        "confirmation": {"type": "string"},
                        "platform": {"type": "string"},
                        "notes": {"type": "string"},
                    },
                    "required": ["action", "stay_id"],
                },
            },
        },
        "impl": manage_trip_stay,
        "label": "編修旅程住宿",
        "mutating": True,
    },
    {
        "schema": {
            "type": "function",
            "function": {
                "name": "manage_trip_reservation",
                "description": "修改或刪除旅程中的交通、餐廳、門票等訂位紀錄。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["update", "delete"]},
                        "reservation_id": {"type": "integer", "description": "訂位 id"},
                        "title": {"type": "string"},
                        "start_at": {"type": "string", "description": "YYYY-MM-DD HH:MM"},
                        "end_at": {"type": "string", "description": "YYYY-MM-DD HH:MM"},
                        "status": {"type": "string", "enum": list(RESERVATION_STATUSES)},
                        "price_twd": {"type": "number"},
                        "kind": {"type": "string", "enum": list(RESERVATION_KINDS.keys())},
                        "from_name": {"type": "string"},
                        "to_name": {"type": "string"},
                        "location": {"type": "string"},
                        "confirmation": {"type": "string"},
                        "provider": {"type": "string"},
                        "notes": {"type": "string"},
                    },
                    "required": ["action", "reservation_id"],
                },
            },
        },
        "impl": manage_trip_reservation,
        "label": "編修旅程訂位",
        "mutating": True,
    },
]
