"""吃飯的候選：附近評價高的幾家，讓使用者自己選。

## 為什麼這一段沒有模型

上一版是「模型講一家店名 → 我們去 Google 查」。它有一個結構性的問題：
**模型會講出不存在的店**，而那件事在這個功能上特別貴 ——

  * 查無 → 那一餐補不上，使用者只看到「怎麼還是沒有」
  * 查到「像那家」的另一家 → 更糟，那是 google-maps skill 第 6 條在防的事
  * 而且它一次只能給一家：使用者沒有得選

這一版反過來：**問題交給 Google 的排名，選擇交給使用者。**
查詢字串是算出來的（那一餐前一站的名字 ＋ 餐期 ＋ 使用者的偏好），
一次搜尋拿回四五家真的存在、真的有評分的店，把 Google 的欄位原樣攤在畫面上：

    評分 4.5（2,317 則） ｜ ¥¥ ｜ 拉麵店 ｜ 從八坂神社走 6 分
    「這家 1950 年開業的店以濃厚豚骨湯頭聞名。」← Google 自己寫的一句話

**沒有一個字是我們生成的。** 特色那一句是 `editorialSummary`（Google 的），
評分與價位是它的欄位，走路時間是我們用直線距離估的、而且標成估算。
這條路上不存在「編一家店」這種失敗模式，因為候選是搜尋結果本身。

## 排序：4.9（12 則）不會排在 4.3（3000 則）前面

原始評分排序會把一家只有十幾則評論的店排到第一。用貝氏修正往先驗拉：

    修正後 = (評分 × 則數 + 4.0 × 50) / (則數 + 50)

50 則以下的店會被明顯往下拉，而**畫面上仍然顯示原始的評分與則數** ——
排序是我們的判斷，數字是 Google 的事實，兩者不可以混在一起講。

再扣一個距離懲罰：為了吃飯多走二十分鐘，那一餐就把那天的行程拆掉了。
"""

from __future__ import annotations

import json
import re

try:
    from . import cities, itinerary, restaurant_guides, tabelog, travel_research
    from .maps import client as maps_client
    from .maps import osm as maps_osm
    from .maps import places as maps_places
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import cities
    import itinerary
    import restaurant_guides
    import tabelog
    import travel_research
    from maps import client as maps_client
    from maps import osm as maps_osm
    from maps import places as maps_places

# 一個「可以吃飯的地方」。Google 的 types 很細，這裡只要分得出「這是店還是景點」。
FOOD_TYPES = {
    "restaurant", "cafe", "bakery", "bar", "food", "meal_takeaway",
    "meal_delivery", "coffee_shop", "japanese_restaurant", "ramen_restaurant",
    "sushi_restaurant", "fast_food_restaurant", "ice_cream_shop", "dessert_shop",
    "breakfast_restaurant", "brunch_restaurant", "diner", "pub", "wine_bar",
}

# Google 的 priceLevel 是 enum，畫面上要的是符號加一句人話。
PRICE_LABEL = {
    "PRICE_LEVEL_FREE": ("免費", ""),
    "PRICE_LEVEL_INEXPENSIVE": ("¥", "便宜"),
    "PRICE_LEVEL_MODERATE": ("¥¥", "中價"),
    "PRICE_LEVEL_EXPENSIVE": ("¥¥¥", "偏貴"),
    "PRICE_LEVEL_VERY_EXPENSIVE": ("¥¥¥¥", "高價"),
}

# 貝氏先驗：一家沒什麼評論的店，先當它是 4.0 分、已經有 50 則。
PRIOR_RATING = 4.0
PRIOR_COUNT = 50
# 走路每分鐘扣多少分。10 分鐘 ≈ 0.33 分，剛好夠讓「差不多好但近很多」贏。
WALK_PENALTY_PER_MIN = 1 / 30
# 超過這個距離就不算「附近」了 —— 為了一餐跨半個城市，那一餐會拆掉那一天。
MAX_WALK_M = 1600.0
# 湊不滿選項的時候可以放寬到這裡。**先放寬距離，再花錢搜第二次** ——
# 一家走 22 分鐘的店仍然是一個選項（使用者自己會判斷），而一次額外的搜尋是錢。
WIDE_WALK_M = 2600.0
# 一餐至少要給幾個選項。使用者的原話：「我要至少四個選項」。
# 這是**下限不是上限**：湊得出更多就給更多。
MIN_OPTIONS = 4
# 一次搜尋要幾筆。多拿一些好過濾（景點、非餐飲、沒評分的會被丟掉）。
SEARCH_LIMIT = 10
DEFAULT_OPTIONS = 4
# 食べログ 的分數怎麼換算成加分。3.3 是「還可以」的水線，3.5 前 5%、3.7 會排隊。
TABELOG_BASELINE = 3.3
TABELOG_WEIGHT = 3.0
# 這一區食べログ 高分榜要列幾家（那是另一種答案：不在 Google 名單裡的好店）。
TABELOG_TOP = 5
# 榜單的預算上限（日圓，每人）。**這一條是實測逼出來的**：嵐山依評分排出來的前四家
# 是 ￥60,000 的懷石料亭 —— 那是很好的店，但它不是「今天中午吃什麼」的答案。
# 午餐與晚餐分開，因為同一家店的午間套餐常常是晚餐的三分之一。
# 沒標預算的**不擋**（缺欄位不是拒絕的理由），只是排在有標的後面。
TABELOG_BUDGET_CAP = {"lunch": 6000, "dinner": 15000}

# 最後點餐緩衝（分鐘）：餐廳打烊前 30 分鐘內通常已停止點餐（Last Order）。
LAST_ORDER_BUFFER_MIN = 30
# 菜系多樣性懲罰與城市必吃加權
DIVERSITY_SAME_DAY_PENALTY = 0.8
DIVERSITY_ADJACENT_DAY_PENALTY = 0.5
DIVERSITY_REPEAT_TRIP_PENALTY = 0.3
SIGNATURE_DISH_BOOST = 0.35
MICHELIN_GUIDE_BOOST = 0.45
CATCHTABLE_GUIDE_BOOST = 0.25
TOURIST_TRAP_PENALTY = 0.4
LOCAL_GEM_BOOST = 0.25

_CUISINE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("udon_soba", ("うどん", "そば", "烏龍麵", "烏龍", "蕎麥麵", "蕎麥", "udon", "soba")),
    ("ramen", ("ラーメン", "らーめん", "つけ麺", "中華そば", "拉麵", "沾麵", "ramen")),
    ("sushi", ("寿司", "鮨", "壽司", "sushi")),
    ("tempura_tonkatsu", ("天ぷら", "とんかつ", "串かつ", "串揚げ", "天婦羅", "炸豬排", "串炸", "tempura", "tonkatsu")),
    ("yakiniku_bbq", ("焼肉", "ステーキ", "すき焼き", "しゃぶしゃぶ", "燒肉", "牛排", "壽喜燒", "갈비", "삼겹살", "yakiniku", "bbq", "steak")),
    ("izakaya", ("居酒屋", "焼き鳥", "焼鳥", "おでん", "串燒", "izakaya", "yakitori")),
    ("unagi", ("うなぎ", "鰻", "unagi")),
    ("okonomiyaki_takoyaki", ("お好み焼き", "お好み焼", "たこ焼き", "たこ焼", "大阪燒", "章魚燒", "okonomiyaki", "takoyaki")),
    ("curry", ("カレー", "スープカレー", "咖哩", "湯咖哩", "curry")),
    ("kaiseki_japanese", ("懐石", "会席", "京料理", "日本料理", "湯豆腐", "懷石", "定食", "kaiseki", "washoku")),
    ("seafood", ("海鮮", "魚介", "蟹", "醬蟹", "간장게장", "seafood")),
    ("korean", ("삼계탕", "닭한마리", "육회", "비빔밥", "칼국수", "냉면", "韓式", "參雞湯", "korean")),
    ("thai", ("泰式", "冬蔭功", "河粉", "thai", "pad thai", "tom yum")),
    ("chinese_dimsum", ("中華", "餃子", "小籠包", "雲吞", "燒鵝", "點心", "牛肉麵", "dim sum", "chinese")),
    ("cafe_bakery", ("カフェ", "喫茶", "パン", "ケーキ", "和菓子", "甘味", "抹茶", "咖啡", "甜點", "豆漿", "cafe", "bakery", "coffee", "dessert")),
    ("western", ("フレンチ", "イタリアン", "ビストロ", "義式", "法式", "italian", "french", "pizza", "pasta", "burger")),
)


def _all_meals(plan: dict, gaps: list[dict]) -> list[dict]:
    """每一天的每一餐，不管有沒有著落。

    缺的那幾餐照舊（`meal_gaps` 已經算好），已經排好的那幾餐也補進來 ——
    差別只在畫面上會標「目前排的是這家」。
    """
    by_day = {g["day_index"]: g for g in gaps}
    out = []
    for day in plan["days"]:
        if not day["items"]:
            continue
        start = itinerary._to_min(day["window_start"], 9 * 60)
        end = itinerary._to_min(day["window_end"], 21 * 60)
        wanted = itinerary.meal_slots_in(start, end, day.get("pace"))
        missing = list((by_day.get(day["day_index"]) or {}).get("missing") or [])
        have = {m["slot"] for m in missing}
        for meal in wanted:
            if meal["slot"] not in have:
                missing.append({"slot": meal["slot"], "label": meal["label"]})
        if not missing:
            continue
        missing.sort(key=lambda m: [x["slot"] for x in itinerary.MEAL_SLOTS].index(m["slot"]))
        out.append({
            "day_index": day["day_index"], "date": day["date"],
            "area": (day.get("area") or {}).get("name"),
            "stops": [i["name"] for i in day["items"] if i["kind"] != "food"],
            "missing": missing,
        })
    return out


def _budget_of(row: dict, slot: str) -> int | None:
    """這一餐大概多少錢。午餐看午間預算，沒有就退回晚間的。"""
    try:
        from . import tabelog as _tabelog
    except ImportError:
        import tabelog as _tabelog
    first = row.get("budget_lunch") if slot == "lunch" else row.get("budget_dinner")
    second = row.get("budget_dinner") if slot == "lunch" else row.get("budget_lunch")
    return _tabelog._budget_min(first) or _tabelog._budget_min(second)


def _affordable(rows: list[dict], slot: str) -> list[dict]:
    """榜單照預算篩過再列。

    嵐山依評分排出來的前四家是 ￥60,000 的懷石料亭 —— 很好的店，但那不是
    「今天中午吃什麼」的答案。沒標預算的不擋（缺欄位不是拒絕的理由），
    只是排在有標的後面；篩完不夠 3 家就補回來，**寧可列貴的，也不要列空的**。
    """
    cap = TABELOG_BUDGET_CAP.get(slot, 15000)
    scored = [r for r in rows if r.get("score")]
    within, over = [], []
    for row in scored:
        budget = _budget_of(row, slot)
        (within if budget is None or budget <= cap else over).append(row)
    within.sort(key=lambda r: (_budget_of(r, slot) is None, -(r.get("score") or 0)))
    out = within[:TABELOG_TOP]
    if len(out) < 3:
        out += over[:3 - len(out)]
    return out


def _priced_out(rows: list[dict], slot: str) -> int:
    cap = TABELOG_BUDGET_CAP.get(slot, 15000)
    return sum(1 for r in rows if r.get("score")
               and (_budget_of(r, slot) or 0) > cap)


def _price(level: str | None) -> dict | None:
    if not level:
        return None
    symbol, word = PRICE_LABEL.get(level, ("", ""))
    if not symbol:
        return None
    return {"level": level, "symbol": symbol, "label": word}


def _is_food(place: dict) -> bool:
    return bool(set(place.get("types") or []) & FOOD_TYPES)


def _anchor_for(day: dict, meal: dict) -> dict | None:
    """這一餐要在哪一站附近吃。

    不是「當天的重心」—— 那會挑到一個誰也不在的點。要的是**吃飯前的最後一站**：
    使用者是從那裡走去吃飯的。找不到（餐期在第一站之前）就用第一站，
    再找不到就用住宿。
    """
    stops = [i for i in day["items"]
             if i.get("planned_end") and i["lat"] is not None]
    before = [i for i in stops
              if itinerary._to_min(i["planned_end"], 0) <= meal["start_min"]]
    if before:
        return max(before, key=lambda i: itinerary._to_min(i["planned_end"], 0))
    # 這一餐前面沒有任何一站 —— 那使用者這個時候還在住宿／基地，不在第一站。
    # 早餐幾乎一定走這條路（07:30 的時候還沒出門），而用第一站當落點會把咖啡廳
    # 找到一個他要先搭三十分鐘車才到得了的地方，然後那杯咖啡就不是早餐了。
    anchor = day.get("anchor") or {}
    if anchor.get("lat") is not None:
        return {"name": anchor.get("name") or "住宿",
                "lat": anchor["lat"], "lon": anchor["lon"]}
    if stops:
        return stops[0]
    return None


# 日文搜尋用的餐期詞。「ランチ」「ディナー」是 Google 與食べログ 在日本都認得的字。
MEAL_WORD_JA = {"lunch": "ランチ", "dinner": "ディナー"}


def _query(anchor: dict, meal: dict, preferences: str, japanese: bool = False) -> str:
    """搜尋字串是**算出來的**，不是模型給的。

    形狀是「地標 附近 餐期 偏好」，因為 Google 的文字搜尋吃這種：
    「清水寺 附近 午餐 拉麵」比「京都好吃的拉麵」準得多 —— 前者有一個它認得的
    地標可以定位。

    日本的行程整句改用日文（「伏見稲荷大社 周辺 ランチ」）：搜出來的店名才會是
    日文，而那是食べログ 配得上的唯一形式（見呼叫端的註解）。
    """
    word = MEAL_WORD_JA.get(meal.get("slot")) if japanese else None
    parts = [str(anchor.get("name") or "").strip(),
             "周辺" if japanese else "附近",
             word or str(meal.get("query") or meal["label"])]
    hint = (preferences or "").strip()
    if hint:
        parts.append(hint[:20])
    return " ".join(p for p in parts if p)


def _fallback_queries(anchor: dict, area: str | None, slot: str,
                      preferences: str, japanese: bool) -> list[str]:
    """湊不滿選項時的第二、第三個問法。

    順序是「換掉最可能是兇手的那一個字」：

      1. 拿掉偏好字詞（「在地小吃」會把結果縮得很窄）
      2. 餐期換成通用的「レストラン／餐廳」（ランチ 這個字有些店不掛）
      3. 地標換成區域名（山上的景點附近本來就沒有店，但那一區有）

    每一個都是一次計費搜尋，所以呼叫端只在還缺的時候才往下走。
    """
    spot = str(anchor.get("name") or "").strip()
    near = "周辺" if japanese else "附近"
    generic = "レストラン" if japanese else "餐廳"
    meal_word = MEAL_WORD_JA.get(slot) if japanese else \
        next((m["label"] for m in itinerary.MEAL_SLOTS if m["slot"] == slot), "用餐")
    out = []
    if preferences.strip():
        out.append(" ".join(x for x in (spot, near, meal_word) if x))
    out.append(" ".join(x for x in (spot, near, generic) if x))
    if area and area != spot:
        out.append(" ".join(x for x in (area, near, generic) if x))
    return out


def _next_stop_for(day: dict, meal: dict, anchor: dict | None) -> dict | None:
    """餐期之後緊接著的下一站（用來算順路走廊繞路成本）。沒有下一站就回 None。"""
    stops = [i for i in (day.get("items") or [])
             if i.get("lat") is not None and i.get("lon") is not None]
    anchor_id = (anchor or {}).get("id")
    anchor_end = itinerary._to_min((anchor or {}).get("planned_end"), -1)
    after = []
    for item in stops:
        if anchor_id is not None and item.get("id") == anchor_id:
            continue
        start_m = itinerary._to_min(item.get("planned_start"), -1)
        if start_m >= meal["start_min"] or (anchor_end >= 0 and start_m > anchor_end):
            after.append((start_m, item))
    if not after:
        return None
    after.sort(key=lambda pair: pair[0])
    return after[0][1]


def _is_open_for_meal(place: dict, weekday: int | None, window: dict,
                      hold_min: int) -> tuple[bool, str | None]:
    """在評分前預先過濾公休或已過 Last Order 的餐廳。

    沒有營業時間（hours_json 為空）不擋 —— 缺欄位不是拒絕的理由。
    """
    if weekday is None:
        return True, None
    hours_raw = place.get("hours_json")
    if not hours_raw:
        return True, None
    if isinstance(hours_raw, dict):
        hours_raw = json.dumps(hours_raw, ensure_ascii=False)
    spans = itinerary._hours_for_weekday(hours_raw, weekday)
    if spans is None:
        return True, None
    if not spans:
        return False, "closed_weekday"
    min_overlap = min(LAST_ORDER_BUFFER_MIN, max(15, hold_min // 2))
    for opens, closes in spans:
        eat_start = max(window["start_min"], opens)
        if eat_start >= window["end_min"]:
            continue
        if (closes - eat_start) < LAST_ORDER_BUFFER_MIN:
            continue
        if (window["end_min"] - eat_start) < min_overlap:
            continue
        return True, None
    return False, "closed_or_past_last_order"


def _infer_cuisine(entry: dict) -> str | None:
    """從 Google type / Tabelog genre / Guide / 店名推斷標準化菜系標籤。"""
    tb = entry.get("tabelog") or {}
    guide = entry.get("guide") or {}
    if guide.get("cuisine") and guide["cuisine"] not in ("restaurant", "food"):
        return str(guide["cuisine"])
    haystack = " ".join(
        str(v or "") for v in (
            tb.get("genre"),
            entry.get("type"),
            entry.get("primary_type"),
            " ".join(entry.get("types") or []) if isinstance(entry.get("types"), list) else "",
            entry.get("name"),
        )
    ).lower()
    if not haystack.strip():
        return None
    for cuisine, keywords in _CUISINE_KEYWORDS:
        if any(kw in haystack for kw in keywords):
            return cuisine
    return None


def _cuisines_by_day(plan: dict) -> dict[int, set[str]]:
    out: dict[int, set[str]] = {}
    for day in plan.get("days") or []:
        cs: set[str] = set()
        for item in day.get("items") or []:
            if item.get("kind") == "food":
                c = _infer_cuisine(item)
                if c:
                    cs.add(c)
        if cs:
            out[day["day_index"]] = cs
    return out


def _diversity_penalty(cuisine: str | None, day_index: int,
                       cuisines_by_day: dict[int, set[str]]) -> tuple[float, str | None]:
    if not cuisine:
        return 0.0, None
    if cuisine in cuisines_by_day.get(day_index, set()):
        return DIVERSITY_SAME_DAY_PENALTY, f"同天已排過類似料理（{cuisine}）"
    if (cuisine in cuisines_by_day.get(day_index - 1, set())
            or cuisine in cuisines_by_day.get(day_index + 1, set())):
        return DIVERSITY_ADJACENT_DAY_PENALTY, f"相鄰行程日已排過類似料理（{cuisine}）"
    if sum(1 for cs in cuisines_by_day.values() if cuisine in cs) >= 2:
        return DIVERSITY_REPEAT_TRIP_PENALTY, f"整趟已多次出現類似料理（{cuisine}）"
    return 0.0, None


def _booking_metadata(place: dict) -> dict:
    """結構化訂位難度與排隊時間預估（供前哨檢查與 UI 顯示）。"""
    tb = place.get("tabelog") or {}
    guide = place.get("guide") or {}
    guide_diff = (guide.get("booking_difficulty") or "").strip().lower()
    guide_award = str(guide.get("award") or "")
    guide_source = str(guide.get("source") or "")
    tb_score = float(tb.get("score") or 0)
    cautions = tb.get("cautions") or []
    reserve_text = str(tb.get("reserve") or "")
    awards = tb.get("awards") or []
    rating = float(place.get("rating") or 0)
    count = int(place.get("review_count") or 0)
    text_blob = " ".join(
        str(v or "") for v in (place.get("name"), place.get("summary"), place.get("website"))
    ).lower()

    walk_in_only = ("予約不可" in cautions) or ("予約不可" in reserve_text)
    requires_reservation = False
    if not walk_in_only and (
        "完全予約制" in cautions
        or "完全予約制" in reserve_text
        or guide_diff in ("hard", "reservation_required")
        or "star" in guide_award.lower()
        or guide_source == "catchtable"
        or any(k in text_blob for k in ("完全予約制", "予約制", "預約制", "omakase", "懐石", "懷石"))
    ):
        requires_reservation = True

    queue_min = 0
    if awards or tb_score >= 3.7 or (walk_in_only and tb_score >= 3.55):
        queue_min = 45
    elif tb_score >= 3.5 or guide_diff in ("hard", "moderate") or (rating >= 4.5 and count >= 1500):
        queue_min = 30
    elif rating >= 4.3 and count >= 1000:
        queue_min = 15

    if requires_reservation or queue_min >= 40 or guide_diff == "hard":
        difficulty = "hard"
    elif queue_min >= 20 or guide_diff == "moderate" or ("予約可" in reserve_text):
        difficulty = "moderate"
    elif rating or tb_score:
        difficulty = "walk_in"
    else:
        difficulty = "unknown"

    alert = None
    if difficulty == "hard" or requires_reservation or queue_min >= 25:
        parts = []
        if requires_reservation:
            parts.append("需提前訂位")
        elif walk_in_only:
            parts.append("不接受訂位，僅現場候位")
        if queue_min >= 25:
            parts.append(f"預估排隊約 {queue_min} 分鐘")
        alert = {
            "level": "high" if difficulty == "hard" else "medium",
            "requires_reservation": requires_reservation,
            "queue_estimate_min": queue_min,
            "message": "；".join(parts) or "熱門名店建議提早安排",
            "checklist_label": (
                f"餐廳訂位：{place.get('name')}" if requires_reservation
                else f"提早候位：{place.get('name')}"
            ),
        }

    return {
        "booking_difficulty": difficulty,
        "queue_estimate_min": queue_min,
        "booking_alert": alert,
    }


def _divergence(place: dict) -> dict | None:
    """比對 Google 與食べログ 評分剪刀差：標出觀光客洗分店或在地愛店。"""
    rating = place.get("rating")
    tb_score = (place.get("tabelog") or {}).get("score")
    if rating is None or not tb_score:
        return None
    rating_f = float(rating)
    count = int(place.get("review_count") or 0)
    tb_f = float(tb_score)
    if (rating_f >= 4.2 and count >= 200 and tb_f < 3.15) or (rating_f >= 4.4 and tb_f < 3.25):
        return {
            "kind": "tourist_trap",
            "badge": "觀光客高分警訊",
            "google_rating": rating_f,
            "tabelog_score": tb_f,
            "detail": f"Google {rating_f:.1f}★（{count} 則）但食べログ僅 {tb_f:.2f}，可能偏觀光客評價",
        }
    if tb_f >= 3.55 and (rating_f <= 4.1 or (count < 300 and rating_f <= 4.25)):
        return {
            "kind": "local_gem",
            "badge": "在地人愛店",
            "google_rating": rating_f,
            "tabelog_score": tb_f,
            "detail": f"食べログ {tb_f:.2f} 高分（Google {rating_f:.1f}★），是在地口碑實力派",
        }
    return None


def _card(place: dict, walk: dict) -> dict:
    """一張候選卡。**Google 的欄位原樣攤出來** —— 沒有一個是我們生成的。"""
    return {
        "place_id": place.get("place_id"),
        "name": place.get("name"),
        "address": place.get("address"),
        "lat": place.get("lat"), "lon": place.get("lon"),
        "rating": place.get("rating"),
        "review_count": place.get("review_count"),
        "price": _price(place.get("price_level")),
        "type": place.get("primary_type"),
        "types": place.get("types") or [],
        "summary": place.get("summary"),
        "photo_name": (place.get("photo") or {}).get("name"),
        "website": place.get("website"),
        "hours_unknown": not place.get("hours_json"),
        "walk": walk,
        "cuisine": _infer_cuisine(place),
        "score": 0.0,          # enrich 之後再算（食べログ／指南／多樣性會影響排序）
    }


def _walk(anchor: dict, place: dict, next_stop: dict | None = None) -> dict:
    metres = cities.distance_m(anchor["lat"], anchor["lon"],
                               place["lat"], place["lon"])
    leg = itinerary._estimate_leg(anchor["lat"], anchor["lon"],
                                  place["lat"], place["lon"])
    out = {"metres": int(round(metres)), "minutes": leg["minutes"],
           "mode": leg["travel_mode"], "text": leg["duration_text"],
           # 估算值一定要看得出來是估算值：這是直線距離換算的，不是實際路線。
           "basis": "estimated",
           "detour_metres": int(round(metres)),
           "detour_minutes": leg["minutes"],
           "corridor": False}
    if next_stop and next_stop.get("lat") is not None and next_stop.get("lon") is not None:
        d_prev_next = cities.distance_m(anchor["lat"], anchor["lon"],
                                        next_stop["lat"], next_stop["lon"])
        if d_prev_next >= 50.0:
            d_r_next = cities.distance_m(place["lat"], place["lon"],
                                         next_stop["lat"], next_stop["lon"])
            detour_m = max(0.0, metres + d_r_next - d_prev_next)
            if detour_m < 100.0:
                detour_min = 0
            else:
                leg_rn = itinerary._estimate_leg(place["lat"], place["lon"],
                                                 next_stop["lat"], next_stop["lon"])
                leg_pn = itinerary._estimate_leg(anchor["lat"], anchor["lon"],
                                                 next_stop["lat"], next_stop["lon"])
                detour_min = max(0, leg["minutes"] + leg_rn["minutes"] - leg_pn["minutes"])
            out["detour_metres"] = int(round(detour_m))
            out["detour_minutes"] = detour_min
            out["corridor"] = True
            out["next_stop"] = next_stop.get("name")
    return out


def _score(place: dict, walk: dict) -> float:
    """排序分數。**食べログ 有分數的話它說話比較大聲。**

    理由是尺度不一樣：Google 在日本幾乎分辨不出好壞（一條街五家拉麵全部 4.3–4.6），
    而食べログ 3.5 分就是前 5%、3.7 以上是這一區真的會排隊的店。所以把它換算成
    一個加分：(食べログ − 3.3) × 3，也就是 3.6 分約等於 +0.9、3.9 分約 +1.8 ——
    足以把一家「Google 4.6 但食べログ 3.2」的店壓在下面。

    同時整合：順路走廊繞路成本、多日菜系多樣性懲罰、城市名物加權、米其林／CatchTable
    指南加分、以及 Google vs 食べログ 剪刀差修正。
    """
    rating = place.get("rating") or 0
    count = place.get("review_count") or 0
    adjusted = ((rating * count + PRIOR_RATING * PRIOR_COUNT)
                / (count + PRIOR_COUNT))
    bonus = 0.0
    tabelog_score = (place.get("tabelog") or {}).get("score")
    if tabelog_score:
        bonus += max(0.0, (float(tabelog_score) - TABELOG_BASELINE) * TABELOG_WEIGHT)
    guide = place.get("guide") or {}
    if guide.get("source") == "michelin_bib":
        bonus += MICHELIN_GUIDE_BOOST
    elif guide.get("source") == "catchtable":
        bonus += CATCHTABLE_GUIDE_BOOST
    if place.get("signature_match"):
        bonus += SIGNATURE_DISH_BOOST
    div = place.get("divergence") or {}
    if div.get("kind") == "tourist_trap":
        bonus -= TOURIST_TRAP_PENALTY
    elif div.get("kind") == "local_gem":
        bonus += LOCAL_GEM_BOOST
    diversity_pen = float(place.get("diversity_penalty") or 0.0)
    effective_walk = walk.get("detour_minutes", walk["minutes"]) if walk.get("corridor") else walk["minutes"]
    return adjusted + bonus - diversity_pen - effective_walk * WALK_PENALTY_PER_MIN


_GUIDE_CUISINE_ZH: dict[str, str] = {
    "ramen": "拉麵",
    "udon_soba": "烏龍／蕎麥麵",
    "sushi": "壽司",
    "tempura_tonkatsu": "天婦羅／炸豬排",
    "yakiniku_bbq": "燒肉／牛排",
    "izakaya": "居酒屋",
    "unagi": "鰻魚飯",
    "okonomiyaki": "大阪燒",
    "street_food": "在地小吃",
    "kaiseki_japanese": "懷石／日本料理",
    "seafood": "海鮮料理",
    "curry": "咖哩",
    "nabe": "鍋物",
    "korean": "韓式料理",
    "thai": "泰式料理",
    "chinese_dimsum": "中式／點心",
    "noodles": "麵食",
    "cafe_bakery": "咖啡／輕食",
    "western": "西式料理",
}

_GUIDE_PRICE_HINT: dict[tuple[str, str], str] = {
    ("ramen", "Bib Gourmand"): "約 ¥1,000–1,800（參考）",
    ("ramen", "1 Star"): "約 ¥1,500–2,500（參考）",
    ("udon_soba", "Bib Gourmand"): "約 ¥1,000–2,000（參考）",
    ("udon_soba", "1 Star"): "約 ¥2,000–4,000（參考）",
    ("tempura_tonkatsu", "Bib Gourmand"): "約 ¥1,800–3,500（參考）",
    ("unagi", "1 Star"): "約 ¥5,000–8,000（參考）",
    ("kaiseki_japanese", "Bib Gourmand"): "約 ¥3,500–6,000（參考）",
    ("kaiseki_japanese", "1 Star"): "約 ¥12,000+（參考）",
    ("okonomiyaki", "Bib Gourmand"): "約 ¥1,200–2,000（參考）",
    ("street_food", "Bib Gourmand"): "約 ¥600–1,200（參考）",
}


def _enrich_card_presentation(card: dict, *, slot: str, city_hint: str) -> None:
    """幫每張候選餐廳卡補齊可判斷資訊：實景照片、價位字串、推薦餐點、Google 地圖連結。"""
    tb = card.get("tabelog") or {}
    guide = card.get("guide") or {}

    # 1. 價位：食べログ預算 > Google 價位 > 指南參考價位
    price_text = None
    if slot == "lunch" and tb.get("budget_lunch"):
        price_text = f"午餐 {tb['budget_lunch']}"
    elif slot == "dinner" and tb.get("budget_dinner"):
        price_text = f"晚餐 {tb['budget_dinner']}"
    elif tb.get("budget_lunch") or tb.get("budget_dinner"):
        price_text = tb.get("budget_lunch") or tb.get("budget_dinner")
    elif card.get("price") and isinstance(card["price"], dict):
        sym = card["price"].get("symbol") or ""
        lbl = card["price"].get("label") or ""
        price_text = f"{sym} {lbl}".strip() or None
    elif card.get("price_hint"):
        price_text = card["price_hint"]
    card["price_text"] = price_text

    # 2. 推薦餐點清單
    dishes: list[str] = []
    if guide.get("signature_dish"):
        dishes.append(str(guide["signature_dish"]))
    if card.get("signature_match") and card["signature_match"] not in dishes:
        dishes.append(str(card["signature_match"]))
    card["recommended_dishes"] = dishes

    # 3. 實景／料理照片：Google photo_name > 食べログ照片 > 實景縮圖後備
    if not card.get("photo_url"):
        if tb.get("photo"):
            card["photo_url"] = tb["photo"]
        elif not card.get("photo_name") and not travel_research._is_test_mode():
            dish_hint = dishes[0] if dishes else (card.get("type") or "美食")
            card["photo_url"] = travel_research.build_photo_thumb_url(
                f"{city_hint} {card.get('name') or ''} {dish_hint}".strip()
            )

    # 4. 地圖查詢連結
    if not card.get("google_maps_url"):
        q = f"{city_hint} {card.get('name') or ''}".strip() or card.get("name") or ""
        card["google_maps_url"] = travel_research.google_maps_search_url(q)


def options(trip_id: str, *, day_index: int | None = None, slot: str | None = None,
            limit: int = DEFAULT_OPTIONS, preferences: str = "",
            include_filled: bool = False, include_research: bool = True) -> dict:
    """每一個餐期，給幾家附近評價高的候選。

    一餐一次搜尋。回傳的每一筆都是**搜尋結果本身**，所以它一定存在、一定有座標、
    一定有營業時間 —— 加進行程時是 0 次計費呼叫（整包已經在快取裡）。

    `include_filled=True` 連**已經排好的那幾餐**也給選項。使用者的原話：
    「我需要你提供我吃的選項，而不是只推薦一家」—— 而那句話對已經被自動補上的
    那幾餐一樣成立。已經排的那一家會標成 `current`，其他的就是可以換過去的選擇。
    """
    try:
        from . import itinerary_agent
    except ImportError:
        import itinerary_agent

    if not maps_client.configured():
        return {"error": "還沒設定 COMPOSIO_API_KEY，查不到餐廳。", "meals": []}

    plan = itinerary.plan(trip_id)
    if plan is None:
        return {"error": "找不到這趟旅程。", "meals": []}
    days = {d["day_index"]: d for d in plan["days"]}
    # 食べログ 只有日本有。查不到縣就完全不做這件事 —— 那不是錯誤，
    # 而且畫面上不會出現任何空的「食べログ」區塊。
    trip_dest = plan["trip"].get("destination") or plan["trip"].get("city_code")
    pref = tabelog.prefecture_of(trip_dest)
    cuisines_by_day = _cuisines_by_day(plan)

    gaps = itinerary_agent.meal_gaps(trip_id)
    if include_filled:
        gaps = _all_meals(plan, gaps)
    if day_index is not None:
        gaps = [g for g in gaps if g["day_index"] == day_index]

    out, calls = [], 0
    for gap in gaps:
        day = days.get(gap["day_index"])
        if day is None:
            continue
        for want in gap["missing"]:
            if slot and want["slot"] != slot:
                continue
            meal = next((m for m in itinerary.MEAL_SLOTS
                         if m["slot"] == want["slot"]), None)
            if meal is None:
                continue
            window = {"start_min": itinerary._to_min(meal["start"], 0),
                      "end_min": itinerary._to_min(meal["end"], 24 * 60),
                      "label": meal["label"]}
            anchor = _anchor_for(day, window)
            if anchor is None:
                out.append({"day_index": gap["day_index"], "slot": want["slot"],
                            "label": meal["label"], "candidates": [],
                            "note": "這天還沒有帶座標的地點，所以不知道要找哪裡附近。"})
                continue
            next_stop = _next_stop_for(day, window, anchor)

            query = _query(anchor, {**window, "slot": want["slot"]},
                           preferences, japanese=bool(pref))
            calls += 1
            meal_bias = (
                {"lat": anchor["lat"], "lon": anchor["lon"], "radius_m": WIDE_WALK_M}
                if anchor and anchor.get("lat") is not None and anchor.get("lon") is not None
                else None
            )
            try:
                # 日本的行程用**日文**搜。兩個理由，第二個是實測逼出來的：
                #
                # 1. google-maps skill 第 9 條：地名逐字引用、不翻譯。店門口暖簾上
                #    寫的是「うなぎ 四代目菊川」，不是「Unagi Yondaime Kikukawa」——
                #    使用者到了現場要拿這個名字認門、問路。
                # 2. **食べログ 才配對得上。** 用 zh-TW 搜出來的名字跟食べログ 的
                #    日文名零字元重疊，實測配對到 0 家 —— 分數與特色一家都掛不上，
                #    畫面上看起來就像「這一區食べログ 都沒收」。
                found = maps_places.search(
                    query, limit=SEARCH_LIMIT, trip_id=trip_id,
                    bias=meal_bias,
                    language="ja" if pref else "zh-TW")
            except (maps_client.MapsError, maps_client.MapsUnconfigured) as exc:
                out.append({"day_index": gap["day_index"], "slot": want["slot"],
                            "label": meal["label"], "candidates": [],
                            "query": query, "note": f"搜尋失敗：{exc}"})
                continue

            picks, seen_ids = [], set()
            widened = False
            extra_query = None
            filtered_closed_ids: set[str] = set()
            day_weekday = day.get("weekday")

            def collect(places, radius):
                """把一批搜尋結果變成候選。預先過濾公休／已過 Last Order，回傳新增數。"""
                added = 0
                for place in places or []:
                    if place.get("lat") is None or not _is_food(place):
                        continue
                    if not maps_osm.is_valid_food_name(place.get("name")):
                        continue
                    pid = place.get("place_id") or place.get("name")
                    if place.get("place_id") in seen_ids or (pid and pid in filtered_closed_ids):
                        continue
                    is_open, _ = _is_open_for_meal(place, day_weekday, window, meal["hold"])
                    if not is_open:
                        if pid:
                            filtered_closed_ids.add(pid)
                        continue
                    walk = _walk(anchor, place, next_stop=next_stop)
                    in_range = (
                        walk["metres"] <= radius
                        or (walk.get("corridor") and walk["detour_metres"] <= radius
                            and walk["metres"] <= WIDE_WALK_M * 2)
                    )
                    if not in_range:
                        continue
                    seen_ids.add(place.get("place_id"))
                    picks.append(_card(place, walk))
                    added += 1
                return added

            collect(found.get("places"), MAX_WALK_M)

            # 湊不滿四個的時候，**先放寬距離**（免費），再考慮多花一次搜尋。
            # 順序反過來的話，每一個冷門一點的路口都會變成一筆帳單。
            if len(picks) < MIN_OPTIONS:
                widened = collect(found.get("places"), WIDE_WALK_M) > 0
            # 還是不夠就換字再搜。**換字，不是換範圍** ——
            # 「伏見稲荷大社 周辺 ランチ」只回一家的時候，問題往往在那個字：
            # 換成「レストラン」或用區域名當地標，Google 就給得出別的店。
            # OSM 路徑已經用座標 viewbox 抓完附近所有餐廳，換字只會查到同一批，略過以保極速。
            if found.get("source") != "osm":
                for fallback in _fallback_queries(anchor, gap.get("area"),
                                                  want["slot"], preferences,
                                                  japanese=bool(pref)):
                    if len(picks) >= MIN_OPTIONS:
                        break
                    if fallback == query:
                        continue
                    calls += 1
                    extra_query = fallback
                    try:
                        more = maps_places.search(
                            fallback, limit=SEARCH_LIMIT, trip_id=trip_id,
                            bias=meal_bias,
                            language="ja" if pref else "zh-TW")
                    except (maps_client.MapsError, maps_client.MapsUnconfigured):
                        continue
                    collect(more.get("places"), WIDE_WALK_M)

            # 順手併入附近 2.2 公里內的米其林必比登／星級名店（離線 CSV，零網路成本），
            # 並寫入快取讓使用者可以直接一鍵加入行程。
            try:
                city_code = restaurant_guides.resolve_city_code(trip_dest)
                if city_code and anchor.get("lat") is not None and anchor.get("lon") is not None:
                    for g in restaurant_guides.get_michelin_guides(city_code):
                        glat, glon = g.get("lat"), g.get("lon")
                        if glat is None or glon is None:
                            continue
                        dist = cities.distance_m(anchor["lat"], anchor["lon"], glat, glon)
                        if dist > WIDE_WALK_M * 1.6:
                            continue
                        gpid = f"osm:guide:{g['id']}"
                        if gpid in seen_ids:
                            continue
                        g_cuisine_key = str(g.get("cuisine") or "").strip()
                        g_award = str(g.get("award") or "米其林推薦").strip()
                        g_type = _GUIDE_CUISINE_ZH.get(g_cuisine_key) or "餐廳"
                        g_price_hint = _GUIDE_PRICE_HINT.get((g_cuisine_key, g_award))
                        g_place = {
                            "place_id": gpid,
                            "name": g.get("name_local") or g.get("name"),
                            "address": None,
                            "lat": float(glat),
                            "lon": float(glon),
                            "rating": None,
                            "review_count": None,
                            "primary_type": g_type,
                            "types": ["restaurant", "food", "point_of_interest", "establishment"],
                            "place_like": True,
                            "hours_json": None,
                            "website": g.get("url"),
                            "phone": None,
                            "price_level": None,
                            "summary": None,
                            "photo": None,
                            "source": "osm",
                        }
                        maps_places.cache_summary(g_place, language="ja" if pref else "zh-TW")
                        seen_ids.add(gpid)
                        g_card = _card(g_place, _walk(anchor, g_place, next_stop=next_stop))
                        if g_price_hint:
                            g_card["price_hint"] = g_price_hint
                        picks.append(g_card)
            except Exception:
                pass

            # 食べログ：掛分數與特色到候選上，同時拿回這一區的高分榜。
            # **它是加分項，不是相依** —— 掛掉就當沒有這件事（`enrich` 回空）。
            day_pref = tabelog.prefecture_of(gap.get("area")) or pref
            marks = {"matched": 0, "area": None, "top": []}
            if day_pref:
                try:
                    marks = tabelog.enrich(picks, day_pref, gap.get("area"))
                except Exception:
                    marks = {"matched": 0, "area": None, "top": []}

            # 米其林必比登 & CatchTable 指南比對（全地區離線／快取可用）
            guide_info = {"city_code": None, "matched": 0, "michelin": [], "catchtable": [], "signature_dishes": []}
            try:
                guide_info = restaurant_guides.enrich_candidates(
                    picks, trip_dest, area_name=gap.get("area"))
            except Exception:
                pass

            for pick_row in picks:                     # 分數要在 enrich 之後重算
                cuisine = _infer_cuisine(pick_row)
                pick_row["cuisine"] = cuisine
                div_penalty, div_note = _diversity_penalty(cuisine, gap["day_index"], cuisines_by_day)
                pick_row["diversity_penalty"] = div_penalty
                if div_note:
                    pick_row["diversity_note"] = div_note
                sig = restaurant_guides.match_signature_dish(
                    pick_row, trip_dest, area_name=gap.get("area"))
                if sig:
                    pick_row["signature_match"] = sig
                div = _divergence(pick_row)
                if div:
                    pick_row["divergence"] = div
                meta = _booking_metadata(pick_row)
                pick_row.update(meta)
                pick_row["score"] = round(_score(pick_row, pick_row["walk"]), 3)
            picks.sort(key=lambda p: (-p["score"], p["name"] or ""))

            # 若這一天尚未排定該餐，將首選菜系先記進跨日多樣性集合，避免連兩天推同一菜系
            if picks and picks[0].get("cuisine"):
                cuisines_by_day.setdefault(gap["day_index"], set()).add(picks[0]["cuisine"])

            # 榜單與候選卡上的日文（類別、車站、那句特色）翻成中文。
            # **只翻真的會顯示出來的那幾家**，一次呼叫翻整批；翻過的店存起來，
            # 同一家在別天再出現就免費。翻不了就維持日文。
            shown = _affordable(marks.get("top") or [], want["slot"])
            try:
                translate_rows(
                    shown + [p["tabelog"] for p in picks if p.get("tabelog")],
                    llm_json=itinerary_agent._llm_json)
            except Exception:  # noqa: BLE001 - 翻譯掛掉不能擋住找餐廳
                pass
            top_candidates = picks[:max(MIN_OPTIONS, limit)]
            city_hint = (
                plan["trip"].get("city_name")
                or plan["trip"].get("destination_label")
                or str(trip_dest or "")
            ).strip()
            for cand in top_candidates:
                _enrich_card_presentation(cand, slot=want["slot"], city_hint=city_hint)
            for tb_row in shown:
                if isinstance(tb_row, dict) and not tb_row.get("photo") and not travel_research._is_test_mode():
                    tb_row["photo"] = travel_research.build_photo_thumb_url(
                        f"{city_hint} {tb_row.get('name') or ''} {tb_row.get('genre_zh') or tb_row.get('genre') or '美食'}".strip()
                    )

            # 單餐精選查詢（點擊某天「找餐廳建議」）時，預設同步爬網路攻略文章與 YouTube，
            # 讓使用者不必另外切頁就能直接看到部落客／YT 推薦的照片、必點餐點、價位與出處！
            research_data = None
            if include_research and day_index is not None and slot is not None and not travel_research._is_test_mode():
                try:
                    area_hint = (gap.get("area") or anchor.get("name") or "").strip()
                    res_q = " ".join(p for p in (meal["label"], preferences.strip()) if p).strip()
                    research_data = travel_research.research_places(
                        trip_id=trip_id,
                        area=area_hint,
                        day_index=gap["day_index"],
                        query=res_q,
                        category="food",
                        max_web=3,
                        max_youtube=2,
                    )
                except Exception:
                    research_data = None

            booking_alerts = [
                {
                    "name": c["name"],
                    "place_id": c.get("place_id"),
                    **c["booking_alert"],
                }
                for c in top_candidates if c.get("booking_alert")
            ]
            out.append({
                "tabelog": {
                    "area": marks.get("area"),
                    "matched": marks.get("matched") or 0,
                    # 這一區食べログ 高分的那幾家。它們可能不在 Google 的名單裡 ——
                    # 那正是列出來的理由：「附近有什麼」跟「這一區哪家強」是兩個問題。
                    "top": shown,
                    # 因為預算而沒有列出來的高分店有幾家 —— 使用者要知道
                    # 「這一區還有更好的，只是很貴」，那是他自己的決定。
                    "priced_out": _priced_out(marks.get("top") or [], want["slot"]),
                },
                "guides": guide_info,
                "research": (
                    {
                        "topic": research_data.get("topic"),
                        "overview": research_data.get("overview"),
                        "spots": (research_data.get("spots") or [])[:12],
                        "web_sources": research_data.get("web_sources") or [],
                        "youtube_sources": research_data.get("youtube_sources") or [],
                        "cached": bool(research_data.get("cached")),
                    }
                    if isinstance(research_data, dict) and (research_data.get("spots") or [])
                    else None
                ),
                "day_index": gap["day_index"],
                "date": gap.get("date"),
                "slot": want["slot"],
                "label": meal["label"],
                "area": gap.get("area"),
                "anchor": {"name": anchor.get("name")},
                "next_stop": {"name": next_stop.get("name")} if next_stop else None,
                "query": query,
                "dwell_min": meal["hold"],
                "filtered_closed": len(filtered_closed_ids),
                "booking_alerts": booking_alerts,
                # 現在排的是哪一家（有的話）。它不是「答案」，是**其中一個選項** ——
                # 畫面上它跟其他家並排，只是多一個「目前」的標記。
                "current": next((c for c in (day["items"] or [])
                                 if c.get("meal_slot") == want["slot"]), None),
                "candidates": top_candidates,
                # 怎麼湊到這些的，要講。一家走 22 分鐘的店跟一家走 5 分鐘的店
                # 並排時，使用者有權知道為什麼那一家會在名單上。
                "widened": widened,
                "extra_query": extra_query,
                "note": (None if len(picks) >= MIN_OPTIONS else
                         (f"這附近只找得到 {len(picks)} 家有評分的餐飲店"
                          f"（已經放寬到 {int(WIDE_WALK_M)} 公尺、也換過一次搜尋字詞）。"
                          if picks else
                          "這附近沒有查到有評分的餐飲店 —— 換一個偏好字詞再試，"
                          "或直接用搜尋自己加。")),
            })
    return {"meals": out, "budget_used": calls, "prefecture": pref,
            "basis": ("評分、評論數、價位、類型與介紹是 Google 的資料，"
                      "食べログ 的分數、類別、預算與那句特色是食べログ 上寫的；"
                      "走路時間與順路繞路是直線距離換算的估算值。"
                      "排序：先依營業時間與最後點餐過濾，再結合食べログ、米其林／CatchTable、"
                      "評論數加權 Google 評分、城市名物、多日菜系多樣性與順路繞路成本。")}


# ---------- 食べログ詳情的中文層 ----------
#
# 這個檔案開頭說「這一段沒有模型」——翻譯不違反那句話的理由：內容仍然全部是
# 食べログ 上寫的，模型只換語言、不產生任何一個新的事實，而且畫面上標明
# 「中文為翻譯」。兩條路，貴的那條只走必要的部分：
#
#   * 注意事項與定休日：**查表**（予約不可→不接受訂位、火→週二）。
#     這些是固定詞彙，查表比模型準，而且免費。
#   * 自由文字（營業時間、備考、帶小孩、口コミ…）：一次 `_llm_json` 呼叫
#     （由呼叫端注入，跟 `web_enrich` 同一個不循環 import 的理由），
#     operation 標 `itinerary.tabelog_zh`，翻完存 30 天 —— 一家店只付一次。
#
# 翻譯是加分項，不是相依：LLM 沒 key、逾時、回垃圾，都退回顯示日文原文。

_DAY_ZH = {"月": "週一", "火": "週二", "水": "週三", "木": "週四",
           "金": "週五", "土": "週六", "日": "週日", "祝": "國定假日"}

# 食べログ 的類別是**固定詞彙**，所以查表 —— 免費、每次一樣，而且不會把
# 「日本料理」翻成別的東西。查不到的原封不動（例如「イノベーティブ」這種新詞），
# 因為看得懂日文原文，好過看到一個翻歪的中文。
_GENRE_ZH = {
    "寿司": "壽司", "鮨": "壽司", "日本料理": "日本料理", "懐石・会席料理": "懷石料理",
    "うどん": "烏龍麵", "そば": "蕎麥麵", "ラーメン": "拉麵", "つけ麺": "沾麵",
    "カレーうどん": "咖哩烏龍麵", "天ぷら": "天婦羅", "とんかつ": "炸豬排",
    "焼き鳥": "烤雞串", "鳥料理": "雞肉料理", "焼肉": "燒肉", "牛料理": "牛肉料理",
    "ステーキ": "牛排", "すき焼き": "壽喜燒", "しゃぶしゃぶ": "涮涮鍋",
    "うなぎ": "鰻魚", "どじょう": "泥鰍", "居酒屋": "居酒屋", "定食・食堂": "定食",
    "カレー": "咖哩", "洋食": "洋食", "フレンチ": "法式料理", "イタリアン": "義式料理",
    "中華料理": "中華料理", "餃子": "餃子", "お好み焼き": "大阪燒", "たこ焼き": "章魚燒",
    "串揚げ・串かつ": "炸串", "おでん": "關東煮", "海鮮": "海鮮", "魚介料理": "海鮮料理",
    "野菜料理": "蔬食", "麺類": "麵類", "パン": "麵包", "カフェ": "咖啡廳",
    "喫茶店": "喫茶店", "コーヒー専門店": "咖啡專賣", "ケーキ": "蛋糕",
    "洋菓子": "西點", "和菓子": "和菓子", "大福": "大福", "甘味処": "甜點店",
    "かき氷": "刨冰", "アイスクリーム": "冰淇淋", "チョコレート": "巧克力",
    "マカロン": "馬卡龍", "バー": "酒吧", "ワインバー": "紅酒吧", "ビストロ": "小酒館",
    "そば・うどん": "蕎麥烏龍麵", "丼もの": "丼飯", "弁当": "便當",
}

_SYSTEM_PR_ZH = """你是翻譯。把食べログ 排行榜上每一家店的那句介紹翻成台灣用語的繁體中文。

規則：
- 只翻譯，不增刪、不評論、不推薦。數字、金額照抄。
- 店名與料理名保留日文原文，料理名第一次出現時在後面補中文
  （例：釜玉うどん（釜玉烏龍麵））。
- **每一句都必須翻成中文**，照抄日文原文是錯誤輸出。原句被截斷（結尾是「…」或
  斷在半句）就翻到斷的地方為止，不要自己補完。

輸入是一個陣列，每筆有 i（編號）與 pr（日文原句）。
只回 JSON：{"rows": [{"i": 0, "pr_zh": "中文"}, ...]}，i 要對得回輸入。"""

# LLM 只翻這些自由文字欄位。closed／cautions 走查表，score／預算是數字不用翻。
_TB_ZH_FIELDS = ("reserve", "payment", "hours", "seats", "private_room",
                 "smoking", "parking", "kids", "remark")

_SYSTEM_TB_ZH = """你是翻譯。把食べログ店家頁上的日文欄位忠實翻成台灣用語的繁體中文。

規則：
- **每一個輸出值都必須是繁體中文**，把日文原文照抄回來是錯誤輸出。
  唯二可以保留日文的是店名與料理名（料理名第一次出現時在後面補中文，
  例：釜玉うどん（釜玉烏龍麵））。
- 只翻譯，不增刪資訊、不評論、不推薦。數字、金額、時間、電話照抄。
- 口コミ是吃過的人寫的心得：忠實翻出他講的內容與語氣，不要改寫成介紹文或廣告。
- 曜日翻成週幾（火→週二）。

只回 JSON。一般欄位鍵名跟輸入一樣、值換成中文；輸入裡沒有的鍵不要出現。
reviews 逐筆翻譯，順序、筆數跟輸入一致，**輸出鍵名用 title_zh 與 excerpt_zh**。
menu 逐筆翻譯菜名與說明，順序、筆數跟輸入一致，**輸出鍵名用 name_zh 與 desc_zh**——
菜名翻成中文、原文放括號裡（例：鰻魚飯便當（うな重））。

例：輸入 {"reserve": "予約不可", "reviews": [{"title": "味噌が濃厚で旨い", "excerpt": "麺はもちもち"}],
　　　　　"menu": [{"name": "うな重"}]}
　　輸出 {"reserve": "不接受訂位", "reviews": [{"title_zh": "味噌濃郁好吃", "excerpt_zh": "麵條很 Q 彈"}],
　　　　　"menu": [{"name_zh": "鰻魚飯便當（うな重）"}]}"""


def _closed_zh(text: str) -> str:
    """定休日的查表翻譯：「火曜日」→「週二」、「水・木」→「週三、週四」。
    看不懂的形狀（「不定休」「祝日のみ」…）原文照給 —— 翻錯公休日比不翻更糟。"""
    bare = (text or "").replace("曜日", "").replace("曜", "").strip()
    days = [_DAY_ZH[c] for c in bare if c in _DAY_ZH]
    others = [c for c in bare if c not in _DAY_ZH and c not in "・、 　"]
    if days and not others:
        return "、".join(days)
    return text


def _caution_zh(caution: str) -> str:
    """注意事項 chips 的查表翻譯。查不到的原文照給。"""
    fixed = {"予約不可": "不接受訂位", "完全予約制": "一定要先訂位",
             "現金のみ": "只收現金", "カード不可": "不收信用卡"}
    if caution in fixed:
        return fixed[caution]
    if caution.startswith("定休日："):
        return f"公休：{_closed_zh(caution[4:])}"
    return caution


def _genre_zh(text: str | None) -> str | None:
    """「うどん、カレーうどん、天ぷら」→「烏龍麵、咖哩烏龍麵、天婦羅」。
    逐項查表，查不到的那一項留日文 —— 半句看得懂好過整句翻歪。"""
    if not text:
        return None
    parts = [p.strip() for p in re.split(r"[、,]", text) if p.strip()]
    out = [_GENRE_ZH.get(p, p) for p in parts]
    zh = "、".join(out)
    return zh if zh != text else None


def _station_zh(text: str | None) -> str | None:
    """「藤森駅 505m」→「藤森站 505m」。站名本身不翻 —— 到了現場要照著找。"""
    if not text or "駅" not in text:
        return None
    return text.replace("駅", "站")


def translate_rows(rows: list[dict], *, llm_json) -> None:
    """榜單那幾家的類別／車站／特色句 → 中文，**就地補上 `*_zh` 欄位**。

    分成兩種成本，跟 `detail_with_zh` 同一個道理：

      * 類別與車站：**查表**，免費而且每次一樣。
      * 那句特色（`pr`）：一次 LLM 翻**整批**（一個餐期五家，一次呼叫），
        翻好按店存 `pr_zh:{url}` —— 同一家店在別天、別的餐期再出現就不必再翻。

    翻譯是加分項：任何一步失敗就是沒有 `*_zh`，畫面照樣顯示日文原文。
    """
    todo = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        row["genre_zh"] = _genre_zh(row.get("genre"))
        row["station_zh"] = _station_zh(row.get("station"))
        if not (row.get("pr") or "").strip() or row.get("pr_zh"):
            continue
        cached = tabelog._cached(f"pr_zh:{row.get('url')}", tabelog.LIST_TTL)
        if cached and cached.get("pr"):
            row["pr_zh"] = cached["pr"]
        else:
            todo.append(row)
    if not todo:
        return
    payload = [{"i": i, "pr": row["pr"]} for i, row in enumerate(todo)]
    try:
        parsed = llm_json(_SYSTEM_PR_ZH, json.dumps(payload, ensure_ascii=False),
                          operation="itinerary.tabelog_zh")
    except Exception:  # noqa: BLE001 - 翻不了就維持日文，不擋找餐廳
        return
    for entry in (parsed.get("rows") or []):
        if not isinstance(entry, dict):
            continue
        try:
            row = todo[int(entry.get("i"))]
        except (TypeError, ValueError, IndexError):
            continue
        text = str(entry.get("pr_zh") or "").strip()
        # 照抄原文不算翻譯 —— 不寫進 zh 也不存快取，下次再試。
        if not text or text == row.get("pr"):
            continue
        row["pr_zh"] = text[:160]
        if row.get("url"):
            tabelog._store(f"pr_zh:{row['url']}", {"pr": row["pr_zh"]})


def _translate_detail(detail: dict, llm_json) -> dict:
    """自由文字欄位＋口コミ → 中文。一次呼叫翻整家店。失敗回空 dict——
    呼叫端會照樣把日文原文端出去，翻譯掛了不能讓「看詳情」跟著掛。"""
    src = {k: detail[k] for k in _TB_ZH_FIELDS if detail.get(k)}
    reviews = [{"title": r.get("title"), "excerpt": r.get("excerpt")}
               for r in (detail.get("reviews") or []) if r.get("title")]
    if reviews:
        src["reviews"] = reviews
    # 菜單只翻名字與說明 —— 價錢是數字，不經過模型（翻譯不該有機會改到錢）。
    menu = [{"name": m.get("name"), "desc": m.get("desc")}
            for m in (detail.get("menu") or []) if m.get("name")]
    if menu:
        src["menu"] = menu
    if not src:
        return {}
    try:
        parsed = llm_json(_SYSTEM_TB_ZH, json.dumps(src, ensure_ascii=False),
                          operation="itinerary.tabelog_zh")
    except Exception:  # noqa: BLE001 - 沒 key／逾時／回垃圾都退回原文
        return {}
    out: dict = {}
    for key in _TB_ZH_FIELDS:
        value = parsed.get(key)
        if key in src and isinstance(value, str) and value.strip():
            out[key] = value.strip()[:300]
    rows = []
    for i, row in enumerate(parsed.get("reviews") or []):
        if i >= len(reviews) or not isinstance(row, dict):
            break          # 筆數只能比原文少，不能多 —— 多出來的是編的
        # 輸出鍵名刻意用 title_zh／excerpt_zh，跟輸入不同名：實測 gpt-4o-mini
        # 會把同名鍵的值原封不動抄回來（欄位翻了、口コミ 沒翻）——強迫它填一個
        # 新鍵名就沒有「照抄」這條省力路可走。舊鍵名也認得，換模型不用回來改。
        title = str(row.get("title_zh") or row.get("title") or "").strip()
        excerpt = str(row.get("excerpt_zh") or row.get("excerpt") or "").strip()
        # 抄回原文仍然不是翻譯 —— 丟掉這一筆，讓下面把整包當失敗處理
        # （不進快取，下一次點開再試），而不是把「沒翻」存成 30 天的「翻好了」。
        if title and title != (reviews[i].get("title") or ""):
            rows.append({"title": title[:120], "excerpt": excerpt[:240] or None})
    if rows:
        out["reviews"] = rows
    elif reviews:
        return {}          # 有口コミ 要翻卻一筆都沒翻成 —— 整包算失敗
    dishes = []
    for i, row in enumerate(parsed.get("menu") or []):
        if i >= len(menu) or not isinstance(row, dict):
            break          # 跟 reviews 同一條規則：筆數只能少不能多
        name = str(row.get("name_zh") or row.get("name") or "").strip()
        desc = str(row.get("desc_zh") or row.get("desc") or "").strip()
        # 菜名照抄不算失敗（うな重 這種名字翻不翻都認得），照抄就不放中文層，
        # 畫面直接用原文 —— 跟口コミ 不同：菜名沒翻不影響「看得懂這家賣什麼」。
        dishes.append({
            "name": name[:80] if name and name != (menu[i].get("name") or "") else None,
            "desc": desc[:120] or None,
        })
    if any(d["name"] or d["desc"] for d in dishes):
        out["menu"] = dishes
    return out


def detail_with_zh(url: str, *, llm_json) -> dict | None:
    """`tabelog.detail` 加上中文層（`zh` 鍵）。

    查表的部分（注意事項、定休日）每次現算 —— 免費而且不會錯。
    LLM 的部分存 `detail_zh:{url}`，跟詳情本體同一個 30 天節奏；只在翻成功時
    存，失敗不存 —— 下一次點開會再試，而不是把「沒翻到」快取成常態。
    """
    detail = tabelog.detail(url)
    if not detail:
        return None
    key = f"detail_zh:{url}"
    zh = tabelog._cached(key, tabelog.DETAIL_TTL)
    if zh is None:
        zh = _translate_detail(detail, llm_json)
        if zh:
            tabelog._store(key, zh)
    zh = dict(zh or {})
    if detail.get("cautions"):
        zh["cautions"] = [_caution_zh(c) for c in detail["cautions"]]
    if detail.get("closed"):
        zh.setdefault("closed", _closed_zh(detail["closed"]))
    out = dict(detail)
    if zh:
        out["zh"] = zh
    return out


def pick(trip_id: str, day_index: int, slot: str, place_id: str | None = None,
         dwell_min: int | None = None, query: str | None = None,
         replace: bool = True) -> dict:
    """使用者選了一家。

    兩條路進來：

    * `place_id` —— Google 那份候選。**0 次計費呼叫**，整包資料在搜尋那一步
      已經存進快取。
    * `query` —— 食べログ 榜單上的店。它們是從食べログ 抓的，沒有 Google 的
      place_id 也沒有座標，所以要**一次搜尋**去換座標與營業時間（排程需要）。
      這一次呼叫是使用者按下去才發生的，而且畫面上會先說。

    `replace=True`：這一餐已經有一家的話就換掉。使用者按「換這家」時要的是換，
    不是變成一天吃兩頓午餐。
    """
    if slot not in itinerary.MEAL_SLOT_KEYS:
        return {"error": "不認得這個餐期"}
    place = None
    if place_id:
        place = maps_places.details(place_id, trip_id=trip_id)
    elif query:
        try:
            # 食べログ 的店名是日文，所以用日文查 —— 用 zh-TW 查一個日文店名，
            # Google 會回一家「名字翻起來像」的別家店。
            found = maps_places.search(query, limit=1, trip_id=trip_id, language="ja")
        except (maps_client.MapsError, maps_client.MapsUnconfigured) as exc:
            return {"error": f"查這家店的位置失敗：{exc}"}
        place = (found.get("places") or [None])[0]
        if place and place.get("lat") is None:
            place = None
    if not place:
        return {"error": "找不到這個地點 —— 重新查一次候選再選。"}

    # 換掉這一餐原本那一家。**先刪再加**：兩家同一個餐期會讓排程排出一天兩頓午餐，
    # 而畫面上那看起來只是「這天有很多吃的」。
    if replace:
        day_now = next((d for d in itinerary.plan(trip_id)["days"]
                        if d["day_index"] == day_index), None)
        for item in ((day_now or {}).get("items") or []) + ((day_now or {}).get("overflow") or []):
            if item.get("meal_slot") == slot and item.get("place_id") != place.get("place_id"):
                itinerary.delete_item(item["id"])
    # 同一天不准出現同一個地方兩次。**實測踩到**：Day 9 的「休憩處 さるや」在
    # 11:32 已經是那天的一站（沒有標餐期），而缺晚餐的搜尋又把它排到第一名，
    # 於是同一家店在同一天出現兩次 —— 而它看起來完全正常。
    #
    # `itinerary_agent._add_one` 早就有這道檢查，這條路徑當初漏了。
    # 同一個規則有兩個入口而只有一個擋，那個沒擋的遲早會被走到。
    day = next((d for d in itinerary.plan(trip_id)["days"]
                if d["day_index"] == day_index), None)
    if day:
        for item in day["items"] + day["overflow"]:
            if (item.get("place_id") and item["place_id"] == place.get("place_id")) \
                    or item["name"] == place.get("name"):
                return {"error": f"「{place['name']}」這天已經排過了 —— 換一家。"}

    meal = next((m for m in itinerary.MEAL_SLOTS if m["slot"] == slot), None)
    created = itinerary.add_item(
        trip_id, place["name"], day_index=day_index, kind="food",
        meal_slot=slot,
        dwell_min=dwell_min or (meal["hold"] if meal else None),
        lat=place.get("lat"), lon=place.get("lon"), address=place.get("address"),
        place_id=place.get("place_id"), hours_json=place.get("hours_json"),
        source="google", place_payload=place,
    )
    if created is None:
        return {"error": "找不到這趟旅程"}
    if created.get("error"):
        return {"error": created["error"]}

    # **把它插到餐期該在的位置**，而不是接在最後面。
    #
    # 實測踩到：Day 1 補進來的午餐被排到 19:24，而那家店 14:00 就打烊了。
    # 原因是重算時間用 `optimise=False`（保留使用者的順序，見 schedule_day），
    # 而新加的項目 `sort_order` 在最後 —— 於是「不重排順序」正確地把它留在
    # 晚餐後面。
    #
    # 兩個需求都要滿足：不准重排使用者的順序，也不准把午餐放到晚上。
    # 所以不動其他項目的相對順序，只把新的這一筆放進它該在的那一格。
    _slot_into_place(trip_id, day_index, created["id"], slot)
    day = itinerary.schedule_day(trip_id, day_index, optimise=False)
    enriched_place = dict(place)
    try:
        plan_now = itinerary.plan(trip_id)
        trip_dest = (plan_now or {}).get("trip", {}).get("destination")
        restaurant_guides.enrich_candidates([enriched_place], trip_dest)
    except Exception:
        pass
    booking_meta = _booking_metadata(enriched_place)
    return {
        "added": created,
        "day": day,
        "booking_difficulty": booking_meta["booking_difficulty"],
        "queue_estimate_min": booking_meta["queue_estimate_min"],
        "booking_alert": booking_meta["booking_alert"],
    }


def booking_alerts_for_trip(trip_id: str) -> list[dict]:
    """掃描整趟已排餐飲項目，回傳需要提前訂位或排隊提醒的結構化清單（供 preflight／UI 用）。"""
    plan = itinerary.plan(trip_id)
    if not plan:
        return []
    trip_dest = plan["trip"].get("destination") or plan["trip"].get("city_code")
    alerts: list[dict] = []
    for day in plan.get("days") or []:
        area_name = (day.get("area") or {}).get("name")
        for item in day.get("items") or []:
            if item.get("kind") != "food":
                continue
            probe = dict(item)
            try:
                restaurant_guides.enrich_candidates([probe], trip_dest, area_name=area_name)
            except Exception:
                pass
            meta = _booking_metadata(probe)
            if meta.get("booking_alert"):
                alerts.append({
                    "day_index": day["day_index"],
                    "date": day.get("date"),
                    "slot": item.get("meal_slot"),
                    "name": item.get("name"),
                    "place_id": item.get("place_id"),
                    **meta["booking_alert"],
                })
    return alerts


def _slot_into_place(trip_id: str, day_index: int, item_id: int, slot: str) -> None:
    """把新加的餐排進時間上該在的位置，其他項目的相對順序完全不動。"""
    meal = next((m for m in itinerary.MEAL_SLOTS if m["slot"] == slot), None)
    if meal is None:
        return
    end_min = itinerary._to_min(meal["end"], 24 * 60)
    day = next((d for d in itinerary.plan(trip_id)["days"]
                if d["day_index"] == day_index), None)
    if not day:
        return
    others = [i for i in day["items"] if i["id"] != item_id]
    # 排在「最後一個在餐期結束前就做完的項目」後面。找不到就放最前面。
    index = 0
    for position, item in enumerate(others, start=1):
        if item["planned_end"] and itinerary._to_min(item["planned_end"], 0) <= end_min:
            index = position
    order = [i["id"] for i in others]
    order.insert(index, item_id)
    itinerary.reorder_day(trip_id, day_index, order)
