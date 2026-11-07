"""把旅程匯出成行事曆（iCalendar / .ics）。

App 裡的行程只有打開 App 才看得到；行事曆是出發前一週、在機場、在旅館早上
真的會打開的那個東西。所以把訂好的事全部寫進一份 .ics：航班、住宿、訂位、
排好的當地行程、還沒做的行前待辦。可以下載一次匯入，也可以訂閱（webcal://）
讓它跟著改。

**時間一律寫成 floating time（沒有時區）。** 這個 App 存的時間全部是「當地牆上
時鐘」的字串（見 trip_models.Trip.outbound_dep），沒有時區資訊。寫成 floating，
行事曆就照字面顯示：手機在京都時 10:15 的新幹線就是 10:15。硬套台北時區反而會
在你人到日本之後整份往前推一小時。代價是去程航班的起訖跨時區，長度會差一個時差
—— 描述裡會講「時間皆為當地時間」。

UID 用 trip id ＋ 類型 ＋ 列 id 組成，同一個東西每次匯出都是同一個 UID，
訂閱的行事曆才會「更新那一筆」而不是「多一筆」。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

try:
    from . import itinerary, trip_bookings, trips
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import itinerary
    import trip_bookings
    import trips

PRODID = "-//FlightClaw//Trip Calendar//ZH-TW"
_DOMAIN = "flightclaw"


# ---------- RFC 5545 基本功 ----------

def _escape(text: str | None) -> str:
    text = (text or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return text.replace("\r\n", "\\n").replace("\n", "\\n")


def _fold(line: str) -> str:
    """一行最多 75 個位元組（不是字元）。中文一個字三個位元組，照字元切會切壞。"""
    out, current, size = [], "", 0
    for ch in line:
        width = len(ch.encode("utf-8"))
        limit = 75 if not out else 74          # 續行開頭有一個空白
        if size + width > limit:
            out.append(current)
            current, size = ch, width
        else:
            current += ch
            size += width
    out.append(current)
    return "\r\n ".join(out)


def _local(value: str | None) -> str | None:
    """「2027-01-16 08:12」→「20270116T081200」（floating）。只有日期回 None。"""
    if not value or len(value) < 16:
        return None
    try:
        dt = datetime.strptime(value[:16].replace("T", " "), "%Y-%m-%d %H:%M")
    except ValueError:
        return None
    return dt.strftime("%Y%m%dT%H%M%S")


def _day(value: str | date | None) -> str | None:
    if not value:
        return None
    try:
        d = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
    except ValueError:
        return None
    return d.strftime("%Y%m%d")


def _next_day(value: str | None) -> str | None:
    try:
        return _day(date.fromisoformat(str(value)[:10]) + timedelta(days=1))
    except ValueError:
        return None


def _event(uid: str, summary: str, *, start: str | None, end: str | None = None,
           all_day: bool = False, description: str | None = None,
           location: str | None = None, geo: tuple | None = None,
           stamp: str) -> list[str]:
    if not start:
        # 日期打錯的那一筆不寫進去，而不是寫出一個「DTSTART:None」讓整份檔案
        # 在某些行事曆裡匯入失敗。
        return []
    lines = ["BEGIN:VEVENT", f"UID:{uid}@{_DOMAIN}", f"DTSTAMP:{stamp}"]
    if all_day:
        lines.append(f"DTSTART;VALUE=DATE:{start}")
        lines.append(f"DTEND;VALUE=DATE:{end or start}")
    else:
        lines.append(f"DTSTART:{start}")
        # 結束早於開始（跨換日線的航班、打錯字）就不寫結束，給一小時 ——
        # 一個負長度的事件在某些行事曆會整筆不顯示。
        if end and end > start:
            lines.append(f"DTEND:{end}")
        else:
            lines.append("DURATION:PT1H")
    lines.append(f"SUMMARY:{_escape(summary)}")
    if description:
        lines.append(f"DESCRIPTION:{_escape(description)}")
    if location:
        lines.append(f"LOCATION:{_escape(location)}")
    if geo and geo[0] is not None and geo[1] is not None:
        lines.append(f"GEO:{geo[0]:.6f};{geo[1]:.6f}")
    lines.append("END:VEVENT")
    return lines


# ---------- 一趟旅程的事件 ----------

def trip_events(trip_id: str, *, items: bool = True, todos: bool = True,
                stamp: str | None = None) -> list[str]:
    trip = trips.get(trip_id)
    if not trip:
        return []
    stamp = stamp or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    tid = trip["id"]
    name = trip["name"]
    lines: list[str] = []

    # 整趟一條，跨出發到回程（含回程那天）。
    back = trip["return_date"] or trip["depart_date"]
    lines += _event(f"{tid}-trip", f"✈ {name}", start=_day(trip["depart_date"]),
                    end=_next_day(back), all_day=True, stamp=stamp,
                    description=f"{trip['origin_label']} → {trip['destination_label']}"
                                f"，{trip['adults']} 人。時間皆為當地時間。")

    for key, dep, arr, label in (("outbound", trip["outbound_dep"], trip["outbound_arr"], "去程"),
                                 ("inbound", trip["inbound_dep"], trip["inbound_arr"], "回程")):
        start = _local(dep)
        if not start:
            continue
        detail = [f"{label}航班"]
        if trip.get("airline_zh"):
            detail.append(trip["airline_zh"])
        if trip.get("pnr"):
            detail.append(f"訂位代號 {trip['pnr']}")
        if key == "outbound" and trip.get("outbound_terminal"):
            detail.append(f"航廈 {trip['outbound_terminal']}")
        route = (f"{trip['origin']} → {trip['destination']}" if key == "outbound"
                 else f"{trip['destination']} → {trip['origin']}")
        lines += _event(f"{tid}-flight-{key}", f"✈ {label} {route}", start=start,
                        end=_local(arr), stamp=stamp,
                        description="，".join(detail) + "。起飛與抵達都是各自的當地時間。")

    for stay in trip_bookings.stays(tid):
        detail = [f"{stay['nights']} 晚"]
        if stay["checkin_time"]:
            detail.append(f"入住 {stay['checkin_time']}")
        if stay["checkout_time"]:
            detail.append(f"退房 {stay['checkout_time']}")
        if stay["confirmation"]:
            detail.append(f"確認碼 {stay['confirmation']}")
        if stay["free_cancel_until"]:
            detail.append(f"免費取消到 {stay['free_cancel_until']}")
        lines += _event(f"{tid}-stay-{stay['id']}", f"🏨 {stay['name']}",
                        start=_day(stay["checkin_date"]), end=_day(stay["checkout_date"]),
                        all_day=True, stamp=stamp, description="，".join(detail),
                        location=stay["address"], geo=(stay["lat"], stay["lon"]))

    for res in trip_bookings.reservations(tid, include_cancelled=False):
        if not res["start_at"]:
            continue
        title = res["title"] + ("（待確認）" if res["status"] == "pending" else "")
        place = (f"{res['from_name'] or '?'} → {res['to_name'] or '?'}"
                 if res["from_name"] or res["to_name"] else res["location"])
        detail = [res["kind_label"]]
        if res["confirmation"]:
            detail.append(f"確認碼 {res['confirmation']}")
        if res["provider"]:
            detail.append(res["provider"])
        if res["notes"]:
            detail.append(res["notes"])
        timed = _local(res["start_at"])
        lines += _event(f"{tid}-res-{res['id']}", title,
                        start=timed or _day(res["start_at"]),
                        end=_local(res["end_at"]) if timed else _next_day(res["start_at"]),
                        all_day=not timed, stamp=stamp, description="，".join(detail),
                        location=place, geo=(res["lat"], res["lon"]))

    if items:
        plan = itinerary.plan(tid) or {"days": []}
        for day in plan["days"]:
            if not day.get("date"):
                continue
            for item in day["items"]:
                if not item.get("planned_start"):
                    continue
                start = _local(f"{day['date']} {item['planned_start']}")
                end = (_local(f"{day['date']} {item['planned_end']}")
                       if item.get("planned_end") else None)
                lines += _event(f"{tid}-item-{item['id']}", item["name"], start=start, end=end,
                                stamp=stamp, description=f"Day {day['day_index']}",
                                location=item.get("address"),
                                geo=(item.get("lat"), item.get("lon")))

    if todos:
        # 待辦寫成全天事件而不是 VTODO：iOS／Google 行事曆訂閱都不顯示 VTODO。
        for task in trips.checklist(tid):
            if task["done"] or not task["due_date"]:
                continue
            lines += _event(f"{tid}-todo-{task['id']}", f"☐ {task['label']}",
                            start=_day(task["due_date"]), end=_next_day(task["due_date"]),
                            all_day=True, stamp=stamp, description=task.get("detail"))
    return lines


def _calendar(name: str, events: list[str]) -> str:
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:{PRODID}", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", f"X-WR-CALNAME:{_escape(name)}", *events, "END:VCALENDAR"]
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"


def trip_ics(trip_id: str, *, items: bool = True, todos: bool = True) -> str | None:
    trip = trips.get(trip_id)
    if not trip:
        return None
    return _calendar(f"FlightClaw｜{trip['name']}",
                     trip_events(trip_id, items=items, todos=todos))


def all_trips_ics(*, items: bool = True, todos: bool = True) -> str:
    """所有還沒結束的旅程，一份訂閱就夠。"""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    events: list[str] = []
    for trip in trips.listing():
        events += trip_events(trip["id"], items=items, todos=todos, stamp=stamp)
    return _calendar("FlightClaw 旅程", events)
