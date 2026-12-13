"""值得打斷你的事件，以及「為什麼是現在」。

每天丟一則「大阪 NT$8,420」不是通知，是背景雜訊 —— 而背景雜訊的代價不是煩，
是**你會學會忽略這個頻道**，然後錯過真正該看的那一則。

所以這個模組的規則只有一條：**一則通知必須說得出它為什麼是今天到，而不是昨天
或明天**。說不出來的就不發。`why_now` 是每個訊號的必填欄位，不是裝飾。

七種訊號，按「有沒有硬截止日」與「錯過的代價」排序：

    STAY_DEADLINE   住宿免費取消到期    有截止日，過了就是錢
    UNBOOKED        出發近了還沒訂      有截止日，且票價通常只會往上
    TARGET          低於你設的目標價    你自己說過這個價就買
    TRIP_DOWN       整趟成本下降        含住宿的完整答案，不是半個
    NEW_LOW_30D     創 30 日新低        近期最好的一次
    RISING          連續上漲            「再等等」正在變貴
    CHECKLIST       待辦逾期            已經訂了，但事情沒辦

刻意用「30 日新低」而不是「歷史新低」當主力：一條追了半年的航線，歷史新低一年
只會出現兩三次，而那兩三次多半在你還沒決定要不要去的時候。30 日新低是「在你正
在考慮的這段時間裡，這是最好的一次」—— 那才是可以拿來行動的句子。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

try:
    from . import advice, airlines, alerts, fx, pricebook, trip_bookings, trips
    from .database import PriceHistory, StayBooking, StayTrack, TrackedFlight, get_session
    from .trip_models import Trip
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import advice
    import airlines
    import alerts
    import fx
    import pricebook
    import trip_bookings
    import trips
    from database import PriceHistory, StayBooking, StayTrack, TrackedFlight, get_session
    from trip_models import Trip

STAY_DEADLINE = "stay_deadline"
UNBOOKED = "unbooked"
TARGET = "target"
TRIP_DOWN = "trip_down"
NEW_LOW_30D = "new_low_30d"
FSC_MOAT = "fsc_moat"
RISING = "rising"
CHECKLIST = "checklist"

RANK = {STAY_DEADLINE: 7, UNBOOKED: 6, TARGET: 5, TRIP_DOWN: 4,
        NEW_LOW_30D: 3, FSC_MOAT: 3, RISING: 2, CHECKLIST: 1}

LABEL = {
    STAY_DEADLINE: "住宿免費取消即將到期",
    UNBOOKED: "出發日接近，還沒訂票",
    TARGET: "低於目標價",
    TRIP_DOWN: "整趟旅行成本下降",
    NEW_LOW_30D: "創 30 日新低",
    FSC_MOAT: "含行李價差極小，建議直上傳統航空",
    RISING: "價格連續上漲",
    CHECKLIST: "行前待辦逾期",
}

ICON = {STAY_DEADLINE: "⏳", UNBOOKED: "🎫", TARGET: "🎯", TRIP_DOWN: "🧮",
        NEW_LOW_30D: "🆕", FSC_MOAT: "✈️", RISING: "📈", CHECKLIST: "📋"}

# 連續上漲幾次才算趨勢。兩次是雜訊，三次就是「等下去正在變貴」。
RISING_STREAK = 3
# 出發前多久還沒訂就該說一聲。國際線這個時間點之後票價幾乎只往上。
UNBOOKED_DAYS = 30
# 免費取消期限前幾天提醒。留三天讓人有時間比價與改訂。
STAY_DEADLINE_DAYS = 5
NEW_LOW_WINDOW = 30
# 破紀錄破得太少就不是新聞。NT$300 是「值得為此改變行為」的下限：低於這個
# 數字，改訂的手續費與時間成本就把好處吃光了。
NEW_LOW_MIN_DROP = 300

# 每一種訊號一天最多送幾則。沒有這個上限的話，一次成功的全年掃描會同時讓
# 二十條航線刷新低點，然後這則摘要就變成一份沒有人會讀完的清單 —— 而它裡面
# 可能藏著唯一真正重要的那一條。
PER_KIND_CAP = {STAY_DEADLINE: 5, UNBOOKED: 3, TARGET: 5, TRIP_DOWN: 3,
                NEW_LOW_30D: 3, FSC_MOAT: 3, RISING: 2, CHECKLIST: 2}


class Signal:
    def __init__(self, kind, subject, title, why_now, detail=None,
                 amount=None, action=None, url=None, deadline=None):
        self.kind = kind
        self.subject = subject
        self.title = title
        self.why_now = why_now
        self.detail = detail
        self.amount = amount
        self.action = action
        self.url = url
        self.deadline = deadline

    def as_dict(self) -> dict:
        return {
            "kind": self.kind, "rank": RANK[self.kind], "label": LABEL[self.kind],
            "icon": ICON[self.kind], "subject": self.subject, "title": self.title,
            "why_now": self.why_now, "detail": self.detail, "amount": self.amount,
            "action": self.action, "url": self.url, "deadline": self.deadline,
        }

    def as_text(self) -> str:
        lines = [f"{ICON[self.kind]} {self.title}"]
        if self.detail:
            lines.append(self.detail)
        lines.append(f"↳ 為什麼現在通知：{self.why_now}")
        if self.action:
            lines.append(f"↳ 建議動作：{self.action}")
        return "\n".join(lines)


def _aware(value):
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _twd(row) -> int | None:
    if row.price_twd is not None:
        return round(row.price_twd)
    return fx.to_twd(row.best_price, row.currency or "TWD")


def _recent_prices(session, flight_id: str, days: int = 60) -> list[tuple[datetime, int]]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    rows = (session.query(PriceHistory)
            .filter(PriceHistory.flight_id == flight_id,
                    PriceHistory.best_price > 0,
                    PriceHistory.timestamp >= cutoff)
            .order_by(PriceHistory.timestamp)
            .all())
    out = []
    for row in rows:
        value = _twd(row)
        if value:
            out.append((_aware(row.timestamp), value))
    return out


def _recent_prices_with_airline(session, flight_id: str, days: int = 60) -> list[tuple[datetime, int, str | None]]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    rows = (session.query(PriceHistory)
            .filter(PriceHistory.flight_id == flight_id,
                    PriceHistory.best_price > 0,
                    PriceHistory.timestamp >= cutoff)
            .order_by(PriceHistory.timestamp)
            .all())
    out = []
    for row in rows:
        value = _twd(row)
        if value:
            out.append((_aware(row.timestamp), value, row.airline))
    return out


# ---------- 個別訊號 ----------

def fsc_moat_signal(
    subject_id: str,
    route_label: str,
    fsc_base_twd: float,
    fsc_airline: str | None,
    lcc_base_twd: float,
    lcc_airline: str | None,
    *,
    threshold_twd: float = airlines.DEFAULT_FSC_MOAT_TWD,
) -> Signal | None:
    """Emit FSC_MOAT signal when all_in_fsc - all_in_lcc <= threshold_twd."""
    rec = advice.compare_fsc_lcc_moat(
        fsc_base_twd, fsc_airline, lcc_base_twd, lcc_airline, threshold_twd=threshold_twd
    )
    if not rec:
        return None
    fsc_zh = airlines.zh(fsc_airline) or fsc_airline or "傳統航空"
    lcc_zh = airlines.zh(lcc_airline) or lcc_airline or "廉價航空"
    return Signal(
        FSC_MOAT,
        subject_id,
        f"{route_label} 建議直上 {fsc_zh}（含行李差僅 NT${rec['gap_twd']:,}）",
        rec["reason"],
        detail=(
            f"{fsc_zh} 含稅全包 NT${rec['fsc_all_in_twd']:,} vs "
            f"{lcc_zh} 加購行李選位後約 NT${rec['lcc_all_in_twd']:,}"
        ),
        amount=rec["fsc_all_in_twd"],
        action=f"改看 {fsc_zh}，含托運選位幾乎同價卻有較佳服務與保障",
    )


def flight_signals(
    flight: TrackedFlight,
    series: list[tuple],
    rule: dict,
    now: datetime,
    *,
    airline: str | None = None,
    tiered: bool = False,
) -> list[Signal]:
    if not series:
        return []
    # Support both (ts, price) and (ts, price, airline) tuples.
    norm_series: list[tuple[datetime, int, str | None]] = []
    for item in series:
        if len(item) >= 3:
            norm_series.append((item[0], item[1], item[2]))
        else:
            norm_series.append((item[0], item[1], airline))

    prices = [p for _, p, _ in norm_series]
    current = prices[-1]
    eff_airline = airline or norm_series[-1][2]
    route = f"{flight.origin} → {flight.destination} {flight.date}"
    if flight.return_date:
        route += f"–{flight.return_date[5:]}"
    out: list[Signal] = []

    target = flight.target_price
    target_twd = fx.to_twd(target, flight.currency or "TWD") if target else None
    if rule.get("on_target") and target_twd and current <= target_twd:
        out.append(Signal(
            TARGET, flight.id, f"{route} 低於目標價",
            f"你設的目標是 NT${target_twd:,}，現在 NT${current:,}，"
            f"低了 NT${target_twd - current:,}。",
            detail=f"目前 NT${current:,}",
            amount=current,
            action="這是你自己設定的買點，可以直接下手"))

    cutoff = now - timedelta(days=NEW_LOW_WINDOW)
    window_items = [(p, a) for ts, p, a in norm_series if ts >= cutoff]
    window = [p for p, _ in window_items]
    # 「持平」不是新低。一條航線的最低價常常連續好幾天一模一樣（同一個艙位還
    # 沒賣掉），每天為此發一則就是最典型的雜訊 —— 而且第二則開始，那句「這是
    # 最低的一次」已經不是新資訊了。所以要求嚴格更低，而且低得有感：
    # 少 NT$100 不值得打斷任何人。
    if tiered and len(window_items) >= 5:
        tier = airlines.tier_of(eff_airline)
        thresh = advice.tier_thresholds(tier)
        earlier_items = window_items[:-1]
        same_tier_earlier = [
            p for p, a in earlier_items
            if a is not None and airlines.tier_of(a) == tier
        ]
        pool = same_tier_earlier if len(same_tier_earlier) >= 4 else [p for p, _ in earlier_items]
        z_stats = advice.modified_z_score(current, pool)
        med = z_stats["median"]
        z_val = z_stats["z_score"]
        mad_val = z_stats["mad"]
        disc_pct = round((med - current) / med * 100, 1) if med and med > 0 else 0.0
        drop_from_med = round(med - current) if med else 0
        all_in = advice.all_in_summary(current, eff_airline)
        if (
            med is not None
            and current < med
            and drop_from_med >= NEW_LOW_MIN_DROP
            and (
                disc_pct >= thresh["min_discount_pct"]
                or (mad_val is not None and mad_val > 0 and z_val is not None and z_val <= thresh["z_threshold"])
            )
        ):
            out.append(Signal(
                NEW_LOW_30D,
                flight.id,
                f"{route}（{tier}）達分層低價門檻",
                (
                    f"同級 {tier} 近 {NEW_LOW_WINDOW} 天中位價 NT${round(med):,}，"
                    f"現價 NT${current:,}（低 {disc_pct:.1f}%，Modified Z={z_val:.2f}，"
                    f"含行李選位估 NT${all_in['all_in_twd']:,}）。"
                ),
                detail=f"NT${current:,}（All-in 估 NT${all_in['all_in_twd']:,}）",
                amount=current,
                action="已達同級航空統計低價門檻，可優先評估",
            ))
    elif len(window) >= 5:
        earlier = window[:-1]
        previous_low = min(earlier) if earlier else None
        drop = (previous_low - current) if previous_low is not None else 0
        if previous_low is not None and current < previous_low and drop >= NEW_LOW_MIN_DROP:
            out.append(Signal(
                NEW_LOW_30D, flight.id, f"{route} 創 {NEW_LOW_WINDOW} 日新低",
                f"這 {NEW_LOW_WINDOW} 天觀測了 {len(window)} 次，這是最低的一次，"
                f"比先前的低點 NT${previous_low:,} 再少 NT${drop:,}。",
                detail=f"NT${current:,}",
                amount=current,
                action="近期最好的一次，但不保證不會再更低"))

    if len(prices) >= RISING_STREAK + 1:
        tail = prices[-(RISING_STREAK + 1):]
        if all(b > a for a, b in zip(tail, tail[1:])):
            climb = tail[-1] - tail[0]
            out.append(Signal(
                RISING, flight.id, f"{route} 連續 {RISING_STREAK} 次上漲",
                f"連續 {RISING_STREAK} 次觀測都比前一次高，總共漲了 NT${climb:,}。"
                "「再等等」現在的成本是往上的。",
                detail=f"NT${tail[0]:,} → NT${current:,}",
                amount=current,
                action="如果本來就打算去，這是縮短觀望期的訊號"))
    return out


def trip_signals(trip: dict, now: date) -> list[Signal]:
    out: list[Signal] = []
    try:
        depart = date.fromisoformat(trip["depart_date"])
    except (TypeError, ValueError):
        return out
    days_left = (depart - now).days
    label = trip["name"]

    if trip["status"] != "booked" and 0 < days_left <= UNBOOKED_DAYS:
        out.append(Signal(
            UNBOOKED, trip["id"], f"{label} 還有 {days_left} 天出發，還沒標記已訂",
            f"距出發只剩 {days_left} 天。國際線在這個時間點之後，票價幾乎只往上走，"
            "而且好的班次會先賣完。",
            action="訂好了就標成已訂，這則提醒會停；還在考慮就看一下訂票前檢查",
            deadline=depart.isoformat()))

    movement = trips.cost_movement(trip["id"])
    if movement and movement["direction"] == "down" and abs(movement["delta_total"]) >= 500:
        out.append(Signal(
            TRIP_DOWN, trip["id"], f"{label} 整趟成本下降",
            movement["line"],
            detail=f"目前整趟約 NT${movement['total_twd']:,}",
            amount=movement["total_twd"],
            action="這是含住宿的完整數字，比單看機票可靠"))

    # 每一段住宿各自一個期限。只看 trip 上的摘要欄位的話，大阪那間到期提醒了，
    # 京都那間要等大阪那間過期之後才輪得到 —— 兩個期限常常只差一兩天。
    deadlines = trip_bookings.cancel_deadlines(trip["id"])
    if not deadlines and trip.get("stay_free_cancel_until"):
        deadlines = [{"name": None, "deadline": trip["stay_free_cancel_until"]}]
    for entry in deadlines:
        deadline = entry["deadline"]
        stay_label = f"「{entry['name']}」" if entry["name"] and len(deadlines) > 1 else ""
        try:
            due = date.fromisoformat(deadline[:10])
            left = (due - now).days
            if 0 <= left <= STAY_DEADLINE_DAYS:
                out.append(Signal(
                    STAY_DEADLINE, trip["id"],
                    f"{label} 的住宿{stay_label}免費取消剩 {left} 天",
                    f"{deadline} 之後取消就要付錢了。在那之前重新比一次價，"
                    "跌了可以改訂，漲了就是你已經鎖住了上限。",
                    action="現在去比一次價，這是最後一次免費反悔的機會",
                    deadline=due.isoformat()))
        except ValueError:
            pass

    overdue = [t for t in trips.checklist(trip["id"]) if t["overdue"]]
    if overdue and days_left is not None and days_left >= 0:
        first = overdue[0]
        out.append(Signal(
            CHECKLIST, trip["id"], f"{label} 有 {len(overdue)} 件行前待辦逾期",
            f"「{first['label']}」應該在 {first['due_date']} 之前完成，"
            f"距出發剩 {days_left} 天。",
            action="打開我的旅程處理掉，或把不需要的項目刪掉"))
    return out


# ---------- 彙整 ----------

def collect(now: datetime | None = None) -> list[dict]:
    """全部訊號，最該看的排最前面。"""
    now = now or datetime.now(timezone.utc)
    # 「還有幾天出發」問的是本機日曆上的今天，不是 UTC 的今天。這裡少了
    # astimezone() 的時候，台北時間半夜零點到早上八點之間 now.date() 還停在
    # 前一天，倒數就會比旅程卡（trips.py 用 date.today()）多算一天 —— 同一頁
    # 上兩個地方講不同的數字。
    today = now.astimezone().date()
    today_str = today.isoformat()
    out: list[Signal] = []

    with get_session() as session:
        flights = (session.query(TrackedFlight)
                   .filter(~TrackedFlight.id.like("%-OW"))
                   .filter(TrackedFlight.date >= today_str)
                   .all())
        rules = alerts.rules_for([f.id for f in flights])
        route_quotes: dict[tuple, list[tuple[TrackedFlight, int, str | None]]] = {}
        for flight in flights:
            rule = rules.get(flight.id, {})
            if rule.get("paused"):
                continue
            series = _recent_prices_with_airline(session, flight.id)
            out.extend(flight_signals(flight, series, rule, now))
            if series:
                _ts, latest_price, latest_airline = series[-1]
                key = (flight.origin, flight.destination, flight.date, flight.return_date)
                route_quotes.setdefault(key, []).append((flight, latest_price, latest_airline))

        for (orig, dest, dep_d, ret_d), items in route_quotes.items():
            fsc_items = [(fl, p, a) for fl, p, a in items if airlines.tier_of(a) == "FSC"]
            lcc_items = [(fl, p, a) for fl, p, a in items if airlines.tier_of(a) == "LCC"]
            if fsc_items and lcc_items:
                best_fsc = min(fsc_items, key=lambda x: airlines.all_in_price_twd(x[1], x[2]))
                best_lcc = min(lcc_items, key=lambda x: airlines.all_in_price_twd(x[1], x[2]))
                route_lbl = f"{orig} → {dest} {dep_d}" + (f"–{ret_d[5:]}" if ret_d else "")
                moat = fsc_moat_signal(
                    best_fsc[0].id, route_lbl,
                    best_fsc[1], best_fsc[2],
                    best_lcc[1], best_lcc[2],
                )
                if moat:
                    out.append(moat)

    for trip in trips.listing():
        out.extend(trip_signals(trip, today))

    # 同一種訊號先按金額排，再各自砍到上限。砍掉的不是隨機的幾則，是那一類
    # 裡面最不值得看的幾則。
    out.sort(key=lambda s: (-RANK[s.kind], -(s.amount or 0)))
    kept, seen = [], {}
    for signal in out:
        used = seen.get(signal.kind, 0)
        if used >= PER_KIND_CAP.get(signal.kind, 3):
            continue
        seen[signal.kind] = used + 1
        kept.append(signal)
    return [signal.as_dict() for signal in kept]


def collect_all(now: datetime | None = None) -> list[dict]:
    """不套每類上限的完整清單 —— App 裡的「全部訊號」頁用的是這個。

    通知要克制，畫面不用：使用者主動打開清單的時候，他要的是全部。
    """
    saved = dict(PER_KIND_CAP)
    try:
        PER_KIND_CAP.update({k: 999 for k in PER_KIND_CAP})
        return collect(now)
    finally:
        PER_KIND_CAP.clear()
        PER_KIND_CAP.update(saved)


def digest(limit: int = 8, now: datetime | None = None) -> dict:
    """要送出去的那一則訊息，以及它為什麼值得送。

    空的時候回 `send=False`。「今天沒事」不需要每天講一次 —— 說一次沒事的成本
    是下一次有事的時候你不會認真看。
    """
    items = collect(now)
    if not items:
        return {"send": False, "count": 0, "items": [], "text": "",
                "reason": "今天沒有任何符合條件的事件"}
    top = items[:limit]
    header = f"FlightClaw · {len(items)} 件事"
    body = "\n\n".join(
        Signal(i["kind"], i["subject"], i["title"], i["why_now"],
               i["detail"], i["amount"], i["action"]).as_text()
        for i in top
    )
    footer = ""
    if len(items) > limit:
        footer = f"\n\n（還有 {len(items) - limit} 件較次要的，打開 App 看）"
    return {
        "send": True,
        "count": len(items),
        "items": items,
        "text": f"{header}\n\n{body}{footer}",
        "by_kind": {kind: [i for i in items if i["kind"] == kind] for kind in RANK},
    }
