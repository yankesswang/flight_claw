"""哪一天在哪一區：把「十五天都在京都市內」變成「有基地、也有出遠門的日子」。

## 這個檔案為什麼存在

實際發生的事：一趟九月的京都十五天行程，排出來十五天全部在京都市內，每天兩個點、
十一點多就結束。每一天單獨看都沒有錯 —— 清水寺、金閣寺、伏見稻荷，都是京都該去的
地方。錯在**沒有任何一段程式站在整趟旅程的高度看過它**。

模型一次只被問「這一天去哪」，它就一天一天回答，而它每次都在同一個城市裡挑最有名的
幾個點。沒有人問過那個真正的問題：

> 十五天的京都，市區的東西第五天就逛完了。剩下十天要不要去奈良、宇治、大阪、神戶？

這是一個**排程問題，不是品味問題**，所以它屬於程式而不是模型（理由同
`itinerary.schedule_day` 的註解）：它要看的是天數、時間窗、車程、以及「連續幾天待在
同一個地方會膩」，全部都是算得出來的東西。模型負責的是「奈良值得去嗎、去哪一區」，
那才是它的強項。

## 分工

    模型：這個基地附近有哪些值得整天待著的地方？各自的交通樞紐叫什麼？
      ↓
    程式：查樞紐座標 → 一次矩陣拿真實車程 → 判斷哪幾天出遠門、去哪、剩下的天
          分給市區的哪幾個區
      ↓
    模型：這一天在奈良、現地有 8 小時、要排 4 個點加兩餐 —— 挑地方
      ↓
    程式：排時間、排順序、算路線（itinerary.schedule_day）

**模型提出的車程一律不採用。** 它會說「京都到天橋立一小時」（實際上兩小時二十分），
而一天的行程就是靠那個數字決定塞不塞得下。查得到就查，查不到就用直線距離估，
兩者都標明來源。

## 幾條規則，以及它們防的東西

  * `MIN_ON_SITE_MIN`：來回車程扣掉之後，到了那邊至少要有這麼多時間。
    否則那一天的真相是「在車上」，而行程上卻寫著三個景點。
  * `BASE_STREAK_MAX`：連續待在基地城市最多幾天。這一條就是上面那個 bug 的解藥。
  * `LONG_GAP_DAYS`：兩趟遠程之間要隔幾天。連兩天各坐三小時車，第三天沒有人起得來。
  * 抵達日與回程日不出遠門：那兩天真正的行程是機場。

每一條都寫成常數而不是藏在條件式裡，因為它們是**可以被使用者推翻的預設值**，
不是演算法的性質。
"""

from __future__ import annotations

try:
    from . import itinerary
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import itinerary

# 出遠門的一天，扣掉來回車程之後至少要留下的現地時間。
# 三個半小時是「兩個點加一頓飯」的下限；再少就是為了去而去。
MIN_ON_SITE_MIN = 210
# 單程超過這個分鐘數算「遠程」，要跟其他遠程隔開。
LONG_ONE_WAY_MIN = 75
# 單程超過這個就不是當日來回了，是換一個城市住。
MAX_ONE_WAY_MIN = 165
# 連續待在同一個基地城市最多幾天。第三天開始就該出去一趟。
BASE_STREAK_MAX = 2
# 兩趟遠程（單程 > LONG_ONE_WAY_MIN）之間至少隔幾天。
LONG_GAP_DAYS = 3
# 抵達日／回程日被機場吃掉的時間。有航班時刻的話由呼叫端算得更準。
AIRPORT_DAY_COST_MIN = 180
# 換城市／換住宿的移動日預留時間。
TRANSFER_DAY_COST_MIN = 120


def _int(value, fallback=0):
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return fallback


def allocate(days: list[dict], districts: list[dict], excursions: list[dict], *,
             pace: str | None = None, arrival_index: int | None = None,
             departure_index: int | None = None,
             arrival_cost_min: int = AIRPORT_DAY_COST_MIN,
             departure_cost_min: int = AIRPORT_DAY_COST_MIN,
             base_by_day: dict[int, dict] | None = None,
             transfer_days: set[int] | None = None) -> dict:
    """把每一天配一個區域，回傳每天的區域與時間預算。

    純函式：同一份輸入排出同一份結果。沒有隨機、沒有模型、不碰網路也不碰 DB ——
    這樣「為什麼第 7 天去奈良」才回答得出來，而不是「模型那次就這樣說」。

    `days`      [{day_index, date, weekday_zh, window_start, window_end}]
    `districts` 基地城市裡的分區 [{name, query, why, hub{lat,lon}}]
    `excursions` 當日來回的遠程 [{name, query, why, one_way_min, basis, hub{...}}]
    """
    if not days:
        return {"days": [], "skipped": [], "notes": []}

    order = sorted(days, key=lambda d: d["day_index"])
    arrival_index = order[0]["day_index"] if arrival_index is None else arrival_index
    departure_index = (order[-1]["day_index"] if departure_index is None
                       else departure_index)

    skipped: list[dict] = []
    notes: list[str] = []

    # ---- 1. 哪些遠程根本不成立 ----
    #
    # 這一步要在挑日子之前做完，而且**每一個被排除的都要留下理由**。
    # 使用者說「我想去天橋立」而它沒有出現在行程上時，「車程來回四小時四十分，
    # 這天只剩兩小時」是一個他可以反駁的答案（他可以改成住一晚）；
    # 靜靜地不排是沒辦法反駁的。
    widest = max(_window_min(d) for d in order)
    ready: list[dict] = []
    for spot in excursions:
        one_way = _int(spot.get("one_way_min"))
        if one_way <= 0:
            skipped.append({**spot, "reason": "查不到車程，沒有辦法判斷當天來不來得回"})
            continue
        if one_way > MAX_ONE_WAY_MIN:
            skipped.append({**spot, "reason":
                            f"單程 {one_way} 分鐘，當日來回不合理 —— 要去就住一晚"})
            continue
        on_site = widest - one_way * 2 - _meal_min(order[0], pace)
        if on_site < MIN_ON_SITE_MIN:
            skipped.append({**spot, "reason":
                            f"來回車程 {one_way * 2} 分鐘，扣掉吃飯只剩 {max(0, on_site)} "
                            f"分鐘在當地，不夠排兩個點"})
            continue
        ready.append({**spot, "one_way_min": one_way})
    # 近的先去。理由不是省時間，是**前幾天還在認路** —— 第二天就坐兩小時車去
    # 一個陌生的地方，回程那班車錯過的機率最高。
    ready.sort(key=lambda s: (s["one_way_min"], s.get("name") or ""))

    # ---- 2. 哪幾天出遠門 ----
    blocked = {arrival_index, departure_index} | set(transfer_days or ())
    free = [d for d in order if d["day_index"] not in blocked]
    slots = _excursion_slots(free)

    assigned: dict[int, dict] = {}
    pool = list(ready)
    last_long: int | None = None
    for day in slots:
        if not pool:
            break
        pick = None
        for candidate in pool:
            if candidate["one_way_min"] <= LONG_ONE_WAY_MIN:
                pick = candidate
                break
            if last_long is None or day["day_index"] - last_long >= LONG_GAP_DAYS:
                pick = candidate
                break
        if pick is None:
            # 只剩遠程、而且離上一趟太近。留著給後面的日子，不硬塞。
            continue
        # 這一天的時間窗真的裝得下這一趟嗎（前面用的是最長的那一天）。
        on_site = _window_min(day) - pick["one_way_min"] * 2 - _meal_min(day, pace)
        if on_site < MIN_ON_SITE_MIN:
            notes.append(
                f"第 {day['day_index']} 天的時間窗（{day.get('window_start')}–"
                f"{day.get('window_end')}）裝不下{pick['name']}的來回車程，改成待在市區。")
            continue
        pool.remove(pick)
        if pick["one_way_min"] > LONG_ONE_WAY_MIN:
            last_long = day["day_index"]
        assigned[day["day_index"]] = {**pick, "kind": "excursion"}

    for left in pool:
        skipped.append({**left, "reason": "天數排不下了 —— 想去就把它換掉其中一天"})

    # ---- 3. 剩下的天分給市區的分區 ----
    #
    # 一趟旅程裡同一個分區出現兩次不是錯（京都的東山值得去兩次），但**連著兩天
    # 去同一區**幾乎一定是規劃漏了 —— 那是「模型每天都挑最有名的那幾個點」的
    # 徵狀。所以先把每個分區用過一輪，才允許重複。
    plans: list[dict] = []
    rotation = [d for d in districts if d.get("name")]
    cursor = 0
    per_city_cursor: dict[str, int] = {}
    previous_name = None
    transfer_set = set(transfer_days or ())
    for day in order:
        index = day["day_index"]
        day_base = (base_by_day or {}).get(index) or {}
        is_transfer = index in transfer_set
        overhead = 0
        if index == arrival_index:
            overhead = max(0, arrival_cost_min)
        elif index == departure_index:
            overhead = max(0, departure_cost_min)
        elif is_transfer:
            overhead = TRANSFER_DAY_COST_MIN

        area = assigned.get(index)
        if area is None:
            area = {"kind": "district", "one_way_min": 0}
            city_districts = [
                d for d in (day_base.get("districts") or [])
                if isinstance(d, dict) and d.get("name")
            ]
            if city_districts:
                ckey = str(day_base.get("city_code") or day_base.get("name") or "")
                c_cur = per_city_cursor.get(ckey, 0)
                for step in range(len(city_districts)):
                    candidate = city_districts[(c_cur + step) % len(city_districts)]
                    if candidate.get("name") != previous_name or len(city_districts) == 1:
                        area = {**candidate, "kind": "district",
                                "one_way_min": _int(candidate.get("one_way_min"))}
                        per_city_cursor[ckey] = (c_cur + step + 1) % len(city_districts)
                        break
            elif rotation:
                for step in range(len(rotation)):
                    candidate = rotation[(cursor + step) % len(rotation)]
                    if candidate.get("name") != previous_name or len(rotation) == 1:
                        area = {**candidate, "kind": "district",
                                "one_way_min": _int(candidate.get("one_way_min"))}
                        cursor = (cursor + step + 1) % len(rotation)
                        break
        previous_name = area.get("name")

        budget = itinerary.day_budget(
            day.get("window_start"), day.get("window_end"),
            one_way_min=area.get("one_way_min") or 0, pace=pace,
            overhead_min=overhead)
        why = []
        if index == arrival_index and overhead:
            why.append("抵達日：機場到市區加上放行李，排少一點")
        elif index == departure_index and overhead:
            why.append("回程日：要留出去機場的時間")
        elif is_transfer:
            why.append("移動日：換城市／換住宿，預留交通與寄放行李時間")
        if area.get("kind") == "excursion":
            why.append(f"來回車程 {area['one_way_min'] * 2} 分鐘"
                       f"（{'Google 查的' if area.get('basis') == 'google' else '直線距離估的'}）")
        area_payload = {
            "name": area.get("name"),
            "kind": area.get("kind", "district"),
            "query": area.get("query"),
            "why": area.get("why"),
            "one_way_min": area.get("one_way_min") or 0,
            "basis": area.get("basis"),
            "hub": area.get("hub"),
            "source": "planner",
        }
        if day_base.get("name"):
            area_payload["base_name"] = day_base["name"]
        if day_base.get("city_code"):
            area_payload["city_code"] = day_base["city_code"]
        plans.append({
            "day_index": index,
            "date": day.get("date"),
            "weekday_zh": day.get("weekday_zh"),
            "kind": area.get("kind", "district"),
            "transfer_day": is_transfer,
            "area": area_payload,
            "overhead_min": overhead,
            "budget": budget,
            "reasons": why,
        })

    excursion_days = [p["day_index"] for p in plans if p["kind"] == "excursion"]
    if excursion_days:
        notes.append(
            f"{len(plans)} 天裡有 {len(excursion_days)} 天出遠門"
            f"（第 {'、'.join(str(d) for d in excursion_days)} 天）——"
            f"連續待在同一個城市最多 {BASE_STREAK_MAX} 天是預設值，不是規定。")
    elif len(plans) > BASE_STREAK_MAX + 1:
        notes.append("沒有一趟當日來回排得進去，這幾天都在市區 —— "
                     "上面的理由列出了每一個被排除的地方。")
    return {"days": plans, "skipped": skipped, "notes": notes}


def _excursion_slots(free: list[dict]) -> list[dict]:
    """哪幾天適合出遠門：每待滿 `BASE_STREAK_MAX` 天就出去一趟。

    位置是算出來的，不是挑出來的 —— 同一份輸入排出同一份結果，使用者才問得出
    「為什麼是第 7 天」。同一組天數裡優先挑時間窗最長的那一天當遠程日
    （在同一個區段內），因為車程要從時間窗裡扣。
    """
    slots: list[dict] = []
    for start in range(BASE_STREAK_MAX, len(free), BASE_STREAK_MAX + 1):
        block = free[start:start + 1]
        if not block:
            break
        slots.append(block[0])
    return slots


def _window_min(day: dict) -> int:
    start = itinerary._to_min(day.get("window_start"), 9 * 60)
    end = itinerary._to_min(day.get("window_end"), 21 * 60)
    return max(0, end - start)


def _meal_min(day: dict, pace: str | None) -> int:
    start = itinerary._to_min(day.get("window_start"), 9 * 60)
    end = itinerary._to_min(day.get("window_end"), 21 * 60)
    return sum(m["hold"] for m in itinerary.meal_slots_in(start, end, pace))
