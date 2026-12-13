"""當地行程：訂了票之後，這幾天實際要去哪、怎麼走。

`trips.py` 回答「這趟什麼時候去、總共多少錢」，這裡回答「10/14 早上九點半人在哪」。
觸發點是使用者選定了一張機票 —— 在那之前談行程都是空的（日期會變、目的地會變），
在那之後行程反過來決定住宿該訂在哪（M3）。

## 這個檔案裡最重要的一件事：排程不是 LLM 做的

`schedule_day()` 是純函式，同一份輸入排出同一個結果，沒有模型參與。理由是實測出來
的三種錯，而且三種都不會自己說：

  1. **模型會自己編 travel time。**「從清水寺走到金閣寺 20 分鐘」—— 實際搭巴士 45 分。
     它手上沒有數字時不會沉默，會給一個聽起來合理的。
  2. **它排不出最短路徑，但看起來排得出。** 6 個點有 720 種順序，它給的是「唸起來
     順」的那個，不是走起來短的那個。
  3. **它會把公休日排進去。** 搜尋結果裡明明有營業時間，讀了，然後在寫散文的時候忘了。

所以模型的工作只有兩件：決定「找什麼」（M2 的 Collect），以及把這裡的結構化輸出
翻成人話。**它不准產生任何時間或順序。**

## M1 的估算，以及為什麼估算要看得出來是估算

還沒接 Google Routes，所有移動時間都是直線距離換算的（`_estimate_leg`）。這是有用的
—— 它分得出「走路 4 分」和「要搭車 40 分」，而那正是「這天塞不塞得下」需要的解析度。

但它一定要標成估算。一個「走路 12 分」如果其實是直線 950 公尺、中間隔一條河，
使用者是到了現場才知道，而他不會怪自己看錯。所以每一段都帶 `basis='estimated'`，
UI 一律加上 ~ 與說明。接上 Google 之後同一個欄位變成 `'google'`，畫面自己會變準。
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

try:
    from . import cities
    from .database import get_session
    from .itinerary_models import (
        ItineraryDay, ItineraryItem, ItineraryJob, ItineraryLeg, ItineraryVersion,
    )
    from .trip_models import Trip
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import cities
    from database import get_session
    from itinerary_models import (
        ItineraryDay, ItineraryItem, ItineraryJob, ItineraryLeg, ItineraryVersion,
    )
    from trip_models import Trip

CANDIDATE, SCHEDULED, OVERFLOW, DROPPED = "candidate", "scheduled", "overflow", "dropped"

# 一個點預設待多久。使用者可以改，模型（M2）可以建議但會被夾限在 5..480。
# 這些數字不是憑感覺：它們只需要準到能回答「這天塞不塞得下」，再細就是假精確。
DEFAULT_DWELL = {
    "sight": 60,
    "food": 60,
    "shop": 90,
    "activity": 120,
    "rest": 30,
    "transport": 15,   # 車站／機場的轉乘緩衝
    "stay": 0,         # 住宿是起訖點，不是停留
}
KINDS = tuple(DEFAULT_DWELL)
DWELL_MIN, DWELL_MAX = 5, 480

# ---------- 一天不是只有景點 ----------
#
# 排程器最初把吃飯與進出場館的時間當成零。結果是一份「09:00 清水寺、11:00 結束」
# 的行程：畫面上看起來這天只排了一個點還有一整個下午，實際上人是要吃午餐的，
# 而那頓飯連同走去餐廳、排隊、坐下，很容易就是一個半小時。
#
# 把這兩件事算進去之後，「這天塞不塞得下」的答案才是對的 —— 而那是這個排程器
# 唯一要回答的問題。少算它們，排出來的每一天都會比實際上早結束兩三個小時，
# 於是使用者把行程排滿，到了現場才發現走不完。

# 用餐時段。這是「幾點吃」，不是「吃多久」——
# 一頓 12:00 的午餐排到 15:30 去吃，時間上塞得下，實際上那天沒有人這樣過。
# `query` 是搜尋這一餐要用的字，預設就是 label。早餐不一樣：搜「早餐」在日本
# 回的是連鎖店與飯店自助餐，而使用者要的是那種開門就有人在排的咖啡店 ——
# 所以這一餐明講「咖啡廳」。這也是 label 與 query 要分開兩個欄位的唯一理由。
#
# **早餐的時段刻意收在 09:30 之前，而不是 10:00。** 判準是 `meal_slots_in`：
# 時段跟這一天的時間窗要重疊到吃得完一頓（45 分）才算數。預設的一天是
# 09:00 開始，跟 07:30–09:30 只重疊 30 分鐘 —— 所以**預設不排早餐**。
# 把它拉到 10:00 的話每一天都會多一頓 45 分鐘的飯，整份行程往後推、每天少一個點，
# 而使用者只是想「有的話可以排」，不是想被安排。要早餐就把那一天的開始時間
# 調到 08:45 以前 —— 那本來就是他在講「我那天要早起」。
MEAL_SLOTS = (
    {"slot": "breakfast", "label": "早餐", "start": "07:30", "end": "09:30",
     "hold": 45, "query": "早餐 咖啡廳"},
    {"slot": "lunch", "label": "午餐", "start": "11:30", "end": "14:00", "hold": 60},
    {"slot": "dinner", "label": "晚餐", "start": "17:30", "end": "20:30", "hold": 75},
)
MEAL_SLOT_KEYS = tuple(m["slot"] for m in MEAL_SLOTS)
# 一個 food 項目要跟時段重疊多久，才算「這一餐已經有著落了」。
# 15 分鐘的甜點店不算解決午餐，90 分鐘的市場算。
MEAL_COVER_MIN = 30
# 「快到飯點了」的容忍範圍。一站會蓋過整個餐期時，提前這麼多分鐘先去吃。
EARLY_MEAL_MIN = 30

# 每一段路要多留的門口時間：找入口、買票、寄物、上廁所、拍完照才走。
# 它不加進 leg 的時間裡（那是 Google 給的數字，不能改），而是另外累加 ——
# 畫面上要分得出「車程 45 分」和「另外抓 10 分鐘的緩衝」。
TRANSITION_MIN = 10

# 節奏。同樣一個 12 小時的時間窗，這三種人排出來的天數不一樣：
#   dwell 是每個點待多久的係數、fill 是願意把一天填多滿、
#   transition 是每一段路的門口時間、meal 是每頓飯的加成。
PACE = {
    "relaxed": {"label": "悠閒", "dwell": 1.3, "fill": 0.85, "transition": 12, "meal": 15},
    "normal": {"label": "適中", "dwell": 1.0, "fill": 0.90, "transition": 10, "meal": 0},
    "packed": {"label": "緊湊", "dwell": 0.85, "fill": 1.0, "transition": 7, "meal": -10},
}
DEFAULT_PACE = "normal"

# 估「這天排得下幾個點」用的兩個平均值。它們只要準到能回答「三個還是六個」，
# 再細就是假精確 —— 真正的時間由排程器用實際的停留與路線算。
AVG_DWELL_MIN = 75             # 一個點平均待多久
AVG_HOP_MIN = 15               # 同一區裡兩個點之間平均要移動多久
MAX_STOPS_PER_DAY = 8          # 再多就不是玩，是打卡

# 估算模型。走得到就走路，市內就當公車電車，城際就當火車。
# 這三條線的位置比它們的精度重要 —— 要的是「走路 / 市內搭車 / 要坐火車」這三個分界。
WALK_MAX_M = 1200.0            # 直線 1.2 km 以上就不假設用走的
TRANSIT_DETOUR = 1.3
TRANSIT_M_PER_MIN = 300.0      # 約 18 km/h，門到門、含走到車站
TRANSIT_OVERHEAD_MIN = 8.0     # 等車與轉乘。少了這個，短程搭車會被算得比走路還快
# 城際那一段。**這一層是後來補的，而它補的是一個會把整個功能關掉的錯**：
# 用市內公車的 18 km/h 去估京都→奈良（直線 35 公里），會算出單程 167 分鐘，
# 於是「當日來回」的判斷說它不可能 —— 一個 45 分鐘的電車車程被排除掉了。
# 估算只在 Google 查不到的時候用，所以這裡取的是保守值（門到門 50 km/h，
# 含買票與轉乘 20 分），寧可少排一趟遠程，也不要排一趟回不來的。
INTERCITY_MIN_M = 15000.0
INTERCITY_DETOUR = 1.2
INTERCITY_M_PER_MIN = 833.0    # 約 50 km/h 門到門
INTERCITY_OVERHEAD_MIN = 20.0

MAX_DAYS = 45                  # 超過就不是一趟旅行了，是搬家
MAX_ITEMS_PER_DAY = 24

WEEKDAY_ZH = "一二三四五六日"


def _utcnow():
    return datetime.now(timezone.utc)


# ---------- 時間與距離的人話 ----------

def _to_min(hhmm: str | None, fallback: int) -> int:
    try:
        hh, mm = str(hhmm).split(":")
        return max(0, min(int(hh) * 60 + int(mm), 24 * 60))
    except (ValueError, AttributeError):
        return fallback


def _to_hhmm(minutes: int) -> str:
    minutes = max(0, int(round(minutes)))
    return f"{minutes // 60 % 24:02d}:{minutes % 60:02d}"


def _spoken_duration(minutes: float | None) -> str | None:
    """「45 分」「1 小時 20 分」。沒有人用「2700 秒」規劃行程。"""
    if minutes is None:
        return None
    minutes = max(1, int(round(minutes)))
    if minutes < 60:
        return f"{minutes} 分"
    hours, rest = divmod(minutes, 60)
    return f"{hours} 小時" if rest == 0 else f"{hours} 小時 {rest} 分"


def _spoken_distance(metres: float | None) -> str | None:
    if metres is None:
        return None
    if metres < 1000:
        return f"{int(round(metres / 10) * 10)} 公尺"
    return f"{metres / 1000:.1f} 公里"


# ---------- 營業時間 ----------

def _hours_for_weekday(hours_json: str | None, weekday: int):
    """回傳 None（不知道）／[]（公休）／[(開, 關)] 分鐘區間。

    **不知道就是不知道。** 缺欄位時排程不會假設它開著，也不會假設它關著 ——
    它會照排，然後在那一項掛上「營業時間未知」。假設任何一邊都會出事：假設關著
    會刪掉使用者想去的地方，假設開著會讓他白跑一趟。
    """
    if not hours_json:
        return None
    try:
        data = json.loads(hours_json)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    if weekday in (data.get("closed_weekdays") or []):
        return []
    periods = data.get("periods") or {}
    spans = periods.get(str(weekday)) or periods.get(weekday)
    if spans is None:
        return None
    out = []
    for span in spans:
        try:
            out.append((_to_min(span[0], 0), _to_min(span[1], 24 * 60)))
        except (IndexError, TypeError):
            continue
    return out


# ---------- 吃飯與一天的時間預算 ----------

def pace_conf(pace: str | None) -> dict:
    return PACE.get(pace or DEFAULT_PACE) or PACE[DEFAULT_PACE]


def meal_slots_in(window_start: int, window_end: int, pace: str | None = None) -> list[dict]:
    """這個時間窗裡會經過哪幾餐。

    判準是**時段跟時間窗有沒有重疊到吃得完一頓飯**，不是「有沒有跨過中午」。
    一天排到 15:00 就結束的話，晚餐不該憑空出現在行程上；排到 21:00 的話，
    一份沒有晚餐的行程就是在騙人 —— 他還是會吃，只是變成臨時找，而那正是
    「排了一整天卻覺得很趕」的來源。
    """
    bump = pace_conf(pace)["meal"]
    out = []
    for meal in MEAL_SLOTS:
        start, end = _to_min(meal["start"], 0), _to_min(meal["end"], 24 * 60)
        hold = max(30, meal["hold"] + bump)
        if min(end, window_end) - max(start, window_start) >= hold:
            out.append({**meal, "start_min": start, "end_min": end, "hold": hold})
    return out


def _meal_window_of(slot: str | None) -> tuple[int, int] | None:
    """指定了餐期的項目，最早／最晚能開始的時間。"""
    if not slot:
        return None
    for meal in MEAL_SLOTS:
        if meal["slot"] == slot:
            return (_to_min(meal["start"], 0), _to_min(meal["end"], 24 * 60))
    return None


def day_budget(window_start: str | None, window_end: str | None, *,
               one_way_min: float = 0, pace: str | None = None,
               overhead_min: int = 0) -> dict:
    """一天到底裝得下幾個點。

    **這是這一輪最重要的一個改動。** 原本「每天排 N 個點」的 N 是使用者在畫面上
    填的一個數字，跟那一天有多長、要不要出遠門、要不要吃兩頓飯都沒有關係 ——
    於是京都十五天的行程長成每天兩個點、11:00 就結束，而九月的京都天黑在 18:20。

    改成從時間反推：

        可用時間 = 時間窗 − 來回車程 − 吃飯 − 機場接送
        點數     = 可用時間 × 填滿係數 ÷ (平均停留 + 門口時間 + 區內移動)

    出遠門的一天因此自己會排得比較少 —— 不是因為誰規定，是因為車程真的吃掉了
    兩個小時。
    """
    conf = pace_conf(pace)
    start = _to_min(window_start, 9 * 60)
    end = _to_min(window_end, 21 * 60)
    window_min = max(0, end - start)
    meals = meal_slots_in(start, end, pace)
    meal_min = sum(m["hold"] for m in meals)
    round_trip = int(round((one_way_min or 0) * 2))
    on_site = window_min - round_trip - meal_min - max(0, overhead_min)
    per_stop = AVG_DWELL_MIN * conf["dwell"] + conf["transition"] + AVG_HOP_MIN
    # 進位門檻放在 0.6 而不是 0.5：多排一個點的代價（走不完、被擠掉）比少排一個
    # （多出兩小時自由時間）大。但也不能一律往下砍 —— 那會讓悠閒節奏的一天
    # 只排一個點，而那不是悠閒，是空白。
    stops = int((max(0, on_site) * conf["fill"] + per_stop * 0.4) // per_stop)
    return {
        "pace": pace or DEFAULT_PACE,
        "window_start": _to_hhmm(start),
        "window_end": _to_hhmm(end),
        "window_min": window_min,
        "round_trip_min": round_trip,
        "one_way_min": int(round(one_way_min or 0)),
        "overhead_min": max(0, overhead_min),
        "meal_min": meal_min,
        "meals": [{"slot": m["slot"], "label": m["label"], "hold": m["hold"]} for m in meals],
        "on_site_min": max(0, on_site),
        "suggested_stops": max(1, min(stops, MAX_STOPS_PER_DAY)) if on_site > 0 else 0,
    }


# ---------- 移動估算 ----------

def _estimate_leg(lat1, lon1, lat2, lon2) -> dict:
    straight = cities.distance_m(lat1, lon1, lat2, lon2)
    if straight <= WALK_MAX_M:
        mode = "WALK"
        metres = straight * cities.WALK_DETOUR
        minutes = metres / cities.WALK_M_PER_MIN
    elif straight <= INTERCITY_MIN_M:
        mode = "TRANSIT"
        metres = straight * TRANSIT_DETOUR
        minutes = TRANSIT_OVERHEAD_MIN + metres / TRANSIT_M_PER_MIN
    else:
        mode = "TRANSIT"
        metres = straight * INTERCITY_DETOUR
        minutes = INTERCITY_OVERHEAD_MIN + metres / INTERCITY_M_PER_MIN
    minutes = max(1, int(round(minutes)))
    return {
        "travel_mode": mode,
        "duration_seconds": minutes * 60,
        "distance_meters": int(round(metres)),
        "duration_text": _spoken_duration(minutes),
        "distance_text": _spoken_distance(metres),
        "basis": "estimated",
        "minutes": minutes,
    }


# ---------- 排序：最近鄰 + 2-opt ----------

def _path_cost(seq: list[dict], start: int | None, cost) -> float:
    total = 0.0
    prev = start
    for point in seq:
        if prev is not None:
            total += cost(prev, point["node"])
        prev = point["node"]
    return total


def _order(points: list[dict], start: int | None, cost, score=None) -> list[dict]:
    """把一天的點排成走起來最快的順序。

    最近鄰起手、2-opt 收尾。N ≤ 24，毫秒級。並列時用 id 決勝負，因為**同一份輸入
    必須排出同一個結果** —— 一個每次重整都換順序的行程，使用者沒辦法拿它跟朋友討論。

    沒有起點錨的時候，目前排最前面的那個點就是起點，而且固定不動：那是使用者
    自己拖過去的，重排不該把它移走。

    `cost(i, j)` 給的是**秒**，不是公尺。接上 Routes API 之後這個差別是實質的：
    直線最短的順序不等於走最快的順序（單行道、河、要繞去車站）。而就算沒接，
    估算器的走路／搭車兩段也讓時間不再單調對應距離 —— 1.2 公里用走的 20 分，
    1.3 公里搭車 14 分。排距離會排出一個比較慢的行程。

    `score(order)` 有給的話，2-opt 改用它評分，而 `cost` 只負責最近鄰的起手式。
    這是為了營業時間：**移動最短的順序不等於最早結束的順序。** 實測大阪第二天，
    只看移動排出 飯店→梅田空中庭園→大阪城，而梅田 09:30 才開、大阪城 09:00 就開 ——
    先去了還沒開門的那家，站在門口等 16 分鐘。八天的行程這樣累積了 78 分鐘。
    排程器的賣點是排得比使用者自己排好，這種等待直接抵銷掉它。
    """
    if len(points) <= 1:
        return list(points)

    head: list[dict] = []
    remaining = list(points)
    if start is None:
        head = [remaining.pop(0)]
        start = head[0]["node"]

    route: list[dict] = []
    cur = start
    while remaining:
        idx = min(range(len(remaining)),
                  key=lambda i: (cost(cur, remaining[i]["node"]), remaining[i]["id"]))
        chosen = remaining.pop(idx)
        route.append(chosen)
        cur = chosen["node"]

    # 2-opt：整段反轉能變好就反轉。重算整條而不是算差值 —— N 這麼小，
    # 少一個算錯 delta 的機會比省下的迴圈值錢。
    evaluate = (lambda seq: score(head + seq)) if score else \
               (lambda seq: (_path_cost(seq, start, cost),))
    for _ in range(60):
        improved = False
        base = evaluate(route)
        for i in range(len(route) - 1):
            for j in range(i + 1, len(route)):
                candidate = route[:i] + route[i:j + 1][::-1] + route[j + 1:]
                candidate_score = evaluate(candidate)
                if candidate_score < base:
                    route, base, improved = candidate, candidate_score, True
        # or-opt：把**單一個點**搬到別的位置。
        #
        # 2-opt 只會反轉整段，所以它搬不動「這家午餐店應該提前到第三站」——
        # 那需要把一個點抽出來、插到前面去，而任何一次反轉都會順便打亂其他點。
        # 實測（京都 15 天的乾跑）有 3 天的午餐排到 14:40、16:37、16:33，
        # 而每一天都只要把那一家往前搬一格就解決了：分數（餐點遲到分鐘數是第二個
        # 鍵）明明比較好，2-opt 就是走不到那個排列。
        #
        # N ≤ 24，這一段是 O(N²) 的重算，毫秒級。並列時保留原順序，
        # 所以同一份輸入仍然排出同一個結果。
        for i in range(len(route)):
            for j in range(len(route)):
                if i == j or j == i + 1:
                    continue
                moved = route[:i] + route[i + 1:]
                target = j if j < i else j - 1
                candidate = moved[:target] + [route[i]] + moved[target:]
                candidate_score = evaluate(candidate)
                if candidate_score < base:
                    route, base, improved = candidate, candidate_score, True
        if not improved:
            break

    return head + route


def _serve_meals(pending: list[dict], clock: int, projected_end: int,
                 window_end: int, out: list[dict], *, trailing: bool = False) -> int:
    """該吃飯了就吃飯，回傳吃完之後的時鐘。

    判斷只有兩條，而且都是為了同一件事 —— **不要在該吃飯的時候還在路上**：

      1. 已經進到用餐時段了（`clock >= start`）→ 現在吃。
      2. 快到了（差 `EARLY_MEAL_MIN` 以內），而下一站會做到超過時段結束
         （`projected_end > end`）→ 先吃再走。

    第 2 條是重點。少了它，一個 11:00 開始、三小時的行程會把午餐推到 14:10 ——
    時間軸上看起來很順，實際上是餓著肚子逛了三個小時。

    而第 2 條的「快到了」也是必要的：少了它，一個 09:00 開始、八小時的行程會在
    09:00 就決定「這一站會蓋過午餐，先吃吧」，然後在原地空等到 11:30。
    那不是提早吃飯，那是兩個半小時的空白。

    塞不進時間窗（例如晚餐時段整個在使用者設的結束時間之後）就**不硬塞**，
    標成 skipped 由呼叫端說出來。硬塞一頓 21:30 的晚餐，等於默默把使用者
    設的時間窗改掉。
    """
    for meal in pending:
        if meal.get("done"):
            continue
        if clock >= meal["end_min"]:
            meal["done"] = True
            meal["missed"] = True
            continue
        early = (clock >= meal["start_min"] - EARLY_MEAL_MIN
                 and projected_end > meal["end_min"])
        if not (trailing or clock >= meal["start_min"] or early):
            continue
        start = max(clock, meal["start_min"])
        if start + meal["hold"] > window_end:
            meal["done"] = True
            meal["skipped"] = True
            continue
        meal["done"] = True
        meal["at"] = start
        out.append({
            "slot": meal["slot"], "label": meal["label"],
            "start": _to_hhmm(start), "end": _to_hhmm(start + meal["hold"]),
            "start_min": start, "minutes": meal["hold"],
            "kind": "meal_hold", "trailing": trailing,
        })
        clock = start + meal["hold"]
    return clock


def _simulate(order: list[dict], ctx: dict) -> dict:
    """給一個順序，算出這一天實際長什麼樣。**純函式，不碰 DB，不寫任何東西。**

    抽出來是為了讓排序能夠評估「真正的結果」而不是「移動時間總和」——
    營業時間、等開門、吃飯、時間窗、塞不下，全部在這裡發生，所以排序才問得出
    「這個順序幾點結束、有幾個塞不下、有沒有在正常時間吃到飯」。

    這也是唯一一份裝箱邏輯。抽成純函式最大的風險是被複製成兩份然後慢慢分歧；
    `schedule_day` 因此不自己再算一次，它拿這裡回傳的結果去寫 DB。

    塞不下的那一個**跳過，後面的繼續試**，不是截斷：截斷會讓第 5 個三小時的行程
    順帶犧牲第 6 個二十分鐘的，而使用者對後者的期待沒有理由被前者連坐。

    這一版多算三件真的會花掉時間的事：

      * **吃飯**（`_serve_meals`）。沒有指定餐廳的那一餐，留一段時間出來，
        不是假裝那一小時不存在。
      * **門口時間**（`transition_min`）。leg 的數字不動 —— 那是 Google 給的，
        改了就沒有人知道哪個是真的 —— 另外累加成 `slack`。
      * **回住宿**（`return_min`）。一天不是在最後一個景點結束的，是在回到床上
        結束的。出遠門的那一天，這一段就是一個多小時。
    """
    leg_table = ctx["leg_table"]
    items = ctx["items"]
    window_end = ctx["window_end"]
    transition = ctx.get("transition_min") or 0
    home = ctx.get("return_min") or {}

    clock = ctx["window_start"]
    prev_node = ctx["start_node"]
    stops: list[dict] = []
    overflow: list[dict] = []
    meals_out: list[dict] = []
    pending = [dict(m) for m in (ctx.get("meals") or [])]
    over_window = False
    travel_total = distance_total = wait_total = slack_total = 0
    late_total = gap_total = 0

    for point in order:
        meta = items[point["id"]]
        leg = leg_table.get((prev_node, point["node"])) if prev_node is not None else None
        hop = (leg["minutes"] + transition) if leg else 0

        # 先問「這一站會不會讓我們錯過飯點」，再決定要不要在出發前吃。
        clock = _serve_meals(pending, clock, clock + hop + meta["dwell"],
                             window_end, meals_out)

        arrive = clock + hop

        hours = meta["hours"]
        wait = 0
        closes_before_done = False
        closed_but_locked = False
        if hours == []:
            if not meta["locked"]:
                overflow.append({"id": point["id"],
                                 "reason": "Google 的營業時間顯示當天公休"})
                continue
            closed_but_locked = True
        elif hours:
            opens = min(h[0] for h in hours)
            closes = max(h[1] for h in hours)
            if arrive < opens:
                wait = opens - arrive
                arrive = opens
            closes_before_done = arrive + meta["dwell"] > closes

            # 營業時間是硬限制，不是提醒文字。未釘選的點如果到現場已經逛不完，
            # 留在時間軸上會讓一份不可執行的行程看起來像已經確認過；移到 overflow
            # 才能讓使用者改天、縮短停留或明確釘選它。
            if closes_before_done and not meta["locked"]:
                overflow.append({
                    "id": point["id"],
                    "reason": (f"營業時間 {_to_hhmm(closes)} 結束，照目前順序會待到 "
                               f"{_to_hhmm(arrive + meta['dwell'])}"),
                })
                continue

        # 指定了餐期的餐廳，最早也只能在餐期開始的時候到 —— 10:40 到一家午餐店
        # 門口，跟到一家還沒開門的店門口是同一件事。
        meal_slot = meta.get("meal_slot")
        meal_window = meta.get("meal_window")
        meal_late = 0
        gap = 0
        if meal_window:
            if arrive < meal_window[0]:
                # **這段不算「等開門」。** 16:05 逛完、晚餐 17:30 才開始供餐，
                # 中間那一個半小時不是站在店門口，是還沒有安排的時間 ——
                # 算成等待會讓畫面警告「這天有 85 分鐘在等開門」，然後使用者去把
                # 開始時間往後挪，而那完全解決不了問題。
                gap = meal_window[0] - arrive
                arrive = meal_window[0]
            meal_late = max(0, arrive - meal_window[1])

        end = arrive + meta["dwell"]
        if end > window_end and not meta["locked"]:
            overflow.append({"id": point["id"], "reason": f"__over__{end}"})
            continue
        home_after_this = int(home.get(point["node"], 0))
        if end + home_after_this > window_end and not meta["locked"]:
            overflow.append({
                "id": point["id"],
                "reason": (f"逛完再回住宿會到 {_to_hhmm(end + home_after_this)}，"
                           f"超過每日結束時間 {_to_hhmm(window_end)}"),
            })
            continue
        if end > window_end or end + home_after_this > window_end:
            over_window = True

        if leg is not None:
            travel_total += leg["minutes"]
            distance_total += leg["distance_meters"]
            slack_total += transition
        wait_total += wait

        stops.append({
            "id": point["id"], "node": point["node"], "leg": leg,
            "arrive": arrive, "end": end, "wait": wait,
            "slack": transition if leg is not None else 0,
            "closes_before_done": closes_before_done,
            "closed_but_locked": closed_but_locked,
            "meal_slot": meal_slot, "meal_late": meal_late, "gap": gap,
        })
        late_total += meal_late
        gap_total += gap
        clock = end
        prev_node = point["node"]

        # 這一站本身就把某一餐解決了（在市場待了兩小時、吃了九十分鐘的懷石），
        # 就不要再留一段吃飯時間。判準是重疊夠久，不是「它是不是 food」。
        for meal in pending:
            if meal.get("done"):
                continue
            covered = min(end, meal["end_min"]) - max(arrive, meal["start_min"])
            if meta["kind"] == "food" and (meal_slot == meal["slot"]
                                           or covered >= MEAL_COVER_MIN):
                meal["done"] = True
                meal["covered_by"] = point["id"]

    end_visits = clock
    # 還沒吃到的那幾餐：行程走完了不代表那天不用吃晚餐。排序仍可以另外看
    # `end_visits`，但對使用者顯示的「結束」與「回到住宿」必須包含這段時間；
    # 否則時間軸明明有 17:30–18:45 的晚餐，摘要卻會說 14:00 結束。
    clock = _serve_meals(pending, clock, clock, window_end, meals_out, trailing=True)

    return_min = int(home.get(prev_node, 0)) if prev_node is not None else 0
    return {
        "stops": stops, "overflow": overflow,
        "end": end_visits, "end_wall": clock,
        "wait": wait_total, "travel": travel_total,
        "slack": slack_total, "distance": distance_total,
        "over_window": over_window,
        "meals": meals_out,
        "meal_min": sum(m["minutes"] for m in meals_out),
        # 指定了餐期的餐廳，晚了幾分鐘吃到。排序把這個當成第二順位的指標 ——
        # 一頓 16:00 才吃到的午餐，時間軸上排得很順，實際上那天沒有人這樣過。
        "meal_late_min": late_total,
        # 逛完了、還沒到餐期的那段空白。它是自由時間，不是等待 —— 分開算才問得出
        # 「這天還能再塞一個點嗎」。
        "gap_min": gap_total,
        "unserved": [m for m in pending if not m.get("done") or m.get("skipped")
                     or m.get("missed")],
        "return_min": return_min,
        # 排序用「逛完後直接回去」比較路線；顯示給使用者的 home_by 則必須把
        # 尾端餐期算進去。混用同一個數字會讓晚餐固定在 17:30 時，排序只剩下
        # 「最後一站離飯店最近」，反而不再從飯店附近開始走。
        "home_by_visits": end_visits + return_min,
        "home_by": clock + return_min,
    }


def _plan_score(order: list[dict], ctx: dict) -> tuple:
    """排序要最佳化的東西：先看有幾個塞不下，再看幾點回得到住宿。

    **不是移動時間總和。** 使用者在意的是「這天幾點才結束」和「有沒有東西被擠掉」，
    而等開門的時間跟坐在車上的時間對他來說一樣是時間。只算移動會排出一個移動最短
    但要在門口站 40 分鐘的行程。

    第二個鍵是「指定餐期的餐廳晚了幾分鐘吃到」。少了它，排序會很樂意把午餐店
    放在一天的最後 —— 實測排出過 15:59 的午餐，而它在時間軸上看起來完全正常。
    餐廳的餐期跟景點的營業時間是同一種硬條件，只是它不會被 Google 標成「已打烊」。

    第三個鍵是 `home_by` 而不是最後一站的結束時間 —— 兩個順序一樣 18:00 結束，
    一個收在住宿附近、一個收在山上，對使用者不是同一件事。這一項也讓出遠門的
    那一天自己會把回程算進去。
    """
    result = _simulate(order, ctx)
    return (len(result["overflow"]), result["meal_late_min"],
            result["home_by_visits"], result["wait"], result["travel"])
def _leg_table(nodes: list[tuple], trip_id: str | None) -> tuple[dict, list[str]]:
    """每一對節點之間的一段路。先查 Google，查不到的用估算補上。

    回傳 ({(i, j): leg}, notes)。**每一段都帶 basis**，畫面靠它決定要不要加 `~`。

    走得到的用 WALK 查、走不到的用 DRIVE 查，分成兩次矩陣：一次矩陣只能有一種
    交通方式，全部都算兩種就是付兩倍的錢。

    大眾運輸目前拿不到（見 maps/client.py 的實測紀錄），所以遠距離拿到的是**開車
    時間**。那是下限，不是搭車時間 —— 京都的公車常常比開車慢。這件事會寫進 note，
    不會靜靜地當成轉乘時間送出去。
    """
    notes: list[str] = []
    table: dict = {}
    n = len(nodes)
    pairs = [(i, j) for i in range(n) for j in range(n) if i != j]

    real: dict = {}
    if _maps_enabled() and 2 <= n <= _maps_routes().MAX_MATRIX_POINTS:
        routes = _maps_routes()
        walk_pairs = [(i, j) for i, j in pairs
                      if cities.distance_m(*nodes[i], *nodes[j]) <= routes.WALK_MAX_M]
        drive_pairs = [p for p in pairs if p not in set(walk_pairs)]
        for mode, subset in (("WALK", walk_pairs), ("DRIVE", drive_pairs)):
            if not subset:
                continue
            try:
                real.update(routes.matrix(nodes, mode, pairs=subset, trip_id=trip_id))
            except Exception as exc:  # 地圖壞掉不該讓整天排不出來
                notes.append(f"Google 路線查詢失敗，這一段用估算：{exc}")
                break
        if any(leg.get("travel_mode") == "DRIVE" for leg in real.values()):
            # 使用者看的是行程，不是我們的整合狀態。「需要 API_KEY 模式的 auth
            # config」是給維護的人看的，它屬於 /api/maps/status，不屬於這裡。
            # 也不用 markdown：這句話會經過 escapeHtml，星號會原樣印出來。
            notes.append("較遠的路段給的是開車時間，實際搭電車或巴士通常更久，"
                         "抓時間請多留一些。")

    for i, j in pairs:
        hit = real.get((i, j))
        if hit and hit.get("duration_seconds"):
            minutes = max(1, int(round(hit["duration_seconds"] / 60)))
            table[(i, j)] = {
                "travel_mode": hit.get("travel_mode") or "WALK",
                "duration_seconds": hit["duration_seconds"],
                "distance_meters": int(hit.get("distance_meters") or 0),
                "duration_text": _spoken_duration(minutes),
                "distance_text": _spoken_distance(hit.get("distance_meters")),
                "basis": hit.get("basis") or "google",
                "minutes": minutes,
            }
        else:
            table[(i, j)] = _estimate_leg(*nodes[i], *nodes[j])
    return table, notes


def _maps_enabled() -> bool:
    try:
        from . import settings as _settings
    except ImportError:
        import settings as _settings
    if not _settings.maps_enabled():
        return False
    return _maps_client().configured()


def _maps_client():
    try:
        from .maps import client
    except ImportError:
        from maps import client
    return client


def _maps_routes():
    try:
        from .maps import routes
    except ImportError:
        from maps import routes
    return routes


# ---------- 序列化 ----------

def _display(row: ItineraryItem) -> dict:
    """展示用的欄位：照片、評分、一句話介紹。

    從 `place_payload_json` 取，不另外開欄位 —— 它們只給畫面看，不參與排程，
    而排程用得到的東西（座標、營業時間）早就有自己的欄位了。多開四個欄位只是
    讓每一次 migration 都要多想四件事。

    沒有就是沒有。**不補預設圖、不編介紹文** —— 一張佔位圖跟一張真的照片在畫面上
    長得一樣重要，而使用者會以為那是那個地方。
    """
    if not row.place_payload_json:
        return {}
    try:
        payload = json.loads(row.place_payload_json)
    except (ValueError, TypeError):
        return {}
    photo = payload.get("photo") or {}
    raw_type = payload.get("primary_type")
    try:
        from .maps import osm as _osm
    except ImportError:
        from maps import osm as _osm
    clean_type = _osm.humanize_primary_type(raw_type) if raw_type else None
    return {
        "photo_name": photo.get("name"),
        "photo_attribution": photo.get("attribution"),
        "photo_count": photo.get("count"),
        "rating": payload.get("rating"),
        "review_count": payload.get("review_count"),
        "summary": payload.get("summary"),
        "primary_type": clean_type,
        "website": payload.get("website"),
        "phone": payload.get("phone"),
        "price_level": payload.get("price_level"),
    }


def _web_tips(row: ItineraryItem) -> dict:
    """在地資訊：從 web_tips_json / web_sources_json 讀，跟 _display 同一個
    理由 —— 只給畫面看，不參與排程，沒有就是沒有（不補預設文案）。"""
    tips = _json_field(row.web_tips_json, None)
    sources = _json_field(row.web_sources_json, None)
    if not tips and not sources:
        return {}
    return {"web_tips": tips, "web_sources": sources}


def _visit_tip(row: ItineraryItem) -> str:
    """每個點都有的實用逛法，不冒充景點史實。

    Google 的 editorialSummary 有就顯示，但覆蓋率不是百分之百；模型的 `why` 也只在
    自動生成的點上存在。這段只使用我們確定知道的行程資料（類型、停留時間、餐期）來
    補足「到了之後怎麼安排」，所以既有行程與手動新增的點不需要重查或重排也能受益。
    """
    dwell = row.dwell_min if row.dwell_min is not None else DEFAULT_DWELL.get(row.kind, 60)
    duration = _spoken_duration(dwell) or f"{dwell} 分"
    if row.kind == "food":
        meal = "午餐" if row.meal_slot == "lunch" else "晚餐" if row.meal_slot == "dinner" else "這餐"
        return (f"{meal}預留 {duration}。熱門時段可把候位與點餐時間一起算進這一站，"
                "用餐接近尾聲時再確認下一段交通，避免壓縮後面的行程。")
    if row.kind == "shop":
        return (f"這站預留 {duration}。先鎖定最想逛的店舖或品項，再用剩餘時間自由探索，"
                "會比逐間走完更不容易拖到下一站。")
    if row.kind == "activity":
        return (f"這項體驗預留 {duration}。若現場需要報到、寄物或換票，建議提早抵達，"
                "並把結束前幾分鐘留給整理與移動。")
    if row.kind == "rest":
        return (f"這段休息預留 {duration}。可以依當天體力彈性縮短或延長，"
                "但建議保留一部分作為延誤緩衝。")
    if row.kind == "transport":
        return (f"這個交通節點預留 {duration}。抵達後先確認月台、出口或接續路線，"
                "再使用剩餘時間處理購票與補給。")
    if row.kind == "stay":
        return (f"這站預留 {duration} 辦理住宿相關事項。證件、寄放行李與下一段出發方式"
                "可以在這裡一次確認。")
    return (f"這個景點預留 {duration}。建議先走主要參觀動線，再依現場人潮決定是否延伸"
            "到周邊；離開前保留幾分鐘回到下一段交通。")


def _serialize_item(row: ItineraryItem, extra: dict | None = None) -> dict:
    data = {
        "id": row.id,
        "trip_id": row.trip_id,
        "day_index": row.day_index,
        "sort_order": row.sort_order,
        "status": row.status,
        "kind": row.kind,
        "meal_slot": row.meal_slot,
        "place_id": row.place_id,
        "name": row.name,
        "address": row.address,
        "lat": row.lat,
        "lon": row.lon,
        "positioned": row.lat is not None and row.lon is not None,
        "planned_start": row.planned_start,
        "planned_end": row.planned_end,
        "dwell_min": row.dwell_min if row.dwell_min is not None else DEFAULT_DWELL.get(row.kind, 60),
        "dwell_is_default": row.dwell_min is None,
        "source": row.source,
        "locked": bool(row.locked),
        "note": row.note,
        "visit_tip": _visit_tip(row),
        "has_hours": bool(row.hours_json),
        # 排程寫下的理由。重新整理之後畫面還講得出同一句話，靠的是這三個欄位。
        "reason": row.overflow_reason,
        **_display(row),
        **_web_tips(row),
        "wait_min": row.wait_min or None,
        "closes_before_done": bool(row.closes_before_done),
        "hours_unknown": not row.hours_json,
    }
    if extra:
        data.update(extra)
    return data


def _serialize_leg(row: ItineraryLeg) -> dict:
    return {
        "id": row.id,
        "day_index": row.day_index,
        "seq": row.seq,
        "from_item_id": row.from_item_id,
        "to_item_id": row.to_item_id,
        "travel_mode": row.travel_mode,
        "duration_seconds": row.duration_seconds,
        "distance_meters": row.distance_meters,
        "duration_text": row.duration_text,
        "distance_text": row.distance_text,
        "basis": row.basis,
        "estimated": row.basis == "estimated",
    }


def _json_field(raw: str | None, fallback):
    try:
        value = json.loads(raw) if raw else None
    except (ValueError, TypeError):
        return fallback
    return value if value is not None else fallback


def _area_of(row: ItineraryDay) -> dict | None:
    area = _json_field(row.area_json, None)
    return area if isinstance(area, dict) else None


def _serialize_day(row: ItineraryDay) -> dict:
    weekday = None
    if row.date:
        try:
            weekday = date.fromisoformat(row.date).weekday()
        except ValueError:
            weekday = None
    warnings = _json_field(row.warnings_json, [])
    return {
        "day_index": row.day_index,
        "date": row.date,
        "weekday": weekday,
        "weekday_zh": WEEKDAY_ZH[weekday] if weekday is not None else None,
        "window_start": row.window_start,
        "window_end": row.window_end,
        "note": row.note,
        "warnings": warnings,
        "area": _area_of(row),
        "pace": row.pace or DEFAULT_PACE,
        # 吃飯留的時間塊與這天的時間帳。**從 DB 讀，不在前端重算** ——
        # 重算的那一份遲早會跟排程分歧，而分歧的那天沒有人看得出來。
        "meals": _json_field(row.holds_json, []),
        "budget": _json_field(row.budget_json, None),
        "anchor": {
            "kind": row.start_anchor_kind,
            "name": row.start_anchor_name,
            "lat": row.start_anchor_lat,
            "lon": row.start_anchor_lon,
        } if row.start_anchor_kind and row.start_anchor_kind != "none" else None,
        # 換飯店那天晚上回的地方。其他天是 None —— 晚上回起點。
        "end_anchor": {
            "name": row.end_anchor_name,
            "lat": row.end_anchor_lat,
            "lon": row.end_anchor_lon,
        } if row.end_anchor_lat is not None and row.end_anchor_lon is not None else None,
    }


# ---------- 天 ----------

def ensure_days(trip_id: str) -> list[dict]:
    """依 trip 的日期補齊天數。**只補，不刪。**

    刪掉一天等於刪掉使用者排在那天的所有東西。日期縮短時多出來的那幾天由
    `rebuild_days()` 處理，而它的做法也不是刪 —— 是把裡面的項目退回候選池。
    """
    with get_session() as session:
        trip = session.get(Trip, trip_id)
        if trip is None:
            return []
        span = _day_dates(trip)
        existing = {d.day_index: d for d in session.query(ItineraryDay)
                    .filter(ItineraryDay.trip_id == trip_id).all()}
        for index, day_date in enumerate(span, start=1):
            row = existing.get(index)
            if row is None:
                session.add(ItineraryDay(trip_id=trip_id, day_index=index, date=day_date))
            elif row.date != day_date:
                # 日期整段位移（改了出發日）：天數不變，只是每一天換了日期。
                # 項目留在原本那一天 —— 使用者排的是「第二天去嵐山」，不是「10/15 去嵐山」。
                row.date = day_date
        session.commit()
        return [_serialize_day(d) for d in session.query(ItineraryDay)
                .filter(ItineraryDay.trip_id == trip_id)
                .order_by(ItineraryDay.day_index).all()]


def _day_dates(trip: Trip) -> list[str]:
    try:
        start = date.fromisoformat(trip.depart_date)
    except (TypeError, ValueError):
        return []
    try:
        end = date.fromisoformat(trip.return_date) if trip.return_date else start
    except ValueError:
        end = start
    if end < start:
        end = start
    total = min((end - start).days + 1, MAX_DAYS)
    return [(start + timedelta(days=i)).isoformat() for i in range(total)]


def rebuild_days(trip_id: str) -> dict:
    """日期改了之後重建天數。超出範圍的那幾天，項目退回候選池而不是刪掉。"""
    ensure_days(trip_id)
    with get_session() as session:
        trip = session.get(Trip, trip_id)
        if trip is None:
            return {"days": 0, "released": 0}
        keep = len(_day_dates(trip))
        surplus = session.query(ItineraryDay).filter(
            ItineraryDay.trip_id == trip_id, ItineraryDay.day_index > keep).all()
        released = 0
        for day in surplus:
            for item in session.query(ItineraryItem).filter(
                    ItineraryItem.trip_id == trip_id,
                    ItineraryItem.day_index == day.day_index).all():
                item.day_index = None
                item.status = CANDIDATE
                item.planned_start = item.planned_end = None
                released += 1
            session.query(ItineraryLeg).filter(
                ItineraryLeg.trip_id == trip_id,
                ItineraryLeg.day_index == day.day_index).delete(
                synchronize_session=False)
            session.delete(day)
        session.commit()
        return {"days": keep, "released": released}


def update_day(trip_id: str, day_index: int, **fields) -> dict | None:
    allowed = {"window_start", "window_end", "note", "start_anchor_kind",
               "start_anchor_name", "start_anchor_lat", "start_anchor_lon", "pace"}
    with get_session() as session:
        row = session.query(ItineraryDay).filter(
            ItineraryDay.trip_id == trip_id,
            ItineraryDay.day_index == day_index).one_or_none()
        if row is None:
            return None
        for key, value in fields.items():
            if key in allowed and value is not None:
                setattr(row, key, value)
        session.commit()
        return _serialize_day(row)


# ---------- 點 ----------

def add_item(trip_id: str, name: str, *, day_index: int | None = None,
             kind: str = "sight", lat: float | None = None, lon: float | None = None,
             address: str | None = None, place_id: str | None = None,
             dwell_min: int | None = None, note: str | None = None,
             hours_json: str | None = None, source: str = "user",
             locked: bool = False, place_payload: dict | None = None,
             meal_slot: str | None = None) -> dict | None:
    name = (name or "").strip()
    if not name:
        return None
    if kind not in DEFAULT_DWELL:
        kind = "sight"
    if dwell_min is not None:
        dwell_min = max(DWELL_MIN, min(int(dwell_min), DWELL_MAX))
    with get_session() as session:
        if session.get(Trip, trip_id) is None:
            return None
        if day_index is not None:
            count = session.query(ItineraryItem).filter(
                ItineraryItem.trip_id == trip_id,
                ItineraryItem.day_index == day_index,
                ItineraryItem.status.in_((SCHEDULED, OVERFLOW, CANDIDATE))).count()
            if count >= MAX_ITEMS_PER_DAY:
                return {"error": f"一天最多 {MAX_ITEMS_PER_DAY} 個點"}
        tail = session.query(ItineraryItem).filter(
            ItineraryItem.trip_id == trip_id,
            ItineraryItem.day_index == day_index).count()
        row = ItineraryItem(
            trip_id=trip_id, day_index=day_index, sort_order=(tail + 1) * 10,
            status=CANDIDATE if day_index is None else SCHEDULED,
            kind=kind, name=name, address=address, place_id=place_id,
            meal_slot=(meal_slot if meal_slot in MEAL_SLOT_KEYS else None),
            lat=lat, lon=lon, dwell_min=dwell_min, note=note,
            hours_json=hours_json, source=source, locked=1 if locked else 0,
            place_payload_json=json.dumps(place_payload, ensure_ascii=False)
            if place_payload else None,
        )
        session.add(row)
        session.commit()
        return _serialize_item(row)


def update_item(item_id: int, **fields) -> dict | None:
    allowed = {"name", "kind", "lat", "lon", "address", "dwell_min", "note",
               "hours_json", "status", "locked", "place_id", "meal_slot"}
    with get_session() as session:
        row = session.get(ItineraryItem, item_id)
        if row is None:
            return None
        for key, value in fields.items():
            if key not in allowed or value is None:
                continue
            if key == "dwell_min":
                value = max(DWELL_MIN, min(int(value), DWELL_MAX))
            if key == "kind" and value not in DEFAULT_DWELL:
                continue
            if key == "meal_slot" and value not in MEAL_SLOT_KEYS:
                continue
            if key == "locked":
                value = 1 if value else 0
            setattr(row, key, value)
        session.commit()
        return _serialize_item(row)


def set_web_tips(item_id: int, tips: list, sources: list) -> dict | None:
    """寫入景點補強出來的在地資訊。獨立於 update_item 的通用白名單之外，跟
    add_item 對 place_payload 的專用處理是同一個理由 —— 這是補強流程自己寫的
    定格副本，不該被使用者編輯行程時的欄位白名單意外擋掉或清空。"""
    with get_session() as session:
        row = session.get(ItineraryItem, item_id)
        if row is None:
            return None
        row.web_tips_json = json.dumps(tips, ensure_ascii=False) if tips else None
        row.web_sources_json = json.dumps(sources, ensure_ascii=False) if sources else None
        session.commit()
        return _serialize_item(row)


def move_item(item_id: int, day_index: int | None, sort_order: int | None = None) -> dict | None:
    """拖拉排序。移到另一天就清掉排好的時間 —— 那些時間屬於舊的那一天。"""
    with get_session() as session:
        row = session.get(ItineraryItem, item_id)
        if row is None:
            return None
        if day_index != row.day_index:
            row.planned_start = row.planned_end = None
        row.day_index = day_index
        row.status = CANDIDATE if day_index is None else SCHEDULED
        if sort_order is not None:
            row.sort_order = int(sort_order)
        else:
            tail = session.query(ItineraryItem).filter(
                ItineraryItem.trip_id == row.trip_id,
                ItineraryItem.day_index == day_index).count()
            row.sort_order = (tail + 1) * 10
        session.commit()
        return _serialize_item(row)


def reorder_day(trip_id: str, day_index: int, item_ids: list[int]) -> bool:
    """使用者手動拖出來的順序。

    寫完之後要用 `schedule_day(..., optimise=False)` 重算時間 —— 用預設的
    `optimise=True` 會把他剛拖好的順序再最佳化一次，拖拉就變成假的。
    """
    with get_session() as session:
        rows = {r.id: r for r in session.query(ItineraryItem).filter(
            ItineraryItem.trip_id == trip_id,
            ItineraryItem.day_index == day_index).all()}
        for position, item_id in enumerate(item_ids, start=1):
            row = rows.get(int(item_id))
            if row is not None:
                row.sort_order = position * 10
        session.commit()
        return True


def purge(trip_id: str) -> dict:
    """把這趟旅程的當地行程整個清掉。旅程被刪的時候呼叫。

    這些表的外鍵都寫著 `ON DELETE CASCADE`，但 **SQLite 預設不執行外鍵** ——
    要 `PRAGMA foreign_keys=ON` 才算數，而這個專案沒有開。於是刪掉一趟旅程之後，
    它的天數、項目、路段全部留在資料庫裡，指著一個不存在的 trip_id：
    查不到、刪不掉、也不會有人發現。這個函式是那句 CASCADE 的實作。
    """
    counts = {}
    with get_session() as session:
        for label, model in (("legs", ItineraryLeg), ("items", ItineraryItem),
                             ("days", ItineraryDay), ("jobs", ItineraryJob),
                             ("versions", ItineraryVersion)):
            counts[label] = session.query(model).filter(
                model.trip_id == trip_id).delete(synchronize_session=False)
        session.commit()
    return counts


def delete_item(item_id: int) -> bool:
    with get_session() as session:
        row = session.get(ItineraryItem, item_id)
        if row is None:
            return False
        session.query(ItineraryLeg).filter(
            (ItineraryLeg.from_item_id == item_id) | (ItineraryLeg.to_item_id == item_id)
        ).delete(synchronize_session=False)
        session.delete(row)
        session.commit()
        return True


# ---------- 排程（B 段） ----------

def schedule_day(trip_id: str, day_index: int, optimise: bool = True) -> dict | None:
    """把一天排好：順序、到達時間、每段移動。純函式，同輸入同輸出。

    步驟：起點 →（排序）→ 裝箱（`_simulate`）→ 把結果寫回 DB。

    裝箱本身在 `_simulate` 裡，這裡不重算一遍 —— 兩份會慢慢分歧，而分歧的那天
    畫面上的時間跟排序時用的時間會不一樣，沒有人看得出來。

    `optimise=False` 時**跳過排序，照使用者目前的順序算時間**。這個參數存在的
    理由是一個很容易寫錯的迴圈：使用者拖了順序 → 存進 sort_order → 重算時間 →
    重算順手把順序又最佳化掉 → 他拖的東西彈回去。拖拉會變成一個假的功能。

    使用者說的是題目，不是可以被演算法推翻的假設。他拖過的那一天，只有他按下
    「照地理位置重排」才會被重新排序；改停留時間、加一個點、刪一個點，都只重算
    時間。
    """
    with get_session() as session:
        day = session.query(ItineraryDay).filter(
            ItineraryDay.trip_id == trip_id,
            ItineraryDay.day_index == day_index).one_or_none()
        if day is None:
            return None

        rows = session.query(ItineraryItem).filter(
            ItineraryItem.trip_id == trip_id,
            ItineraryItem.day_index == day_index,
            ItineraryItem.status != DROPPED,
        ).order_by(ItineraryItem.sort_order, ItineraryItem.id).all()

        weekday = None
        if day.date:
            try:
                weekday = date.fromisoformat(day.date).weekday()
            except ValueError:
                weekday = None

        warnings: list[str] = []
        positioned = [r for r in rows if r.lat is not None and r.lon is not None]
        unpositioned = [r for r in rows if r.lat is None or r.lon is None]
        if unpositioned:
            warnings.append(
                f"{len(unpositioned)} 個點沒有座標，排不進路線 —— 它們列在最後，"
                "沒有移動時間。補上地址或座標就會一起算。")

        # 節點表：起點錨（如果有）排在最前面，接著是這一天所有有座標的點。
        # 錨點進來是必要的 —— 「從飯店到第一站」是一段真的要走的路，不算它，
        # 一天的開頭就永遠是免費的瞬移。實測大阪→京都那天差了 54 分鐘。
        anchored = (day.start_anchor_lat is not None and day.start_anchor_lon is not None)
        nodes: list[tuple] = []
        if anchored:
            nodes.append((day.start_anchor_lat, day.start_anchor_lon))
        offset = 1 if anchored else 0
        nodes += [(r.lat, r.lon) for r in positioned]
        # 換飯店那天：晚上回的是另一間。終點接在矩陣最後一個，不進排序的點裡 ——
        # 它只用來算「最後一站回得去嗎」。多一個節點就多一行一列的查詢，所以
        # 只在真的不同的那天加。
        home_node = 0
        if (anchored and day.end_anchor_lat is not None and day.end_anchor_lon is not None
                and (day.end_anchor_lat, day.end_anchor_lon)
                != (day.start_anchor_lat, day.start_anchor_lon)):
            nodes.append((day.end_anchor_lat, day.end_anchor_lon))
            home_node = len(nodes) - 1
        home_name = (day.end_anchor_name if home_node else day.start_anchor_name) or "住宿"

        leg_table, leg_notes = _leg_table(nodes, trip_id) if len(nodes) >= 2 else ({}, [])
        warnings.extend(leg_notes)

        # 回住宿那一段。矩陣本來就把 (i, 0) 一起算了，所以這是免費的資訊 ——
        # 而它是「這天幾點結束」跟「這天幾點回得到床上」的差別，出遠門的那天
        # 就是一個多小時。以前這一段從來沒出現在畫面上。
        return_min = {}
        if anchored:
            for k in range(offset, offset + len(positioned)):
                entry = leg_table.get((k, home_node))
                if entry:
                    return_min[k] = entry["minutes"]

        claimed_slots = {r.meal_slot for r in positioned if r.meal_slot}
        pace = day.pace or DEFAULT_PACE
        conf = pace_conf(pace)
        window_start = _to_min(day.window_start, 9 * 60)
        window_end = _to_min(day.window_end, 21 * 60)

        by_id = {r.id: r for r in positioned}
        ctx = {
            "leg_table": leg_table,
            "start_node": 0 if anchored else None,
            "window_start": window_start,
            "window_end": window_end,
            "transition_min": conf["transition"],
            "return_min": return_min,
            # 已經有指定餐廳的那一餐**不再留時間塊**。
            # 這是實測抓到的：一天同時出現「12:43 午餐（保留）」與「14:22 午餐店」——
            # 保留的那一塊在裝箱到 11:30 的時候就插進去了，而餐廳排在後面，
            # 於是同一餐算了兩次，那天平白少掉一個小時。
            "meals": [m for m in meal_slots_in(window_start, window_end, pace)
                      if m["slot"] not in claimed_slots],
            "items": {r.id: {
                "dwell": _dwell(r),
                "kind": r.kind,
                "locked": bool(r.locked),
                "meal_slot": r.meal_slot,
                "meal_window": _meal_window_of(r.meal_slot),
                "hours": (_hours_for_weekday(r.hours_json, weekday)
                          if weekday is not None else None),
            } for r in positioned},
        }

        points = [{"id": r.id, "node": k + offset} for k, r in enumerate(positioned)]

        def cost(i: int, j: int) -> float:
            entry = leg_table.get((i, j))
            return float(entry["minutes"] * 60) if entry else 0.0

        # positioned 已經照 sort_order 排好了 —— optimise=False 就直接用它。
        ordered = (_order(points, ctx["start_node"], cost,
                          score=lambda seq: _plan_score(seq, ctx))
                   if optimise else points)

        result = _simulate(ordered, ctx)

        session.query(ItineraryLeg).filter(
            ItineraryLeg.trip_id == trip_id,
            ItineraryLeg.day_index == day_index).delete(synchronize_session=False)

        placed: list[dict] = []
        for seq, stop in enumerate(result["stops"]):
            row = by_id[stop["id"]]
            leg = stop["leg"]
            if leg is not None:
                session.add(ItineraryLeg(
                    trip_id=trip_id, day_index=day_index, seq=seq,
                    from_item_id=(result["stops"][seq - 1]["id"] if seq else None),
                    to_item_id=row.id,
                    travel_mode=leg["travel_mode"],
                    duration_seconds=leg["duration_seconds"],
                    distance_meters=leg["distance_meters"],
                    duration_text=leg["duration_text"],
                    distance_text=leg["distance_text"],
                    basis=leg["basis"], fetched_at=_utcnow(),
                ))
            row.status = SCHEDULED
            row.sort_order = (len(placed) + 1) * 10
            row.planned_start = _to_hhmm(stop["arrive"])
            row.planned_end = _to_hhmm(stop["end"])
            row.overflow_reason = None
            row.wait_min = stop["wait"] or None
            row.closes_before_done = 1 if stop["closes_before_done"] else 0
            placed.append(_serialize_item(row, {
                "leg_in": leg and {k: leg[k] for k in
                                   ("travel_mode", "duration_text", "distance_text", "basis")},
            }))
            if stop["closed_but_locked"]:
                warnings.append(f"「{row.name}」當天公休，但你釘住了它 —— 這天去不成。")
            if stop.get("meal_late"):
                # 排到時段外的一餐 **一定要講**。
                #
                # 排序已經把「幾點吃到飯」當成第二順位的鍵了（僅次於有幾個塞不下），
                # 所以走到這裡代表：要讓這一餐準時，就得擠掉一個使用者想去的地方。
                # 那個取捨是他的，不是演算法的 —— 但他要先知道有這回事。
                # 靜靜排一頓 16:33 的午餐，畫面上看起來跟排得很好完全一樣。
                slot_label = next((m["label"] for m in MEAL_SLOTS
                                   if m["slot"] == row.meal_slot), "這一餐")
                window = _meal_window_of(row.meal_slot)
                warnings.append(
                    f"「{row.name}」排到 {stop['arrive'] // 60:02d}:"
                    f"{stop['arrive'] % 60:02d}，已經超過{slot_label}時段"
                    f"（{_to_hhmm(window[1])} 之前）—— 這天排太滿了，"
                    f"砍掉一個點就能準時吃飯。")
            if stop["closes_before_done"]:
                hours = ctx["items"][row.id]["hours"] or []
                if hours:
                    warnings.append(
                        f"「{row.name}」的營業時間在 {_to_hhmm(max(h[1] for h in hours))} 結束，"
                        f"照這樣排會待到 {_to_hhmm(stop['end'])}。")

        overflowed: list[dict] = []
        for entry in result["overflow"]:
            row = by_id[entry["id"]]
            reason = entry["reason"]
            if reason.startswith("__over__"):
                reason = (f"排到 {_to_hhmm(int(reason.removeprefix('__over__')))}，"
                          f"超過你設的 {day.window_end}")
            row.status = OVERFLOW
            row.planned_start = row.planned_end = None
            row.overflow_reason = reason
            overflowed.append(_serialize_item(row))

        for row in unpositioned:
            row.status = SCHEDULED
            row.sort_order = (len(placed) + 1) * 10
            row.planned_start = row.planned_end = None
            row.overflow_reason = None
            placed.append(_serialize_item(row, {"unroutable": True}))

        if result["over_window"]:
            warnings.append(
                f"這天排到 {_to_hhmm(result['end'])}，超過你設的 {day.window_end} —— "
                "超出的是你釘住的項目，所以沒有被移走。")
        if result["wait"] >= 30:
            # 等待講出來。排序已經盡量避開了，剩下的通常是「這天開始得太早」，
            # 而那是使用者改時間窗就能解決的事 —— 前提是他知道有這回事。
            warnings.append(
                f"這天有 {result['wait']} 分鐘在等開門。把開始時間往後挪可以少等一些。")
        # 吃飯的事要講。留了時間的那幾餐畫面上看得到（時間軸上有一塊），
        # 但**沒留成**的那幾餐只會表現成「這天怎麼這麼滿」，所以要說出來。
        for meal in result["unserved"]:
            if meal.get("skipped"):
                warnings.append(
                    f"{meal['label']}沒有排進去 —— {meal['start']} 之後已經超過你設的"
                    f" {day.window_end}。把結束時間往後挪，或把它排成一個點。")
            elif meal.get("missed"):
                warnings.append(
                    f"{meal['label']}的時段（{meal['start']}–{meal['end']}）整段都在移動或"
                    "參觀，這天只能邊走邊吃。")
        # 回程只有「回不去」的時候要變成警告。回得去的那一天，時間寫在 totals
        # 的 home_by 上，畫面自己會顯示 —— 每天都掛一句「你會在 19:40 回到飯店」
        # 的話，警告區就變成沒有人在看的東西了。
        if placed and result["home_by"] > window_end:
            warnings.append(
                f"最後一站到 {_to_hhmm(result['end'])}，加上回"
                f"{home_name}的 {_spoken_duration(result['return_min'])}"
                f"，實際上要 {_to_hhmm(result['home_by'])} 才到得了 —— 超過你設的"
                f" {day.window_end}。")

        dwell_total = sum(p["dwell_min"] for p in placed if not p.get("unroutable"))
        budget = day_budget(day.window_start, day.window_end,
                            one_way_min=(_area_of(day) or {}).get("one_way_min") or 0,
                            pace=pace)
        actual = {
            "travel_min": result["travel"],
            "slack_min": result["slack"],
            "dwell_min": dwell_total,
            "meal_min": result["meal_min"],
            "wait_min": result["wait"],
            "gap_min": result["gap_min"],
            "return_min": result["return_min"],
            "end_time": _to_hhmm(result["end_wall"]) if placed else None,
            "home_by": _to_hhmm(result["home_by"]) if placed else None,
            "stops": len(placed),
        }
        # 沒排到的時間。這個數字是「還可以再塞一個點嗎」的答案，而它以前不存在 ——
        # 使用者只看得到「這天有兩個點」，看不到「這天還空著六個小時」。
        actual["free_min"] = max(0, budget["window_min"] - (
            result["travel"] + result["slack"] + dwell_total + result["meal_min"]
            + result["wait"] + result["return_min"]))
        day.warnings_json = json.dumps(warnings, ensure_ascii=False) if warnings else None
        day.holds_json = (json.dumps(result["meals"], ensure_ascii=False)
                          if result["meals"] else None)
        day.budget_json = json.dumps({"planned": budget, "actual": actual},
                                     ensure_ascii=False)
        day.pace = pace
        session.commit()

        return {
            "day": _serialize_day(day),
            "items": placed,
            "overflow": overflowed,
            "meals": result["meals"],
            "budget": {"planned": budget, "actual": actual},
            "totals": {
                "count": len(placed),
                "travel_min": result["travel"],
                "travel_text": _spoken_duration(result["travel"]) if result["travel"] else None,
                "wait_min": result["wait"],
                "gap_min": result["gap_min"],
                "slack_min": result["slack"],
                "dwell_min": dwell_total,
                "meal_min": result["meal_min"],
                "free_min": actual["free_min"],
                "return_min": result["return_min"],
                "return_text": (_spoken_duration(result["return_min"])
                                if result["return_min"] else None),
                "home_by": actual["home_by"],
                "distance_m": result["distance"],
                "distance_text": (_spoken_distance(result["distance"])
                                  if result["distance"] else None),
                "start_time": day.window_start,
                "end_time": _to_hhmm(result["end_wall"]) if placed else None,
                "over_window": result["over_window"],
                "basis": _basis_of(placed),
            },
            "warnings": warnings,
        }


def set_area(trip_id: str, day_index: int, area: dict | None,
             *, pace: str | None = None) -> dict | None:
    """記下「這天在哪一區」。

    分開成一個函式而不是塞進 `update_day`，是因為它跟時間窗不是同一種東西：
    時間窗是使用者的耐受度，區域是規劃的結論 —— 而結論要能被覆寫，也要能被
    看見自己是誰下的（`area["source"]`）。
    """
    with get_session() as session:
        row = session.query(ItineraryDay).filter(
            ItineraryDay.trip_id == trip_id,
            ItineraryDay.day_index == day_index).one_or_none()
        if row is None:
            return None
        row.area_json = json.dumps(area, ensure_ascii=False) if area else None
        if pace:
            row.pace = pace
        session.commit()
        return _serialize_day(row)


def set_anchor(trip_id: str, day_index: int, *, kind: str, name: str | None,
               lat: float | None, lon: float | None) -> None:
    with get_session() as session:
        row = session.query(ItineraryDay).filter(
            ItineraryDay.trip_id == trip_id,
            ItineraryDay.day_index == day_index).one_or_none()
        if row is None:
            return
        row.start_anchor_kind = kind
        row.start_anchor_name = name
        row.start_anchor_lat = lat
        row.start_anchor_lon = lon
        session.commit()


def _area_rollup(days: list[dict]) -> list[dict]:
    """整趟去了哪幾個地方，各幾天。

    使用者問的是「我這趟到底只在京都嗎」。以前這個問題要一天一天看完自己數，
    而十五天沒有人數得完 —— 於是「十五天都在同一個城市」這件事就一直沒有被
    任何一個畫面說出來。
    """
    out: dict[str, dict] = {}
    for day in days:
        area = day.get("area") or {}
        name = area.get("name") or "未指定"
        entry = out.setdefault(name, {
            "name": name, "kind": area.get("kind") or "unset",
            "one_way_min": area.get("one_way_min"), "days": [], "stops": 0,
        })
        entry["days"].append(day["day_index"])
        entry["stops"] += len(day.get("items") or [])
    return sorted(out.values(),
                  key=lambda e: (e["kind"] != "district", -len(e["days"]), e["name"]))


def _basis_note(days: list[dict]) -> str:
    """畫面上那句「這些數字哪來的」。照實際的 leg 來源算，不寫死。"""
    kinds = {d["totals"].get("basis") for d in days}
    kinds.discard(None)
    google = "google" in kinds or "mixed" in kinds
    osm_used = "osm" in kinds
    estimated = "estimated" in kinds or "mixed" in kinds
    if not kinds:
        return "還沒有算過移動時間。"
    parts = []
    if google:
        # 純文字，不用 markdown：展示模式走 escapeHtml，星號會原樣印在畫面上。
        parts.append("移動時間來自 Google 路線。這個連線拿不到大眾運輸，"
                     "走不到的距離給的是開車時間 —— 實際搭車通常更久。")
    if osm_used:
        parts.append("移動時間來自 OpenStreetMap (OSRM) 免費路線計算。"
                     "較遠的路段為開車時間 —— 實際搭車通常更久。")
    if estimated:
        parts.append("標了 ~ 的路段是直線距離換算的估算值，不是實際路線 —— "
                     "它分得出「走得到」和「要搭車」，但不知道中間有沒有隔一條河。")
    return " ".join(parts)


def _basis_of(placed: list[dict]) -> str | None:
    """整天的資料來源：google / osm / estimated / mixed。

    混用要講出來。一天裡三段是 Google 查的、一段是估的，說成「Google 算的」會讓
    使用者對那個估出來的數字產生它撐不起的信心。
    """
    kinds = {(p.get("leg_in") or {}).get("basis") for p in placed}
    kinds.discard(None)
    if not kinds:
        return None
    if kinds == {"google"}:
        return "google"
    if kinds == {"osm"}:
        return "osm"
    if kinds == {"estimated"}:
        return "estimated"
    return "mixed"


def _dwell(row: ItineraryItem) -> int:
    if row.dwell_min is not None:
        return max(DWELL_MIN, min(int(row.dwell_min), DWELL_MAX))
    return DEFAULT_DWELL.get(row.kind, 60)


def schedule_all(trip_id: str, optimise: bool = True, on_day=None) -> dict:
    """每一天都排一次。

    `on_day(index, position, total)` 是給進度用的 —— 這一段是整個流程裡最後、
    也最容易看起來像卡住的部分：十五天要打十幾次路線矩陣，而畫面上什麼都不會變。
    """
    ensure_days(trip_id)
    with get_session() as session:
        indexes = [d.day_index for d in session.query(ItineraryDay).filter(
            ItineraryDay.trip_id == trip_id).order_by(ItineraryDay.day_index).all()]
    days = []
    for position, index in enumerate(indexes, start=1):
        if on_day is not None:
            try:
                on_day(index, position, len(indexes))
            except Exception:
                pass
        days.append(schedule_day(trip_id, index, optimise=optimise))
    return {"days": [d for d in days if d]}


# ---------- 整份行程 ----------

def plan(trip_id: str) -> dict | None:
    """整份行程。頁面渲染就靠這一個請求，不做 N+1。"""
    ensure_days(trip_id)
    with get_session() as session:
        trip = session.get(Trip, trip_id)
        if trip is None:
            return None

        day_rows = session.query(ItineraryDay).filter(
            ItineraryDay.trip_id == trip_id).order_by(ItineraryDay.day_index).all()
        items = session.query(ItineraryItem).filter(
            ItineraryItem.trip_id == trip_id,
            ItineraryItem.status != DROPPED,
        ).order_by(ItineraryItem.day_index, ItineraryItem.sort_order, ItineraryItem.id).all()
        legs = session.query(ItineraryLeg).filter(
            ItineraryLeg.trip_id == trip_id).order_by(
            ItineraryLeg.day_index, ItineraryLeg.seq).all()

        legs_by_day: dict[int, list[dict]] = {}
        for leg in legs:
            legs_by_day.setdefault(leg.day_index, []).append(_serialize_leg(leg))
        leg_in = {leg.to_item_id: _serialize_leg(leg) for leg in legs}

        # 那天已經訂好、時間固定的事（航班、入住退房、訂位）。延後 import：
        # trip_bookings 會反過來呼叫 ensure_days。
        try:
            from . import trip_bookings
        except ImportError:
            import trip_bookings
        bookings = trip_bookings.day_bookings(trip_id)

        days = []
        for row in day_rows:
            mine = [i for i in items if i.day_index == row.day_index]
            scheduled = [_serialize_item(i, {
                "leg_in": leg_in.get(i.id),
                "unroutable": i.lat is None or i.lon is None,
            }) for i in mine if i.status == SCHEDULED]
            overflow = [_serialize_item(i) for i in mine if i.status == OVERFLOW]
            day_legs = legs_by_day.get(row.day_index, [])
            travel = sum(l["duration_seconds"] or 0 for l in day_legs) // 60
            serialized = _serialize_day(row)
            # 吃飯、緩衝、回住宿的時間是排程算的，這裡**讀回來，不重算** ——
            # 同一個概念算兩次，兩份遲早會分歧，而分歧的那天畫面看起來完全正常。
            actual = ((serialized.get("budget") or {}).get("actual") or {})
            days.append({
                **serialized,
                "items": scheduled,
                "overflow": overflow,
                "legs": day_legs,
                "bookings": bookings.get(row.date or "", []),
                "totals": {
                    "count": len(scheduled),
                    "travel_min": travel,
                    "travel_text": _spoken_duration(travel) if travel else None,
                    "dwell_min": sum(i["dwell_min"] for i in scheduled),
                    "distance_m": sum(l["distance_meters"] or 0 for l in day_legs),
                    "end_time": max((i["planned_end"] for i in scheduled
                                     if i["planned_end"]), default=None),
                    # 跟 schedule_day 走同一個判斷。這裡曾經只會回 estimated/None ——
                    # 於是接上 Google 之後整份行程的資料來源顯示成「還沒算過」，
                    # 而畫面上明明每一段都有時間。同一個概念算兩次就會這樣。
                    "basis": _basis_of(scheduled),
                    "wait_min": sum(i.get("wait_min") or 0 for i in scheduled),
                    "meal_min": actual.get("meal_min") or 0,
                    "slack_min": actual.get("slack_min") or 0,
                    "free_min": actual.get("free_min"),
                    "return_min": actual.get("return_min") or 0,
                    "return_text": (_spoken_duration(actual["return_min"])
                                    if actual.get("return_min") else None),
                    "home_by": actual.get("home_by"),
                },
            })

        candidates = [_serialize_item(i) for i in items if i.day_index is None]
        positioned = sum(1 for i in items if i.lat is not None and i.lon is not None)

        return {
            "trip": {
                "id": trip.id, "name": trip.name,
                "destination": trip.destination, "city_code": trip.city_code,
                "depart_date": trip.depart_date, "return_date": trip.return_date,
                "adults": trip.adults,
                "trip_type": getattr(trip, "trip_type", None) or "roundtrip",
                "open_jaw_return_origin": getattr(trip, "open_jaw_return_origin", None),
            },
            "days": days,
            "candidates": candidates,
            "stats": {
                "day_count": len(days),
                "item_count": sum(1 for i in items if i.day_index is not None),
                "positioned": positioned,
                "unpositioned": sum(1 for i in items if i.lat is None or i.lon is None),
            },
            # 一句話講清楚畫面上的數字是哪來的。**這句話必須跟資料一致** ——
            # 寫死成「估算值」的版本在接上 Google 之後還在說謊，而使用者沒有辦法
            # 分辨；一個對真實數字說「這是估算」的畫面，比沒有說明更糟，因為他會
            # 因此不信任正確的資料。
            "basis_note": _basis_note(days),
            "kinds": [{"key": k, "dwell": v} for k, v in DEFAULT_DWELL.items()],
            "paces": [{"key": k, "label": v["label"]} for k, v in PACE.items()],
            "meal_slots": [{"slot": m["slot"], "label": m["label"],
                            "start": m["start"], "end": m["end"]} for m in MEAL_SLOTS],
            # 整趟的區域分佈。**這是「我是不是十五天都在同一個城市」的答案**，
            # 而在有這個欄位之前，那個問題只能靠一天一天看完自己數。
            "areas": _area_rollup(days),
        }


# ---------- 「現在在做什麼」 ----------
#
# 那個 POST 要跑兩到三分鐘，而畫面上原本只有一句「這會花幾十秒」跟一個轉圈圈。
# 三個問題全部沒有答案：它在動嗎、還要多久、是不是掛了 ——
# **一個卡住的請求跟一個正在做事的請求，轉圈圈長得一模一樣。**
#
# 所以每一步都寫進 `itinerary_jobs`（一趟一列，覆寫），前端輪詢。
# 進度不是裝飾：它是「要不要再等」這個決定的唯一依據。

# 一列 running 超過這麼久沒更新，就當它死了（行程分頁重開、伺服器重啟、
# --reload 打斷）。跟 jobs.py 的 STALE_RUNNING_AFTER 同一個機制，只是短得多 ——
# 這裡的工作在請求裡跑，請求死了就沒有人會來更新它。
PROGRESS_STALE_SECONDS = 180


def progress_begin(trip_id: str, *, note: str | None = None,
                   current: str | None = None) -> None:
    """開一列新的。舊的直接覆寫 —— 這裡要回答的是「現在」，不是「上次」。"""
    with get_session() as session:
        row = session.get(ItineraryJob, trip_id)
        if row is None:
            row = ItineraryJob(trip_id=trip_id)
            session.add(row)
        row.status = "running"
        row.phase = "shape"
        row.current = current
        row.day_index = None
        row.done = 0
        row.total = 0        # 還不知道要排幾個點 —— 0 的意思是「先別畫百分比」
        row.note = note
        row.error = None
        row.started_at = _utcnow()
        row.finished_at = None
        session.commit()


def progress_set(trip_id: str, *, phase: str | None = None, current: str | None = None,
                 total: int | None = None, day_index: int | None = None,
                 bump: int = 0) -> None:
    """推進一步。**這個函式不准往外丟例外** —— 進度條壞掉不該讓排行程失敗。"""
    try:
        with get_session() as session:
            row = session.get(ItineraryJob, trip_id)
            if row is None:
                return
            if phase is not None:
                row.phase = phase
            if current is not None:
                row.current = current
            if total is not None:
                row.total = max(0, int(total))
            if day_index is not None:
                row.day_index = day_index
            if bump:
                row.done = row.done + bump
            row.updated_at = _utcnow()
            session.commit()
    except Exception:
        return


def progress_finish(trip_id: str, *, error: str | None = None,
                    note: str | None = None) -> None:
    try:
        with get_session() as session:
            row = session.get(ItineraryJob, trip_id)
            if row is None:
                return
            row.status = "failed" if error else "done"
            row.error = error
            if note:
                row.note = note
            row.current = None
            row.finished_at = _utcnow()
            row.updated_at = _utcnow()
            session.commit()
    except Exception:
        return


def _aware(value):
    """SQLite 回來的 datetime 沒有時區。跟 `jobs.py` 的 `_aware` 同一個理由：
    直接減會 TypeError，而那個 TypeError 只在「這一列放很久」的路徑上出現。"""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def progress(trip_id: str) -> dict | None:
    """給前端輪詢的那一份。

    `percent` 只有在 `total > 0` 的時候才有值。**沒有就是 None，不給 0** ——
    一條停在 0% 的進度條看起來像壞掉，而一條假的進度條比沒有進度條更糟：
    使用者會照著它決定要不要繼續等。

    已完成數超過估計值的時候（補漏那一輪會，見 itinerary_agent），
    百分比停在 99 而不是衝過 100 —— 但那一句「現在在做什麼」照樣會動，
    所以畫面仍然看得出來它在前進。
    """
    with get_session() as session:
        row = session.get(ItineraryJob, trip_id)
        if row is None:
            return None
        stale = False
        if row.status == "running":
            age = (_utcnow() - _aware(row.updated_at or row.started_at)).total_seconds()
            stale = age > PROGRESS_STALE_SECONDS
        percent = None
        if row.status == "done":
            # 做完了就是 100%，就算當初沒有算出總量 —— 一個標著 done 卻沒有
            # 百分比的進度條，看起來像沒跑完。
            percent = 100
        elif row.total > 0:
            percent = min(99, int(row.done * 100 / row.total))
        return {
            "trip_id": row.trip_id,
            "status": "stale" if stale else row.status,
            "active": row.status == "running" and not stale,
            "phase": row.phase,
            "current": row.current,
            "day_index": row.day_index,
            "done": row.done,
            "total": row.total,
            "percent": percent,
            "note": row.note,
            "error": row.error,
            "elapsed_seconds": int(
                ((_aware(row.finished_at) or _utcnow())
                 - _aware(row.started_at)).total_seconds()),
            "stale_after_seconds": PROGRESS_STALE_SECONDS,
        }


# ---------- 地圖：伺服器給資料，瀏覽器只畫 ----------
#
# 一份只有文字的行程，讀得懂「09:30 清水寺、10:56 龍安寺」，但讀不出「這兩個點
# 在城市的兩端」。而那正是使用者要在出發前發現的事 —— 到了現場才發現，代價是
# 一個下午。
#
# 圖不是裝飾，它回答的是文字回答不了的問題：這一天是在同一區繞，還是在城市裡
# 來回穿？出遠門的那天離基地多遠？十五天走過的範圍長什麼形狀？
#
# **座標與線都由伺服器給，瀏覽器只負責畫。** 前端一旦自己去查 Places/Directions，
# 快取、預算、MapsCallLog 三個東西同時失效，而且 key 的權限得放大到可以搜尋。
# 真實路線的 polyline 只在**快取裡已經有**的時候才附上（`cached_leg`）——
# 開一次分頁不該產生帳單。沒有的那幾段前端畫虛線，並且說那是直線示意。

DAY_COLORS = ("#e0533d", "#2f8f6b", "#3d6fe0", "#c9822b", "#8a4fd0",
              "#2f8f8f", "#c94f8a", "#6b8f2f", "#d05a2f", "#4f6bd0")


def map_data(trip_id: str) -> dict | None:
    """畫這趟行程要的全部資料，一個請求。"""
    plan_data = plan(trip_id)
    if plan_data is None:
        return None

    lats: list[float] = []
    lons: list[float] = []
    days_out = []
    for order, day in enumerate(plan_data["days"]):
        anchor = day.get("anchor") or None
        points = []
        if anchor and anchor.get("lat") is not None:
            points.append({"seq": 0, "kind": "anchor", "name": anchor.get("name") or "出發點",
                           "lat": anchor["lat"], "lon": anchor["lon"]})
        for seq, item in enumerate(day["items"], start=1):
            if item["lat"] is None or item["lon"] is None:
                continue
            points.append({
                "seq": seq, "kind": item["kind"], "name": item["name"],
                "lat": item["lat"], "lon": item["lon"],
                "planned_start": item["planned_start"],
                "planned_end": item["planned_end"],
                "meal_slot": item.get("meal_slot"),
            })
        legs = []
        for index in range(len(points) - 1):
            a, b = points[index], points[index + 1]
            cached = _cached_polyline(a, b)
            legs.append({
                "from_seq": a["seq"], "to_seq": b["seq"],
                "polyline": (cached or {}).get("polyline"),
                # 有 polyline 的那幾段畫的是真的路線；沒有的畫直線，而**畫面要說**
                # 那是直線 —— 一條直線看起來跟一條路一樣像一條路。
                "shape": "route" if (cached or {}).get("polyline") else "straight",
                "travel_mode": (cached or {}).get("travel_mode"),
            })
        lats += [p["lat"] for p in points]
        lons += [p["lon"] for p in points]
        # 這一天在 Google 地圖上長什麼樣。**只是網址，不是呼叫** —— 這裡不打任何
        # API，iframe 由瀏覽器自己去載（Embed API 不計費），深連結是使用者按了才走。
        urls = _embed_urls(points, anchor)
        days_out.append({
            "day_index": day["day_index"], "date": day["date"],
            "weekday_zh": day.get("weekday_zh"),
            "color": DAY_COLORS[order % len(DAY_COLORS)],
            "area": day.get("area"), "points": points, "legs": legs,
            "totals": day["totals"],
            "embed_url": urls.get("embed"),
            # 四種交通方式各一條網址。前端只換 src，不做字串手術 ——
            # keyless 那條路的參數叫 dirflg 而不是 mode，改字串的版本只在
            # 某一種設定下才會壞，而那是最難發現的那種錯。
            "embed_urls": urls.get("embeds") or {},
            "embed_source": urls.get("source"),
            "embed_single": bool(urls.get("single")),
            "embed_modes": urls.get("modes") or [],
            # 多站路線畫不出轉乘（Google 的限制），所以一段一段給連結。
            "transit_legs": urls.get("transit_legs") or [],
            "maps_link": urls.get("link"),
            "embed_mode": urls.get("mode"),
            "embed_trimmed": urls.get("trimmed") or 0,
        })

    bounds = None
    if lats and lons:
        bounds = {"min_lat": min(lats), "max_lat": max(lats),
                  "min_lon": min(lons), "max_lon": max(lons)}
    return {"trip": plan_data["trip"], "days": days_out, "bounds": bounds,
            "areas": plan_data["areas"], "traced": sum(
                1 for d in days_out for leg in d["legs"] if leg["polyline"]),
            # 沒有 key 的時候畫面要說得出為什麼沒有 Google 地圖，
            # 而不是靜靜少一塊東西。
            "embed": _maps_embed().status()}


def _maps_embed():
    try:
        from .maps import embed
    except ImportError:
        from maps import embed
    return embed


def _embed_urls(points: list[dict], anchor: dict | None) -> dict:
    """Google 地圖的網址。壞掉不該讓地圖資料整包失敗 —— 少一張圖比少一頁好。"""
    try:
        stops = [p for p in points if p.get("kind") != "anchor"]
        start = next((p for p in points if p.get("kind") == "anchor"), None)
        ordered = ([start] if start else []) + stops
        return _maps_embed().day_urls(ordered, anchor=start)
    except Exception:
        return {}


def _cached_polyline(a: dict, b: dict) -> dict | None:
    if not _maps_enabled():
        return None
    try:
        return _maps_routes().cached_leg((a["lat"], a["lon"]), (b["lat"], b["lon"]))
    except Exception:
        return None


def trace_day(trip_id: str, day_index: int) -> dict:
    """把這一天的每一段路真的查一次，拿 polyline 回來畫。

    **這是使用者按出來的，不是開分頁就跑的。** 一段路一次 computeRoutes 呼叫，
    一天五個點就是五次 —— 值不值得由他決定，所以回傳裡帶著花了幾次呼叫。
    矩陣拿不到 polyline（那是 Routes 那邊的分別，不是我們的選擇），所以這裡
    只能一段一段查；也因此它不會偷偷發生。
    """
    data = map_data(trip_id)
    if data is None:
        return {"traced": 0, "calls": 0, "error": "找不到這趟旅程"}
    day = next((d for d in data["days"] if d["day_index"] == day_index), None)
    if day is None:
        return {"traced": 0, "calls": 0, "error": "找不到這一天"}
    if not _maps_enabled():
        return {"traced": 0, "calls": 0, "error": "還沒設定地圖來源，畫不出實際路線"}

    routes = _maps_routes()
    calls = traced = 0
    failed = []
    points = day["points"]
    for index in range(len(points) - 1):
        a, b = points[index], points[index + 1]
        try:
            calls += 1
            hit = routes.leg((a["lat"], a["lon"]), (b["lat"], b["lon"]),
                             trip_id=trip_id, want_polyline=True)
        except Exception as exc:
            failed.append(f"{a['name']} → {b['name']}：{exc}")
            continue
        if hit and hit.get("polyline"):
            traced += 1
        else:
            failed.append(f"{a['name']} → {b['name']}：查不到路線")
    return {"traced": traced, "calls": calls, "failed": failed,
            "map": map_data(trip_id)}


def diff_preview(trip_id: str, target_seq: int | None = None, *,
                 day_index: int | None = None) -> dict:
    """Preview changes before reverting to a version or regenerating day(s) (P0-7)."""
    current = plan(trip_id)
    if current is None:
        return {"error": "找不到這趟旅程"}

    target_days = (
        [d for d in current["days"] if d["day_index"] == int(day_index)]
        if day_index is not None
        else list(current["days"])
    )
    if day_index is not None and not target_days:
        return {"error": f"沒有 Day {day_index}"}

    if target_seq is not None:
        try:
            from . import itinerary_versions
        except ImportError:
            import itinerary_versions
        version = itinerary_versions.get_version(trip_id, int(target_seq))
        if version is None:
            return {"error": f"找不到版本 #{target_seq}"}
        snap = version.get("snapshot") or {}
        snap_items = [
            i for i in (snap.get("items") or [])
            if i.get("status") != DROPPED and (day_index is None or i.get("day_index") == int(day_index))
        ]
        cur_items = []
        for d in target_days:
            cur_items.extend(d.get("items") or [])
            cur_items.extend(d.get("overflow") or [])
        if day_index is None:
            cur_items.extend(current.get("candidates") or [])

        cur_by_id = {i["id"]: i for i in cur_items}
        snap_by_id = {i["id"]: i for i in snap_items}

        will_remove = [
            {"id": i["id"], "name": i["name"], "day_index": i.get("day_index")}
            for iid, i in cur_by_id.items() if iid not in snap_by_id
        ]
        will_restore = [
            {"id": i["id"], "name": i["name"], "day_index": i.get("day_index")}
            for iid, i in snap_by_id.items() if iid not in cur_by_id
        ]
        will_keep = [
            {"id": i["id"], "name": i["name"], "day_index": i.get("day_index")}
            for iid, i in cur_by_id.items() if iid in snap_by_id
        ]
        return {
            "trip_id": trip_id,
            "mode": "revert",
            "target_seq": int(target_seq),
            "day_index": day_index,
            "version_message": version.get("message"),
            "will_remove": will_remove,
            "will_restore": will_restore,
            "will_keep": will_keep,
            "estimated_api_calls": {"llm": 0, "places": 0, "routes": 0, "total": 0},
            "estimated_cost_twd": 0.0,
            "summary": (
                f"還原至版本 #{target_seq}：將移除 {len(will_remove)} 項、恢復 {len(will_restore)} 項、"
                f"保留 {len(will_keep)} 項（0 次外部 API 呼叫）。"
            ),
        }

    # Regeneration preview (overwrite unlocked items on target_days)
    days_diff = []
    est_places = 0
    for d in target_days:
        all_stops = list(d.get("items") or []) + list(d.get("overflow") or [])
        keep = [{"id": i["id"], "name": i["name"]} for i in all_stops if i.get("locked")]
        replace = [{"id": i["id"], "name": i["name"]} for i in all_stops if not i.get("locked")]
        budget = day_budget(
            d.get("window_start"), d.get("window_end"),
            one_way_min=((d.get("area") or {}).get("one_way_min") or 0),
            pace=d.get("pace"),
        )
        want_stops = budget["suggested_stops"] + len(budget["meals"])
        est_places += max(1, want_stops)
        days_diff.append({
            "day_index": d["day_index"],
            "date": d.get("date"),
            "will_keep": keep,
            "will_replace": replace,
            "target_stops": budget["suggested_stops"],
            "target_meals": len(budget["meals"]),
        })
    est_llm = len(target_days) + (0 if day_index is not None else 1)
    est_routes = len(target_days)
    total_calls = est_llm + est_places + est_routes
    # Rough deterministic API cost estimate in TWD (~0.5 TWD per Google call, ~0.1 TWD per LLM call)
    est_cost_twd = round(est_places * 0.55 + est_routes * 0.35 + est_llm * 0.15, 1)
    total_replace = sum(len(d["will_replace"]) for d in days_diff)
    total_keep = sum(len(d["will_keep"]) for d in days_diff)
    return {
        "trip_id": trip_id,
        "mode": "regenerate",
        "day_index": day_index,
        "days": days_diff,
        "will_keep_count": total_keep,
        "will_replace_count": total_replace,
        "estimated_api_calls": {
            "llm": est_llm,
            "places": est_places,
            "routes": est_routes,
            "total": total_calls,
        },
        "estimated_cost_twd": est_cost_twd,
        "summary": (
            f"預覽重排 {len(target_days)} 天：保留 {total_keep} 個釘選項目、"
            f"替換 {total_replace} 個未釘選項目；預估 {est_places} 次地點搜尋 ＋ "
            f"{est_routes} 次路線矩陣（約 NT${est_cost_twd}）。"
        ),
    }
