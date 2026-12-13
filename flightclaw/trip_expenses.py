"""實際花了多少：記帳、跟預估對照、分帳。

`trip_cost` 在出發前回答「大概要花多少」。旅行中跟回來之後，問題換成「實際花了
多少、比預估多在哪、誰該給誰多少」—— 那是這個模組。

三個來源，加起來才是整趟實花：

    已訂    機票（trips.booked_flight_twd × 人數）、每段住宿、有填金額的訂位。
            **從它們自己的列讀，不複製進帳本** —— 改了住宿金額，帳本跟著變。
    記帳    trip_expenses：旅途中一筆一筆記的（拉麵、車票、伴手禮）
    （沒有第三個。沒記的就是沒記，不拿預估補。）

跟預估對照用的是同一組分類，對不上的不硬塞：預估的「當地花費（daily）」包吃、
交通、門票，所以帳本的 food / transport / activity / shopping 合起來跟它比。

分帳只算「有記誰付的」帳本列。已訂的那幾項通常是一個人刷卡、事後才講好怎麼分，
系統不知道是誰刷的就不替他猜 —— 畫面上會講這幾項沒有進分帳。
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone

from sqlalchemy.exc import IntegrityError

try:
    from . import fx
    from .database import get_session
    from .trip_models import Trip, TripExpense, TripReservation, TripStay
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import fx
    from database import get_session
    from trip_models import Trip, TripExpense, TripReservation, TripStay

CATEGORIES = {
    "flight": "機票",
    "stay": "住宿",
    "transfer": "機場交通",
    "transport": "當地交通",
    "food": "吃",
    "activity": "門票活動",
    "shopping": "購物",
    "visa": "簽證",
    "other": "其他",
}

# (分組, 標籤, 對到的預估行, 對到的帳本分類)
PLAN_GROUPS = (
    ("flight", "機票", {"flight", "baggage"}, {"flight"}),
    ("stay", "住宿", {"stay", "local_tax"}, {"stay"}),
    ("transfer", "機場交通", {"transfer_home", "transfer_dest"}, {"transfer"}),
    ("daily", "當地花費", {"daily", "shopping"},
     {"transport", "food", "activity", "shopping"}),
    ("other", "其他", {"visa"}, {"visa", "other"}),
)

_RESERVATION_CATEGORY = {
    "flight": "transport", "train": "transport", "bus": "transport", "ferry": "transport",
    "car": "transport", "taxi": "transport", "restaurant": "food", "activity": "activity", "other": "other",
}

_FIELDS = {"spent_on", "category", "title", "amount", "currency", "paid_by", "split", "note",
           "amount_twd", "client_ref"}
MAX_TRAVELERS = 12


def _utcnow():
    return datetime.now(timezone.utc)


def _iso_date(value) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


# ---------- 同行者 ----------

def travelers(trip_id: str) -> list[str]:
    with get_session() as session:
        trip = session.get(Trip, trip_id)
        return _travelers_of(trip) if trip else []


def _travelers_of(trip: Trip) -> list[str]:
    try:
        names = json.loads(trip.travelers_json or "[]")
    except ValueError:
        return []
    return [n for n in names if isinstance(n, str) and n]


def set_travelers(trip_id: str, names: list[str]) -> dict:
    """設定同行者名單。帳本裡還有人用到的名字不能拿掉 —— 拿掉之後那幾筆就變成
    「付款人不明」，分帳會靜靜少算一個人。要改名就先改那幾筆。"""
    cleaned: list[str] = []
    for name in names or []:
        name = (name or "").strip()
        if name and name not in cleaned:
            cleaned.append(name[:40])
    if len(cleaned) > MAX_TRAVELERS:
        return {"error": f"同行者最多 {MAX_TRAVELERS} 人"}
    with get_session() as session:
        trip = session.get(Trip, trip_id)
        if trip is None:
            return {"error": "找不到這趟旅程", "status": 404}
        used = set()
        for row in session.query(TripExpense).filter(TripExpense.trip_id == trip_id).all():
            if row.paid_by:
                used.add(row.paid_by)
            used.update(_split_of(row) or [])
        missing = sorted(used - set(cleaned))
        if missing:
            return {"error": f"帳本裡還有 {'、'.join(missing)} 的紀錄，先改掉那幾筆再拿掉這個名字"}
        trip.travelers_json = json.dumps(cleaned, ensure_ascii=False) if cleaned else None
        trip.updated_at = _utcnow()
        session.commit()
    return {"travelers": cleaned}


# ---------- 帳本 ----------

def _split_of(row: TripExpense) -> list[str] | None:
    try:
        names = json.loads(row.split_json) if row.split_json else None
    except ValueError:
        return None
    return [n for n in names if isinstance(n, str)] if isinstance(names, list) else None


def _serialize(row: TripExpense) -> dict:
    return {
        "id": row.id,
        "trip_id": row.trip_id,
        "spent_on": row.spent_on,
        "category": row.category,
        "category_label": CATEGORIES.get(row.category, "其他"),
        "title": row.title,
        "amount": row.amount,
        "currency": row.currency,
        "amount_twd": row.amount_twd,
        "fx_rate": row.fx_rate,
        "fx_source": row.fx_source,
        "paid_by": row.paid_by,
        "split": _split_of(row),
        "note": row.note,
        "client_ref": row.client_ref,
    }


def _validate(data: dict, names: list[str]) -> str | None:
    if not data.get("title"):
        return "記一筆要有個名字（例：一蘭拉麵）"
    if data.get("category") not in CATEGORIES:
        return f"不認得的分類：{data.get('category')}"
    amount = data.get("amount")
    if amount is None or not isinstance(amount, (int, float)) or amount <= 0:
        return "金額要大於 0"
    if data.get("spent_on") and _iso_date(data["spent_on"]) is None:
        return "日期要用 2027-01-15 這種格式"
    if data.get("paid_by") and data["paid_by"] not in names:
        return f"「{data['paid_by']}」不在同行者名單裡"
    for name in data.get("split") or []:
        if name not in names:
            return f"「{name}」不在同行者名單裡"
    return None


def _apply(row: TripExpense, data: dict, fields: dict) -> None:
    # 「有送」不等於「有改」：編輯表單每次都把金額整個送回來，只改備註也一樣。
    # 拿「送了 amount」當重新換匯的條件，改一個字就會把記帳那天的匯率換成今天的。
    money_changed = (row.amount_twd is None or data.get("amount") != row.amount
                     or data.get("currency") != row.currency)
    for key in ("spent_on", "category", "title", "amount", "currency", "paid_by", "note"):
        setattr(row, key, data.get(key))
    split = data.get("split")
    row.split_json = json.dumps(split, ensure_ascii=False) if split else None
    # 金額或幣別一改就重新換匯；使用者直接給了台幣（刷卡帳單上的實際數字）就用他的。
    if fields.get("amount_twd") is not None:
        row.amount_twd = float(fields["amount_twd"])
        row.fx_rate = (row.amount_twd / row.amount) if row.amount else None
        row.fx_source = "manual"
    elif money_changed:
        conv = fx.convert(row.amount, row.currency)
        row.amount_twd = float(conv.twd if conv.twd is not None else row.amount)
        row.fx_rate = conv.rate
        row.fx_source = conv.fx_source


def _clean(fields: dict) -> dict:
    out = {}
    for key, value in fields.items():
        if key not in _FIELDS:
            continue
        if isinstance(value, str):
            value = value.strip() or None
        out[key] = value
    if out.get("currency"):
        out["currency"] = out["currency"].upper()
    return out


def expenses(trip_id: str) -> list[dict]:
    with get_session() as session:
        rows = session.query(TripExpense).filter(TripExpense.trip_id == trip_id).all()
        out = [_serialize(row) for row in rows]
    # 新的在上面：旅途中打開帳本，要看的是剛剛記的那幾筆。
    out.sort(key=lambda e: (e["spent_on"] or "", e["id"]), reverse=True)
    return out


def add(trip_id: str, **fields) -> dict:
    data = _clean(fields)
    data.setdefault("category", "other")
    data.setdefault("currency", "TWD")
    client_ref = data.get("client_ref")
    with get_session() as session:
        trip = session.get(Trip, trip_id)
        if trip is None:
            return {"error": "找不到這趟旅程", "status": 404}
        if client_ref:
            existing = (
                session.query(TripExpense)
                .filter(TripExpense.trip_id == trip_id,
                        TripExpense.client_ref == client_ref)
                .one_or_none()
            )
            if existing is not None:
                return {"expense": _serialize(existing), "deduplicated": True}
        error = _validate(data, _travelers_of(trip))
        if error:
            return {"error": error}
        row = TripExpense(trip_id=trip_id, client_ref=client_ref)
        _apply(row, data, data)
        session.add(row)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            if client_ref:
                existing = (
                    session.query(TripExpense)
                    .filter(TripExpense.trip_id == trip_id,
                            TripExpense.client_ref == client_ref)
                    .one_or_none()
                )
                if existing is not None:
                    return {"expense": _serialize(existing), "deduplicated": True}
            raise
        return {"expense": _serialize(row)}


def manage_trip_expense(
    action: str,
    expense_id: int,
    title: str | None = None,
    amount: float | None = None,
    currency: str | None = None,
    category: str | None = None,
    spent_on: str | None = None,
    paid_by: str | None = None,
    split: list[str] | None = None,
    note: str | None = None,
    amount_twd: float | None = None,
) -> dict:
    """Update or delete an existing trip expense row."""
    act = (action or "").strip().lower()
    if act == "delete":
        res = delete(int(expense_id))
        if res.get("error"):
            return res
        return {"ok": True, **res}
    if act == "update":
        patch = {
            k: v for k, v in {
                "title": title, "amount": amount, "currency": currency,
                "category": category, "spent_on": spent_on, "paid_by": paid_by,
                "split": split, "note": note, "amount_twd": amount_twd,
            }.items() if v is not None
        }
        if not patch:
            return {"error": "update 至少要提供一個要修改的欄位"}
        res = update(int(expense_id), **patch)
        if res.get("error"):
            return res
        return {"ok": True, **res}
    return {"error": "action 只能是 update 或 delete"}


TOOL_SPECS = [
    {
        "schema": {
            "type": "function",
            "function": {
                "name": "manage_trip_expense",
                "description": "修改或刪除已經記在旅程帳本裡的花費（更改金額、幣別、分類、備註或刪除）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["update", "delete"]},
                        "expense_id": {"type": "integer", "description": "帳本項目 id"},
                        "title": {"type": "string"},
                        "amount": {"type": "number"},
                        "currency": {"type": "string"},
                        "category": {"type": "string", "enum": list(CATEGORIES.keys())},
                        "spent_on": {"type": "string", "description": "YYYY-MM-DD"},
                        "paid_by": {"type": "string"},
                        "split": {"type": "array", "items": {"type": "string"}},
                        "note": {"type": "string"},
                        "amount_twd": {"type": "number"},
                    },
                    "required": ["action", "expense_id"],
                },
            },
        },
        "impl": manage_trip_expense,
        "label": "編修花費帳本",
        "mutating": True,
    },
]


def update(expense_id: int, **fields) -> dict:
    data_in = _clean(fields)
    with get_session() as session:
        row = session.get(TripExpense, expense_id)
        if row is None:
            return {"error": "找不到這筆", "status": 404}
        trip = session.get(Trip, row.trip_id)
        merged = {**_serialize(row), **data_in}
        error = _validate(merged, _travelers_of(trip) if trip else [])
        if error:
            return {"error": error}
        _apply(row, merged, data_in)
        row.updated_at = _utcnow()
        session.commit()
        return {"expense": _serialize(row)}


def delete(expense_id: int) -> dict:
    with get_session() as session:
        row = session.get(TripExpense, expense_id)
        if row is None:
            return {"error": "找不到這筆", "status": 404}
        session.delete(row)
        session.commit()
    return {"deleted": expense_id}


update_expense = update
delete_expense = delete


def purge(trip_id: str) -> None:
    with get_session() as session:
        session.query(TripExpense).filter(TripExpense.trip_id == trip_id).delete(
            synchronize_session=False)
        session.commit()


# ---------- 已訂 ----------

def booked(trip_id: str) -> list[dict]:
    """已經付了（或確定要付）的那幾項，從它們自己的列讀出來。"""
    out: list[dict] = []
    with get_session() as session:
        trip = session.get(Trip, trip_id)
        if trip is None:
            return out
        if trip.booked_flight_twd:
            # 訂位表單填的是「每人」實付。
            out.append({"source": "flight", "category": "flight",
                        "title": f"機票 × {trip.adults} 人",
                        "spent_on": trip.depart_date,
                        "amount_twd": float(trip.booked_flight_twd) * max(1, trip.adults)})
        for stay in (session.query(TripStay).filter(TripStay.trip_id == trip_id)
                     .order_by(TripStay.checkin_date).all()):
            if stay.price_twd is not None:
                out.append({"source": f"stay:{stay.id}", "category": "stay",
                            "title": stay.name, "spent_on": stay.checkin_date,
                            "amount_twd": float(stay.price_twd)})
        for res in (session.query(TripReservation)
                    .filter(TripReservation.trip_id == trip_id,
                            TripReservation.status != "cancelled").all()):
            if res.price_twd is not None:
                out.append({"source": f"reservation:{res.id}",
                            "category": _RESERVATION_CATEGORY.get(res.kind, "other"),
                            "title": res.title,
                            "spent_on": res.start_at[:10] if res.start_at else None,
                            "amount_twd": float(res.price_twd)})
    for entry in out:
        entry["category_label"] = CATEGORIES[entry["category"]]
    return out


# ---------- 彙整 ----------

def settle(rows: list[dict], names: list[str]) -> dict | None:
    """誰該給誰多少。兩個人以上才有意義。

    每筆按 split（沒指定就全員）平分；淨額 = 付的 − 該分攤的。轉帳用「欠最多的付
    給被欠最多的」，一輪一輪消掉 —— 不是理論最少筆數（那是 NP-hard），但對一趟
    旅行的人數來說筆數已經夠少，而且每一步都講得出為什麼。
    """
    if len(names) < 2:
        return None
    paid = {n: 0.0 for n in names}
    share = {n: 0.0 for n in names}
    counted, skipped = 0, 0
    for row in rows:
        payer = row.get("paid_by")
        if not payer or payer not in paid:
            skipped += 1
            continue
        among = [n for n in (row.get("split") or names) if n in share] or names
        paid[payer] += row["amount_twd"]
        for n in among:
            share[n] += row["amount_twd"] / len(among)
        counted += 1
    balances = [{"name": n, "paid": round(paid[n]), "share": round(share[n]),
                 "net": round(paid[n] - share[n])} for n in names]
    debtors = sorted(([b["name"], -b["net"]] for b in balances if b["net"] < 0),
                     key=lambda x: -x[1])
    creditors = sorted(([b["name"], b["net"]] for b in balances if b["net"] > 0),
                       key=lambda x: -x[1])
    transfers = []
    i = j = 0
    while i < len(debtors) and j < len(creditors):
        amount = min(debtors[i][1], creditors[j][1])
        if amount >= 1:
            transfers.append({"from": debtors[i][0], "to": creditors[j][0],
                              "amount": round(amount)})
        debtors[i][1] -= amount
        creditors[j][1] -= amount
        if debtors[i][1] < 1:
            i += 1
        if creditors[j][1] < 1:
            j += 1
    return {"travelers": names, "balances": balances, "transfers": transfers,
            "counted": counted, "skipped": skipped}


def summary(trip_id: str, cost: dict | None = None) -> dict:
    """帳本頁要的全部數字。`cost` 是 trips.cost_now 的結果，有就重用，不重算。"""
    rows = expenses(trip_id)
    booked_rows = booked(trip_id)
    names = travelers(trip_id)
    if cost is None:
        try:
            from . import trips
        except ImportError:
            import trips
        cost = trips.cost_now(trip_id)

    every = [*booked_rows, *rows]
    by_cat: dict[str, float] = {}
    for row in every:
        by_cat[row["category"]] = by_cat.get(row["category"], 0.0) + row["amount_twd"]

    planned_by_key: dict[str, float] = {}
    for line in (cost or {}).get("lines") or []:
        planned_by_key[line["key"]] = planned_by_key.get(line["key"], 0.0) + (line.get("mid") or 0)
    plan = []
    for key, label, est_keys, cats in PLAN_GROUPS:
        planned = sum(planned_by_key.get(k, 0.0) for k in est_keys)
        actual = sum(by_cat.get(c, 0.0) for c in cats)
        if not planned and not actual:
            continue
        plan.append({"key": key, "label": label, "planned": round(planned),
                     "actual": round(actual), "delta": round(actual - planned)})

    by_day: dict[str, float] = {}
    for row in rows:
        if row["spent_on"]:
            by_day[row["spent_on"]] = by_day.get(row["spent_on"], 0.0) + row["amount_twd"]

    total = sum(r["amount_twd"] for r in every)
    planned_total = (cost or {}).get("total", {}).get("mid")
    return {
        "total_twd": round(total),
        "booked_twd": round(sum(r["amount_twd"] for r in booked_rows)),
        "spent_twd": round(sum(r["amount_twd"] for r in rows)),
        "planned_twd": planned_total,
        "booked": booked_rows,
        "expenses": rows,
        "by_category": [{"key": k, "label": CATEGORIES[k], "twd": round(v)}
                        for k, v in sorted(by_cat.items(), key=lambda kv: -kv[1])],
        "plan": plan,
        "by_day": [{"date": d, "twd": round(v)} for d, v in sorted(by_day.items())],
        "travelers": names,
        "settlement": settle(rows, names),
        "categories": CATEGORIES,
    }
