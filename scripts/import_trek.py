#!/usr/bin/env python3
"""把 TREK（trek-local）的一趟旅程匯入 Flight Claw。

    python scripts/import_trek.py --list
    python scripts/import_trek.py --trip 1 --dry-run
    python scripts/import_trek.py --trip 1 [--replace]

TREK 的資料庫只用唯讀模式打開，不會改到它。

對應方式（理由見 DESIGN-bookings.md / DESIGN-expenses.md）：

    trips                        → trips（去回程航班從 type=flight 的訂位帶上來）
    day_accommodations           → trip_stays（日期從 start/end day 換成入住／退房日）
    budget_items(accommodation)  → 對到的那段住宿的 price_twd；只在預算裡出現、
                                   名稱帶日期區間的，建成一段沒有座標的住宿
    reservations                 → trip_reservations（hotel 類與主航班略過，跟上面重複）
                                   TREK 的參考價寫進備註，不當成已付的錢
    day_assignments + places     → itinerary_items，**保留 TREK 排好的時間，不重排**
                                   （重排要查 Google 路線，那是錢，也會蓋掉使用者自己排的時間）
    days.title / notes / day_notes → 當天備註；區域標籤取當晚住的城市，「A↔B」是當日來回
    budget_items（其他）          → trip_expenses（原幣別、原日期）

重跑會建立第二份；要覆蓋上一次匯入的請加 --replace（用 notes 裡的 [TREK#id] 找）。
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))  # env_config
sys.path.insert(0, str(ROOT / "flightclaw"))

DEFAULT_TREK_DB = ROOT.parent / "trek-local" / "server" / "data" / "travel.db"

RES_KIND = {
    "train": "train", "bus": "bus", "ferry": "ferry", "taxi": "taxi", "car": "car",
    "transit": "bus", "restaurant": "restaurant", "tour": "activity", "event": "activity",
    "flight": "flight", "other": "other",
}
TRANSPORT = {"train", "bus", "ferry", "taxi", "car", "flight"}
PLACE_KIND = {
    "Restaurant": "food", "Bar/Cafe": "food", "Attraction": "sight", "Activity": "activity",
    "Shopping": "shop", "Nature": "sight", "Beach": "sight", "Other": "sight",
}
BUDGET_CATEGORY = {
    "accommodation": "stay", "activities": "activity", "sightseeing": "activity",
    "food": "food", "transport": "transport", "fees": "other",
}


def trek_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _meta(raw) -> dict:
    """TREK 的 metadata 有時是 JSON，有時是被再包一層字串的 JSON。"""
    value = raw
    for _ in range(2):
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                return {}
    return value if isinstance(value, dict) else {}


def _wall(value: str | None) -> str | None:
    """「2026-10-24T07:34」→「2026-10-24 07:34」；只有日期就原樣。"""
    if not value:
        return None
    return value.replace("T", " ")[:16]


def _clean_title(title: str | None) -> str:
    return re.sub(r"\s*週[一二三四五六日]\s*$", "", (title or "").replace("\n", " ")).strip()


def _stay_city(name: str) -> str:
    return name.split("住宿")[0].strip() if "住宿" in name else name.split("｜")[0].strip()


def load(conn: sqlite3.Connection, trip_id: int) -> dict:
    trip = conn.execute("select * from trips where id=?", (trip_id,)).fetchone()
    if trip is None:
        raise SystemExit(f"TREK 裡沒有 trip {trip_id}")
    days = conn.execute("select * from days where trip_id=? order by day_number", (trip_id,)).fetchall()
    day_by_id = {d["id"]: d for d in days}
    return {
        "trip": trip,
        "days": days,
        "day_by_id": day_by_id,
        "accommodations": conn.execute(
            """select a.*, p.name, p.lat, p.lng, p.address from day_accommodations a
               left join places p on p.id = a.place_id where a.trip_id=?""", (trip_id,)).fetchall(),
        "reservations": conn.execute(
            "select * from reservations where trip_id=? order by reservation_time", (trip_id,)).fetchall(),
        "assignments": conn.execute(
            """select a.*, p.name, p.lat, p.lng, p.address, p.duration_minutes, p.notes as place_notes,
                      p.description, p.google_place_id, p.stop_type,
                      (select name from categories c where c.id = p.category_id) as category
               from day_assignments a join places p on p.id = a.place_id
               where a.day_id in (select id from days where trip_id=?)
               order by a.day_id, a.order_index""", (trip_id,)).fetchall(),
        "budget": conn.execute(
            "select * from budget_items where trip_id=? order by sort_order, id", (trip_id,)).fetchall(),
        "day_notes": conn.execute(
            "select * from day_notes where trip_id=? order by day_id, sort_order, time", (trip_id,)).fetchall(),
        "members": conn.execute(
            "select count(*) from trip_members where trip_id=?", (trip_id,)).fetchone()[0],
    }


# ---------- 轉換 ----------

def plan_stays(data: dict) -> tuple[list[dict], list]:
    """TREK 的住宿＋預算裡的住宿費用 → Flight Claw 的住宿段落。回傳 (stays, 沒用掉的預算列)。"""
    year = data["trip"]["start_date"][:4]
    budget_stays = [b for b in data["budget"] if b["category"] == "accommodation"]
    used: set[int] = set()
    stays = []

    def date_of(budget_row) -> tuple[str, str] | None:
        m = re.search(r"(\d{1,2})/(\d{1,2})\s*[-–~]\s*(\d{1,2})/(\d{1,2})", budget_row["name"])
        if not m:
            return None
        a = date(int(year), int(m[1]), int(m[2]))
        b = date(int(year), int(m[3]), int(m[4]))
        return a.isoformat(), b.isoformat()

    for acc in data["accommodations"]:
        checkin = data["day_by_id"][acc["start_day_id"]]["date"]
        checkout = data["day_by_id"][acc["end_day_id"]]["date"]
        city = _stay_city(acc["name"] or "")
        match = None
        for b in budget_stays:
            if b["id"] in used or not b["name"].startswith(city):
                continue
            span = date_of(b)
            if span is None or span[0] == checkin:
                match = b
                if span:  # 日期對上的最優先
                    break
        if match:
            used.add(match["id"])
        notes = [x for x in (acc["notes"], match["note"] if match else None,
                             match["name"] if match and "付" in match["name"] else None) if x]
        stays.append({
            "name": (acc["name"] or "住宿").strip(), "checkin_date": checkin, "checkout_date": checkout,
            "checkin_time": acc["check_in"] or None, "checkout_time": acc["check_out"] or None,
            "address": acc["address"], "lat": acc["lat"], "lon": acc["lng"],
            "confirmation": acc["confirmation"] or None,
            "price_twd": _twd(match) if match else None,
            "notes": "；".join(notes) or None,
        })
    for b in budget_stays:
        if b["id"] in used:
            continue
        span = date_of(b)
        if span is None:
            continue
        used.add(b["id"])
        stays.append({
            "name": re.sub(r"\s*\d{1,2}/\d{1,2}.*$", "", b["name"]).strip() + f"（{span[0][5:]}–{span[1][5:]}）",
            "checkin_date": span[0], "checkout_date": span[1], "price_twd": _twd(b),
            "notes": "；".join(x for x in (b["note"], "TREK 裡只有這筆費用，沒有地點") if x),
        })
    leftover = [b for b in data["budget"] if b["category"] != "accommodation" or b["id"] not in used]
    return stays, leftover


def _twd(budget_row) -> float:
    price = float(budget_row["total_price"] or 0)
    rate = budget_row["exchange_rate"]
    if (budget_row["currency"] or "TWD").upper() != "TWD" and rate:
        # TREK 存的是「1 TWD = rate 外幣」，換回台幣要除。
        return round(price / rate) if rate < 1 else round(price * rate)
    return price


def plan_reservations(data: dict) -> tuple[list[dict], dict]:
    out, flights = [], {}
    for r in data["reservations"]:
        kind = RES_KIND.get(r["type"] or "other", "other")
        meta = _meta(r["metadata"])
        if (r["type"] or "") == "hotel":
            continue
        if kind == "flight" and meta.get("departure_airport") and meta.get("arrival_airport"):
            leg = "outbound" if meta["departure_airport"] == "TPE" else "inbound"
            flights[leg] = {"dep": _wall(r["reservation_time"]), "arr": _wall(r["reservation_end_time"]),
                            "airline": meta.get("airline_code"), "number": meta.get("flight_number")}
            continue
        notes = []
        if r["notes"]:
            notes.append(r["notes"])
        if meta.get("train_number"):
            notes.append(f"班次：{meta['train_number']}")
        if meta.get("price") is not None:
            ref = f"{meta.get('priceCurrency') or ''} {meta['price']}".strip()
            if meta.get("priceTWD"):
                ref += f"（約 NT${int(meta['priceTWD']):,}）"
            notes.append(f"TREK 參考價 {ref}")
        location = r["location"] or None
        from_name = to_name = None
        if location and kind in TRANSPORT:
            parts = re.split(r"\s*(?:→|⇄|↔)\s*", location, maxsplit=1)
            if len(parts) == 2:
                from_name, to_name, location = parts[0], parts[1], None
        out.append({
            "kind": kind, "title": r["title"], "start_at": _wall(r["reservation_time"]),
            "end_at": _wall(r["reservation_end_time"]), "from_name": from_name, "to_name": to_name,
            "location": location, "confirmation": r["confirmation_number"] or None,
            "status": r["status"] if r["status"] in ("pending", "confirmed", "cancelled") else "confirmed",
            "notes": "\n".join(notes) or None,
        })
    return out, flights


def _minutes(hhmm: str | None) -> int | None:
    if not hhmm or ":" not in hhmm:
        return None
    h, m = hhmm[:5].split(":")
    return int(h) * 60 + int(m)


def plan_items(data: dict) -> list[dict]:
    items = []
    for a in data["assignments"]:
        if a["stop_type"] == "hotel" or a["category"] in ("Hotel", "Transport"):
            continue  # 住宿是起訖點、交通在訂位裡 —— 當成景點會重複
        day = data["day_by_id"][a["day_id"]]
        start, end = a["assignment_time"] or None, a["assignment_end_time"] or None
        dwell = a["duration_minutes"]
        if _minutes(start) is not None and _minutes(end) is not None and _minutes(end) > _minutes(start):
            dwell = _minutes(end) - _minutes(start)
        note = "\n".join(x for x in (a["notes"], a["place_notes"], a["description"]) if x) or None
        items.append({
            "day_index": day["day_number"], "order": a["order_index"], "name": a["name"],
            "kind": PLACE_KIND.get(a["category"] or "", "sight"),
            "lat": a["lat"], "lon": a["lng"], "address": a["address"],
            "place_id": a["google_place_id"] or None,
            "dwell_min": max(5, min(int(dwell or 60), 480)),
            "planned_start": start, "planned_end": end, "note": note,
        })
    return items


def plan_days(data: dict, stays: list[dict]) -> list[dict]:
    notes_by_day: dict[int, list[str]] = {}
    for n in data["day_notes"]:
        line = f"{n['time']} {n['text']}" if n["time"] else n["text"]
        notes_by_day.setdefault(n["day_id"], []).append(line.strip())

    def city_for_night(night: str) -> str | None:
        for s in stays:
            if s["checkin_date"] <= night < s["checkout_date"]:
                return _stay_city(s["name"]).split("（")[0]
        return None

    out = []
    for d in data["days"]:
        title = _clean_title(d["title"])
        head = title.split("｜")[0]
        tonight = city_for_night(d["date"])
        last_night = city_for_night((date.fromisoformat(d["date"]) - timedelta(days=1)).isoformat())
        base = tonight or last_night
        if "↔" in head:
            area = {"name": head.split("↔", 1)[1].strip(), "kind": "excursion"}
        elif "→" in head or (base and base in head):
            area = {"name": base or head, "kind": "base"}
        else:
            area = {"name": head, "kind": "excursion"}
        memo = [title, (d["notes"] or "").replace("\\n", "\n").strip()]
        memo += notes_by_day.get(d["id"], [])
        out.append({"day_index": d["day_number"], "area": area,
                    "note": "\n\n".join(x for x in memo if x)})
    return out


# ---------- 寫入 ----------

def find_previous(marker: str) -> list[str]:
    import trips
    return [t["id"] for t in trips.listing(include_past=True) if marker in (trips.get(t["id"]) or {}).get("notes", "")]


def write(data: dict, plan: dict, trek_id: int) -> str:
    import itinerary
    import trip_bookings
    import trip_expenses
    import trips
    from database import get_session
    from itinerary_models import ItineraryDay, ItineraryItem

    t = data["trip"]
    flights = plan["flights"]
    trip = trips.create("TPE", plan["destination"], t["start_date"], t["end_date"],
                        name=t["title"], adults=max(1, data["members"] + 1), rooms=1,
                        status="booked")
    tid = trip["id"]
    patch = {"notes": f"[TREK#{trek_id}] 從 TREK 匯入。{t['description'] or ''}".strip()}
    for leg, prefix in (("outbound", "outbound"), ("inbound", "inbound")):
        if leg in flights:
            patch[f"{prefix}_dep"] = flights[leg]["dep"]
            patch[f"{prefix}_arr"] = flights[leg]["arr"]
            patch["airline"] = flights[leg]["airline"] or patch.get("airline")
    trips.update(tid, **patch)

    for stay in plan["stays"]:
        result = trip_bookings.add_stay(tid, **stay)
        if result.get("error"):
            print(f"  ! 住宿 {stay['name']}：{result['error']}")
    for res in plan["reservations"]:
        result = trip_bookings.add_reservation(tid, **res)
        if result.get("error"):
            print(f"  ! 訂位 {res['title']}：{result['error']}")

    itinerary.ensure_days(tid)
    with get_session() as session:
        days = {d.day_index: d for d in session.query(ItineraryDay).filter(ItineraryDay.trip_id == tid)}
        for day in plan["days"]:
            row = days.get(day["day_index"])
            if row is None:
                continue
            row.note = day["note"]
            row.area_json = json.dumps(day["area"], ensure_ascii=False)
        for item in plan["items"]:
            session.add(ItineraryItem(
                trip_id=tid, day_index=item["day_index"], sort_order=(item["order"] + 1) * 10,
                status=itinerary.SCHEDULED, kind=item["kind"], name=item["name"],
                lat=item["lat"], lon=item["lon"], address=item["address"], place_id=item["place_id"],
                dwell_min=item["dwell_min"], planned_start=item["planned_start"],
                planned_end=item["planned_end"], note=item["note"], source="trek"))
        session.commit()

    for e in plan["expenses"]:
        result = trip_expenses.add(tid, **e)
        if result.get("error"):
            print(f"  ! 花費 {e['title']}：{result['error']}")
    trips.regenerate_checklist(tid)
    return tid


def build_plan(data: dict) -> dict:
    stays, leftover = plan_stays(data)
    reservations, flights = plan_reservations(data)
    expenses = []
    for b in leftover:
        if not b["total_price"]:
            continue
        currency = (b["currency"] or "TWD").upper()
        notes = [x for x in (b["note"], f"{b['persons']} 人" if b["persons"] else None) if x]
        expenses.append({
            "title": b["name"], "amount": float(b["total_price"]), "currency": currency,
            "category": BUDGET_CATEGORY.get(b["category"] or "", "other"),
            "spent_on": b["expense_date"] or None,
            "amount_twd": _twd(b) if currency != "TWD" else None,
            "note": "；".join(notes) or None,
        })
    destination = "VIE"
    for r in data["reservations"]:
        meta = _meta(r["metadata"])
        if meta.get("departure_airport") == "TPE" and meta.get("arrival_airport"):
            destination = meta["arrival_airport"]
    return {"destination": destination, "stays": stays, "reservations": reservations,
            "flights": flights, "items": plan_items(data), "days": plan_days(data, stays),
            "expenses": [{k: v for k, v in e.items() if v is not None} for e in expenses]}


def main():
    ap = argparse.ArgumentParser(description="把 TREK 的旅程匯入 Flight Claw")
    ap.add_argument("--trek-db", type=Path, default=DEFAULT_TREK_DB)
    ap.add_argument("--trip", type=int, help="TREK 的 trip id")
    ap.add_argument("--list", action="store_true", help="列出 TREK 裡的旅程")
    ap.add_argument("--dry-run", action="store_true", help="只印出會匯入什麼，不寫入")
    ap.add_argument("--replace", action="store_true", help="先刪掉上一次從同一趟匯入的旅程")
    args = ap.parse_args()

    conn = trek_conn(args.trek_db)
    if args.list or args.trip is None:
        for row in conn.execute("select id, title, start_date, end_date from trips order by start_date"):
            print(f"  {row['id']:>3}  {row['title']}  {row['start_date']} → {row['end_date']}")
        return
    data = load(conn, args.trip)
    plan = build_plan(data)

    print(f"「{data['trip']['title']}」{data['trip']['start_date']} → {data['trip']['end_date']}，"
          f"{len(data['days'])} 天")
    print(f"  航班 {', '.join(f'{k} {v['number']} {v['dep']}' for k, v in plan['flights'].items())}")
    print(f"  住宿 {len(plan['stays'])} 段：" + "、".join(
        f"{s['name']} {s['checkin_date'][5:]}→{s['checkout_date'][5:]}"
        f"{'' if s.get('lat') is not None else '（沒定位）'}" for s in plan["stays"]))
    print(f"  訂位 {len(plan['reservations'])} 筆、景點 {len(plan['items'])} 個、"
          f"花費 {len(plan['expenses'])} 筆")
    print("  每天區域：" + " / ".join(f"D{d['day_index']} {d['area']['name']}"
                                     f"{'↗' if d['area']['kind'] == 'excursion' else ''}"
                                     for d in plan["days"]))
    if args.dry_run:
        return

    import database
    database.init_db()
    marker = f"[TREK#{args.trip}]"
    if args.replace:
        import trips
        for old in find_previous(marker):
            trips.delete(old)
            print(f"  已刪除上一次匯入的 {old}")
    tid = write(data, plan, args.trip)
    print(f"完成：{tid}")


if __name__ == "__main__":
    main()
