"""HTTP surface for 行程規劃：請假最佳化、目的地推薦、自然語言、情境模板、比較。

A router rather than more lines in api.py. That file is already 2,300 lines and
every feature added to it makes the next one harder to find; these endpoints
share no state with the flight-tracking ones beyond the modules they call.

一個貫穿所有端點的規則：**回傳的東西要能自己解釋自己**。每個方案帶著它的
兌換率與價差、每個推薦帶著它的角度、每個解析結果帶著「我是從哪幾個字看出來
的」。前端因此不需要重算任何判斷，也就不會跟後端算出不一樣的答案。
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

try:
    from . import destinations, leave, nlq, scenarios, settings, trip_cost
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import destinations
    import leave
    import nlq
    import scenarios
    import settings
    import trip_cost

router = APIRouter(prefix="/api/plan", tags=["plan"])


# ---------- 請假最佳化 ----------

@router.get("/leave")
def leave_plans(
    from_date: str,
    to_date: str,
    destination: Optional[str] = None,
    origin: Optional[str] = None,
    nights_min: int = 3,
    nights_max: int = 6,
    max_leave: int = 3,
    limit_per_group: int = 6,
    depart_after_work: bool = False,
    leave_day_value: int = leave.DEFAULT_LEAVE_DAY_VALUE,
):
    """依「請幾天假」分組的出發／回程組合。

    `destination` 留空就只算日曆 —— 那本身是一個有用的答案，而且不需要那條
    航線有掃描資料。
    """
    result = leave.optimize(
        origin=origin or settings.home_origin(),
        destination=destination,
        from_date=from_date, to_date=to_date,
        nights_min=nights_min, nights_max=nights_max,
        max_leave=max_leave, limit_per_group=limit_per_group,
        depart_after_work=depart_after_work,
        leave_day_value=max(0, leave_day_value),
    )
    if result.get("error"):
        raise HTTPException(400, result["error"])
    return result


@router.get("/calendar")
def leave_calendar(from_date: str, to_date: str):
    """逐日的日子類型 —— 日曆視圖直接畫這個，不自己重算週末與補假。"""
    from datetime import date

    try:
        first, last = date.fromisoformat(from_date), date.fromisoformat(to_date)
    except ValueError:
        raise HTTPException(400, "日期格式需為 YYYY-MM-DD")
    if (last - first).days > 400:
        raise HTTPException(400, "一次最多查一年多一點")
    return {
        "days": list(leave.day_calendar(first, last).values()),
        "confidence": leave.calendar_confidence(first, last),
        "blocks": leave.personal_blocks(),
    }


class CalendarBlockRequest(BaseModel):
    """個人行事曆：哪幾天不能出門，哪幾天的假已經請掉了。"""

    start: str
    end: str
    kind: str = "busy"
    label: Optional[str] = None


@router.get("/calendar/blocks")
def list_blocks():
    return {"blocks": leave.personal_blocks()}


@router.post("/calendar/blocks", status_code=201)
def create_block(req: CalendarBlockRequest):
    try:
        return leave.add_block(req.start, req.end, req.kind, req.label)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.delete("/calendar/blocks/{block_id}")
def remove_block(block_id: int):
    if not leave.delete_block(block_id):
        raise HTTPException(404, "找不到這筆")
    return {"deleted": block_id}


# ---------- 目的地推薦 ----------

@router.get("/destinations")
def suggest_destinations(
    from_date: str,
    to_date: str,
    origin: Optional[str] = None,
    nights: int = 4,
    budget_twd: Optional[int] = None,
    budget_is_total: bool = False,
    tags: str = Query("", description="逗號分隔，見 /api/plan/tags"),
    suits: str = Query("", description="family,senior"),
    max_hours: Optional[float] = None,
    nonstop_only: bool = False,
    avoid_rain_pct: Optional[int] = None,
    adults: int = 2,
    rooms: int = 1,
    style: str = "standard",
    limit: int = 4,
):
    result = destinations.suggest(
        origin=origin or settings.home_origin(),
        from_date=from_date, to_date=to_date, nights=nights,
        budget_twd=budget_twd, budget_is_total=budget_is_total,
        want_tags=[t.strip() for t in tags.split(",") if t.strip()],
        suits=[s.strip() for s in suits.split(",") if s.strip()],
        max_hours=max_hours, nonstop_only=nonstop_only,
        avoid_rain_pct=avoid_rain_pct, adults=adults, rooms=rooms,
        style=style, limit=max(1, min(limit, 8)),
    )
    # 「沒有符合的目的地」是一個答案，不是錯誤 —— 而且它附帶的 rejected 清單
    # 才是使用者真正需要的（要放寬哪一個條件）。用 400 丟掉那份資訊很浪費。
    return result


@router.get("/tags")
def tag_vocabulary():
    return {
        "tags": destinations.tag_vocabulary(),
        "suits": [{"key": k, "label": v} for k, v in destinations.SUITS_LABEL.items()],
        "styles": [{"key": k, "label": v} for k, v in trip_cost._STYLE_LABEL.items()],
    }


# ---------- 自然語言 ----------

class ParseRequest(BaseModel):
    text: str


@router.post("/parse")
def parse_request(req: ParseRequest):
    """一句話 → 條件。回傳看懂了什麼、還缺什麼，讓使用者確認後再送出。"""
    return nlq.parse(req.text)


# ---------- 情境模板 ----------

@router.get("/templates")
def templates():
    return {"templates": scenarios.catalogue()}


# ---------- 比較模式 ----------

class CompareOption(BaseModel):
    destination: str
    depart: str
    return_date: Optional[str] = None
    origin: Optional[str] = None
    flight_twd: Optional[float] = None
    airline: Optional[str] = None


class CompareRequest(BaseModel):
    """一次比較多個目的地／日期／天數的總成本。

    刻意接受完全自由的組合而不是「同一目的地不同日期」或「同一日期不同目的地」
    —— 真正的問題常常是混合的（東京五天 vs 福岡六天），而拆成兩個功能就沒有
    任何一個能回答它。
    """

    options: list[CompareOption]
    adults: int = 2
    rooms: int = 1
    style: str = "standard"


@router.post("/compare")
def compare(req: CompareRequest):
    if len(req.options) < 2:
        raise HTTPException(400, "至少要兩個選項才能比較")
    if len(req.options) > 6:
        raise HTTPException(400, "一次最多比較 6 個")
    home = settings.home_origin()
    priced = [
        trip_cost.estimate(
            option.origin or home, option.destination, option.depart,
            option.return_date, adults=req.adults, rooms=req.rooms,
            style=req.style, flight_twd=option.flight_twd, airline=option.airline,
        )
        for option in req.options
    ]
    return trip_cost.compare(priced)
