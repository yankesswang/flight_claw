"""請假最佳化：把「哪一天最便宜」換成「哪一天最值得請假」。

這是這個 App 跟一般比價網最不一樣的地方，理由很具體：**台灣上班族的旅行成本
不是只有票價，還有假**。一年 14 天特休，一天的價值遠高於它在薪資單上的數字，
所以「便宜 3,000 但要多請兩天假」通常是壞交易，而現有的價格圖完全看不出來。

所以這裡算的不是價格，是**兌換率**：

    請 1 天假，換到幾天旅行？多花多少錢？

三個輸入合成一張表：

  1. `holidays.py` 的官方連假表（查表，不猜。未公布的年份會誠實標示）
  2. `calendar_blocks` 的個人行事曆（婚禮那週不要再推薦給我）
  3. `pricebook.py` 的實際觀測票價（去程＋回程，或已追蹤的來回票）

輸出刻意**分組**而不是排一條長榜：請 0 天、請 1 天、請 2 天…是完全不同的
決策，混在一起排序會讓「請 5 天玩 9 天」壓在「請 1 天玩 4 天」上面，而後者
才是多數人在問的問題。每組內部再比價，每個方案都帶著「比同組最佳貴多少、
多玩幾天」——那正是使用者真正要看的那一句話。
"""

from __future__ import annotations

from datetime import date, timedelta
from statistics import median

try:
    from . import holidays, pricebook
    from .database import get_session
    from .trip_models import CalendarBlock
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import holidays
    import pricebook
    from database import get_session
    from trip_models import CalendarBlock

# 週末＝週六日。可設定的話會變成一個沒人改、但每個函式都要傳的參數；真的有
# 輪班需求的人，用 calendar_blocks 的 leave_taken 標出來比較準。
WEEKEND = {5, 6}

WORKDAY = "workday"
WEEKEND_DAY = "weekend"
HOLIDAY = "holiday"
LEAVE_TAKEN = "leave_taken"

DAY_LABEL = {
    WORKDAY: "上班日",
    WEEKEND_DAY: "週末",
    HOLIDAY: "國定假日",
    LEAVE_TAKEN: "已請的假",
}

# 一天假換到多少天旅行才算「划算」。2.0＝請 1 天玩 2 天（週末貼一天），
# 這是最低標；3.0 以上就是連假才做得到的兌換率。
GOOD_RATIO = 2.5

# 一天特休值多少錢（TWD）。這個數字是這個功能的核心，而且它必須是可調的 ——
# 因為「便宜 NT$11,000 但要多請一天假」到底划不划算，完全取決於這一個數。
#
# 沒有它的話，排序只有兩種寫法，而兩種都是錯的：只看價格，會推薦你把假花光去
# 淡季；只看兌換率，會推薦你為了不請假多付一萬一。把假折成錢，兩邊就能相加，
# 而且使用者看得到自己在用什麼匯率換。預設 4,000 約當一天薪資的中位數量級。
DEFAULT_LEAVE_DAY_VALUE = 4000

MAX_CANDIDATES = 4000


def _iter_days(start: date, end: date):
    cursor = start
    while cursor <= end:
        yield cursor
        cursor += timedelta(days=1)


def personal_blocks() -> list[dict]:
    with get_session() as session:
        rows = session.query(CalendarBlock).order_by(CalendarBlock.start).all()
        return [
            {"id": row.id, "start": row.start, "end": row.end,
             "kind": row.kind, "label": row.label}
            for row in rows
        ]


def day_calendar(start: date, end: date, blocks: list[dict] | None = None) -> dict[str, dict]:
    """每一天是什麼日子：上班日／週末／國定假日／已請的假。

    國定假日連假範圍已經含週末，所以先鋪週末再蓋假日，最後蓋個人行事曆 ——
    後者優先度最高，因為「我那週已經請好假了」是事實，不是預測。
    """
    blocks = personal_blocks() if blocks is None else blocks
    table: dict[str, dict] = {}
    for day in _iter_days(start, end):
        table[day.isoformat()] = {
            "date": day.isoformat(),
            "weekday": day.weekday(),
            "kind": WEEKEND_DAY if day.weekday() in WEEKEND else WORKDAY,
            "name": None,
            "busy": False,
        }

    for entry in holidays.all_entries():
        try:
            first = date.fromisoformat(entry["range_start"])
            last = date.fromisoformat(entry["range_end"])
        except (TypeError, ValueError):
            continue
        for day in _iter_days(max(first, start), min(last, end)):
            cell = table.get(day.isoformat())
            if cell is None:
                continue
            cell["kind"] = HOLIDAY
            cell["name"] = entry["name"]

    for block in blocks:
        try:
            first = date.fromisoformat(block["start"])
            last = date.fromisoformat(block["end"])
        except (TypeError, ValueError):
            continue
        for day in _iter_days(max(first, start), min(last, end)):
            cell = table.get(day.isoformat())
            if cell is None:
                continue
            if block["kind"] == "busy":
                cell["busy"] = True
                cell["busy_label"] = block.get("label")
            elif block["kind"] == "leave_taken" and cell["kind"] == WORKDAY:
                cell["kind"] = LEAVE_TAKEN
                cell["name"] = block.get("label") or "已請的假"

    for cell in table.values():
        cell["label"] = DAY_LABEL[cell["kind"]]
    return table


def calendar_confidence(start: date, end: date) -> dict:
    """這段期間的國定假日資料完整嗎？

    「這個月沒有連假」和「這個月還不知道有沒有連假」是兩件完全不同的事。把
    後者畫成前者，等於叫人放棄一個可能存在的假期 —— 所以未公布的年份要說出來。
    """
    years = sorted({start.year, end.year} | {d.year for d in (start, end)})
    unpublished = [y for y in years if y not in holidays.PUBLISHED_YEARS]
    if not unpublished:
        return {"complete": True, "years": years, "note": None}
    listed = "、".join(str(y) for y in unpublished)
    return {
        "complete": False,
        "years": years,
        "unpublished": unpublished,
        "note": (f"{listed} 年的行政院辦公日曆表官方還沒公布，這段期間只算得出"
                 "週末與已知的補假，實際連假可能更長 —— 別因為這裡沒標就放棄。"),
    }


class Plan:
    """一個候選的出發／回程組合，以及它的兌換率與價格。"""

    __slots__ = ("depart", "back", "days", "nights", "leave_dates", "leave_days",
                 "holiday_names", "price", "back_to_work", "calendar", "blocked",
                 "evening_depart")

    def __init__(self, depart, back, days, nights, leave_dates, holiday_names,
                 price, back_to_work, blocked):
        self.depart = depart
        self.back = back
        self.days = days
        self.nights = nights
        self.leave_dates = leave_dates
        self.leave_days = len(leave_dates)
        self.holiday_names = holiday_names
        self.price = price
        self.back_to_work = back_to_work
        self.blocked = blocked
        self.evening_depart = False

    @property
    def ratio(self) -> float | None:
        """請 1 天假換到幾天。請 0 天假是無限好，用 None 表示而不是除以零。"""
        if self.leave_days == 0:
            return None
        return round(self.days / self.leave_days, 2)

    def as_dict(self) -> dict:
        return {
            "depart": self.depart,
            "return_date": self.back,
            "days": self.days,
            "nights": self.nights,
            "leave_days": self.leave_days,
            "leave_dates": self.leave_dates,
            "ratio": self.ratio,
            "holidays": self.holiday_names,
            "price": self.price,
            "price_twd": (self.price or {}).get("twd"),
            "back_to_work_next_day": self.back_to_work,
            "requires_evening_flight": self.evening_depart,
        }


def _build_plans(cal: dict[str, dict], from_date: date, to_date: date,
                 nights_range: range, prices, max_leave: int,
                 depart_after_work: bool = False) -> list[Plan]:
    plans: list[Plan] = []
    for depart in _iter_days(from_date, to_date):
        for nights in nights_range:
            back = depart + timedelta(days=nights)
            if back > to_date:
                continue
            window = [cal[d.isoformat()] for d in _iter_days(depart, back)
                      if d.isoformat() in cal]
            if len(window) != nights + 1:
                continue
            if any(cell["busy"] for cell in window):
                continue
            leave_dates = [cell["date"] for cell in window if cell["kind"] == WORKDAY]
            # 下班後直接去機場的話，出發那天不用請假。這不是小數點的差別 ——
            # 週五晚上飛、週日回來，請假天數從 1 天變成 0 天，整個決策就翻了。
            # 代價是回程班次的選擇會被綁死，所以標成 requires_evening_flight
            # 讓 UI 說出來，而不是偷偷把數字算漂亮。
            skipped_depart = False
            if depart_after_work and leave_dates and leave_dates[0] == depart.isoformat():
                leave_dates = leave_dates[1:]
                skipped_depart = True
            if len(leave_dates) > max_leave:
                continue
            holiday_names = sorted({cell["name"] for cell in window
                                    if cell["kind"] == HOLIDAY and cell["name"]})
            next_day = cal.get((back + timedelta(days=1)).isoformat())
            plans.append(Plan(
                depart=depart.isoformat(),
                back=back.isoformat(),
                days=nights + 1,
                nights=nights,
                leave_dates=leave_dates,
                holiday_names=holiday_names,
                price=prices.quote(depart.isoformat(), back.isoformat()) if prices else None,
                back_to_work=bool(next_day and next_day["kind"] == WORKDAY),
                blocked=False,
            ))
            plans[-1].evening_depart = skipped_depart
            if len(plans) >= MAX_CANDIDATES:
                return plans
    return plans


def _score_plan(payload: dict, leave_day_value: int) -> dict:
    """把假折成錢，得到一個可以跨組比較的數字。

    這是唯一誠實的比較方式：不折算就沒辦法回答「多請一天假換到便宜一萬一，
    值不值得」，而那正是使用者真正在問的問題。折算率放在 payload 裡一起回傳，
    使用者才知道這個排序是用什麼假設算出來的。
    """
    price = payload.get("price_twd")
    if price is None:
        payload["effective_twd"] = None
        payload["cost_per_day"] = None
        return payload
    effective = price + payload["leave_days"] * leave_day_value
    payload["effective_twd"] = round(effective)
    payload["cost_per_day"] = round(effective / max(payload["days"], 1))
    payload["leave_day_value"] = leave_day_value
    return payload


def _group(plans: list[Plan], leave_day_value: int) -> list[dict]:
    """依「請幾天假」分組。這是這個功能唯一正確的排序軸。

    混在一起排，「請 5 天玩 9 天」永遠會壓過「請 1 天玩 4 天」，但問題本來就
    是「我只想請 1 天，那最好的選擇是什麼」。分組之後每一組各自回答自己的問題。
    """
    buckets: dict[int, list[Plan]] = {}
    for plan in plans:
        buckets.setdefault(plan.leave_days, []).append(plan)

    groups = []
    for leave_days in sorted(buckets):
        members = buckets[leave_days]
        priced = [p for p in members if (p.price or {}).get("twd")]
        # 有價格的排價格，沒價格的排天數 —— 沒有觀測價的方案不該因為「便宜」
        # 而排到前面，它只是還沒被掃到。
        priced.sort(key=lambda p: ((p.price or {})["twd"], -p.days))
        unpriced = [p for p in members if not (p.price or {}).get("twd")]
        unpriced.sort(key=lambda p: (-p.days, p.depart))
        ordered = priced + unpriced

        best = priced[0] if priced else None
        best_price = (best.price or {}).get("twd") if best else None
        rows = []
        for plan in ordered:
            payload = plan.as_dict()
            price_twd = payload.get("price_twd")
            if best_price and price_twd:
                payload["vs_best_twd"] = price_twd - best_price
                payload["vs_best_days"] = plan.days - best.days
                payload["vs_best_line"] = _delta_line(price_twd - best_price,
                                                      plan.days - best.days)
            rows.append(_score_plan(payload, leave_day_value))

        prices_seen = [(p.price or {})["twd"] for p in priced]
        groups.append({
            "leave_days": leave_days,
            "title": "不用請假" if leave_days == 0 else f"請 {leave_days} 天假",
            "count": len(members),
            "best_ratio": max((p.ratio or 0) for p in members),
            "max_days": max(p.days for p in members),
            "cheapest_twd": best_price,
            "median_twd": round(median(prices_seen)) if prices_seen else None,
            "priced_count": len(priced),
            "headline": _group_headline(leave_days, ordered, best),
            "plans": rows,
        })
    return groups


def _delta_line(price_delta: int, day_delta: int) -> str:
    """「比同組最佳貴多少、多玩幾天」——使用者真正在比的那一句。"""
    if price_delta == 0 and day_delta == 0:
        return "同組最佳"
    money = ("同價" if price_delta == 0
             else f"貴 NT${price_delta:,}" if price_delta > 0
             else f"便宜 NT${abs(price_delta):,}")
    if day_delta == 0:
        return f"{money}，天數相同"
    days = f"多玩 {day_delta} 天" if day_delta > 0 else f"少玩 {abs(day_delta)} 天"
    return f"{money}，{days}"


def _group_headline(leave_days: int, ordered: list[Plan], best: Plan | None) -> str:
    if not ordered:
        return "這個請假天數下沒有可行的日期"
    longest = max(ordered, key=lambda p: p.days)
    if leave_days == 0:
        return f"完全不請假最多可以玩 {longest.days} 天（{longest.depart} 出發）"
    line = f"請 {leave_days} 天假最多可以玩 {longest.days} 天，等於一天假換 {longest.ratio} 天"
    if best and (best.price or {}).get("twd"):
        line += f"；同組最便宜 NT${best.price['twd']:,}（{best.depart} 出發）"
    return line + "。"


def optimize(
    origin: str,
    destination: str | None,
    from_date: str,
    to_date: str,
    nights_min: int = 3,
    nights_max: int = 6,
    max_leave: int = 3,
    limit_per_group: int = 6,
    depart_after_work: bool = False,
    leave_day_value: int = DEFAULT_LEAVE_DAY_VALUE,
) -> dict:
    """主入口：回傳依請假天數分組的方案表。

    `destination=None` 時只算日曆（純粹的「哪幾天請假最划算」），不查價 ——
    這本身就是一個有用的答案，而且不需要那條航線有掃描資料。
    """
    try:
        first = date.fromisoformat(from_date)
        last = date.fromisoformat(to_date)
    except (TypeError, ValueError):
        return {"error": "日期格式需為 YYYY-MM-DD"}
    if last <= first:
        return {"error": "結束日期必須晚於開始日期"}
    if (last - first).days > 400:
        return {"error": "一次最多分析一年多一點的區間"}

    nights_min = max(1, min(nights_min, 30))
    nights_max = max(nights_min, min(nights_max, 30))
    max_leave = max(0, min(max_leave, 20))

    # 日曆要往後多鋪一天，才能判斷「回來的隔天要不要上班」。
    cal = day_calendar(first, last + timedelta(days=1))
    prices = None
    if destination:
        # 候選日期集合是已知且不大的，直接把要查的日子丟給 pricebook，
        # 免得為了一個月的分析把整條航線一年的觀測全撈回來。
        wanted = [d.isoformat() for d in _iter_days(first, last)]
        prices = pricebook.RoutePrices(origin, destination, wanted)

    plans = _build_plans(cal, first, last, range(nights_min, nights_max + 1),
                         prices, max_leave, depart_after_work=depart_after_work)
    groups = _group(plans, leave_day_value)
    for group in groups:
        shown = group["plans"][:limit_per_group]
        # 標題說「最多可以玩 N 天」，清單卻按價格排 —— 那個 N 天的方案就可能
        # 被截掉，變成標題在講一個看不到的東西。永遠把它補回來。
        longest = max(group["plans"], key=lambda p: p["days"])
        if longest not in shown:
            shown.append({**longest, "pinned_reason": "這一組裡玩最久的組合"})
        group["plans"] = shown

    return {
        "origin": (origin or "").upper(),
        "destination": (destination or "").upper() or None,
        "from_date": from_date,
        "to_date": to_date,
        "nights": {"min": nights_min, "max": nights_max},
        "max_leave": max_leave,
        "depart_after_work": depart_after_work,
        "leave_day_value": leave_day_value,
        "candidates": len(plans),
        "has_prices": bool(prices and prices.has_data),
        "calendar": calendar_confidence(first, last),
        "groups": groups,
        "best": _overall_best(groups, leave_day_value),
        "personal_blocks": personal_blocks(),
    }


def _overall_best(groups: list[dict], leave_day_value: int) -> dict | None:
    """最值得推薦的一個：把假折成錢之後，每天旅行成本最低的組合。

    刻意不是「最便宜」也不是「兌換率最高」。最便宜的那個通常是請五天假去淡季
    —— 那不叫最佳化，那叫把假花光；兌換率最高的那個則常常是為了不請假多付一
    萬多塊。折算之後兩種偏差都會自己修正，而且修正的依據（一天假多少錢）是
    使用者自己給的，不是這個模組替他決定的。

    完全沒有價格資料時退回兌換率 —— 有答案總比沒有好，但要說明是哪一種答案。
    """
    priced = [plan for group in groups for plan in group["plans"]
              if plan.get("cost_per_day") is not None]
    if priced:
        best = dict(min(priced, key=lambda p: p["cost_per_day"]))
        best["basis"] = "cost_per_day"
    else:
        ranked = [plan for group in groups for plan in group["plans"]]
        if not ranked:
            return None
        best = dict(max(ranked, key=lambda p: (p.get("ratio") or p["days"] + 10, p["days"])))
        best["basis"] = "ratio_only"
    best["why"] = _why(best, leave_day_value)
    return best


def _why(plan: dict, leave_day_value: int = DEFAULT_LEAVE_DAY_VALUE) -> str:
    parts = []
    if plan["leave_days"] == 0:
        parts.append(f"完全不用請假就能玩 {plan['days']} 天")
    else:
        parts.append(f"只請 {plan['leave_days']} 天假就能玩 {plan['days']} 天"
                     f"（一天假換 {plan['ratio']} 天）")
    if plan.get("holidays"):
        parts.append("接上" + "、".join(plan["holidays"]))
    if plan.get("price_twd"):
        parts.append(f"目前觀測票價 NT${plan['price_twd']:,}")
    if plan.get("cost_per_day"):
        parts.append(f"把一天假算 NT${leave_day_value:,} 的話，平均每天 "
                     f"NT${plan['cost_per_day']:,}，是所有組合裡最低的")
    if plan.get("requires_evening_flight"):
        parts.append("前提是出發當天下班後才飛（約 19:00 之後的班機）")
    if plan.get("back_to_work_next_day"):
        parts.append("回程隔天就要上班，回程班次別挑太晚")
    return "，".join(parts) + "。"


# ---------- 個人行事曆維護 ----------

def add_block(start: str, end: str, kind: str = "busy", label: str | None = None) -> dict:
    if kind not in ("busy", "leave_taken", "prefer"):
        raise ValueError("kind 必須是 busy / leave_taken / prefer")
    try:
        if date.fromisoformat(end) < date.fromisoformat(start):
            raise ValueError("結束日期不能早於開始日期")
    except ValueError as exc:
        raise ValueError(str(exc)) from exc
    with get_session() as session:
        row = CalendarBlock(start=start, end=end, kind=kind, label=label)
        session.add(row)
        session.commit()
        return {"id": row.id, "start": row.start, "end": row.end,
                "kind": row.kind, "label": row.label}


def delete_block(block_id: int) -> bool:
    with get_session() as session:
        row = session.get(CalendarBlock, block_id)
        if row is None:
            return False
        session.delete(row)
        session.commit()
        return True
