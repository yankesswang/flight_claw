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

try:
    from . import cities, itinerary
    from .maps import client as maps_client
    from .maps import places as maps_places
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import cities
    import itinerary
    from maps import client as maps_client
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
# 一次搜尋要幾筆。多拿一些好過濾（景點、非餐飲、沒評分的會被丟掉）。
SEARCH_LIMIT = 10
DEFAULT_OPTIONS = 4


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
    if stops:
        return stops[0]
    anchor = day.get("anchor") or {}
    if anchor.get("lat") is not None:
        return {"name": anchor.get("name") or "住宿",
                "lat": anchor["lat"], "lon": anchor["lon"]}
    return None


def _query(anchor: dict, meal: dict, preferences: str) -> str:
    """搜尋字串是**算出來的**，不是模型給的。

    形狀是「地標 附近 餐期 偏好」，因為 Google 的文字搜尋吃這種：
    「清水寺 附近 午餐 拉麵」比「京都好吃的拉麵」準得多 —— 前者有一個它認得的
    地標可以定位。
    """
    parts = [str(anchor.get("name") or "").strip(), "附近", meal["label"]]
    hint = (preferences or "").strip()
    if hint:
        parts.append(hint[:20])
    return " ".join(p for p in parts if p)


def _walk(anchor: dict, place: dict) -> dict:
    metres = cities.distance_m(anchor["lat"], anchor["lon"],
                               place["lat"], place["lon"])
    leg = itinerary._estimate_leg(anchor["lat"], anchor["lon"],
                                  place["lat"], place["lon"])
    return {"metres": int(round(metres)), "minutes": leg["minutes"],
            "mode": leg["travel_mode"], "text": leg["duration_text"],
            # 估算值一定要看得出來是估算值：這是直線距離換算的，不是實際路線。
            "basis": "estimated"}


def _score(place: dict, walk: dict) -> float:
    rating = place.get("rating") or 0
    count = place.get("review_count") or 0
    adjusted = ((rating * count + PRIOR_RATING * PRIOR_COUNT)
                / (count + PRIOR_COUNT))
    return adjusted - walk["minutes"] * WALK_PENALTY_PER_MIN


def options(trip_id: str, *, day_index: int | None = None, slot: str | None = None,
            limit: int = DEFAULT_OPTIONS, preferences: str = "") -> dict:
    """每一個缺的餐期，給幾家附近評價高的候選。

    一餐一次搜尋。回傳的每一筆都是**搜尋結果本身**，所以它一定存在、一定有座標、
    一定有營業時間 —— 加進行程時是 0 次計費呼叫（整包已經在快取裡）。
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

    gaps = itinerary_agent.meal_gaps(trip_id)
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

            query = _query(anchor, window, preferences)
            calls += 1
            try:
                found = maps_places.search(query, limit=SEARCH_LIMIT, trip_id=trip_id)
            except (maps_client.MapsError, maps_client.MapsUnconfigured) as exc:
                out.append({"day_index": gap["day_index"], "slot": want["slot"],
                            "label": meal["label"], "candidates": [],
                            "query": query, "note": f"搜尋失敗：{exc}"})
                continue

            picks = []
            for place in (found.get("places") or []):
                if place.get("lat") is None or not _is_food(place):
                    continue
                walk = _walk(anchor, place)
                if walk["metres"] > MAX_WALK_M:
                    continue
                picks.append({
                    "place_id": place.get("place_id"),
                    "name": place.get("name"),
                    "address": place.get("address"),
                    "lat": place.get("lat"), "lon": place.get("lon"),
                    # 以下全部是 Google 的欄位，原樣攤出來。
                    "rating": place.get("rating"),
                    "review_count": place.get("review_count"),
                    "price": _price(place.get("price_level")),
                    "type": place.get("primary_type"),
                    "summary": place.get("summary"),
                    "photo_name": (place.get("photo") or {}).get("name"),
                    "website": place.get("website"),
                    "hours_unknown": not place.get("hours_json"),
                    "walk": walk,
                    "score": round(_score(place, walk), 3),
                })
            picks.sort(key=lambda p: (-p["score"], p["name"] or ""))
            out.append({
                "day_index": gap["day_index"],
                "date": gap.get("date"),
                "slot": want["slot"],
                "label": meal["label"],
                "area": gap.get("area"),
                "anchor": {"name": anchor.get("name")},
                "query": query,
                "dwell_min": meal["hold"],
                "candidates": picks[:max(1, limit)],
                "note": None if picks else
                        "這附近沒有查到有評分的餐飲店 —— 換一個偏好字詞再試，"
                        "或直接用搜尋自己加。",
            })
    return {"meals": out, "budget_used": calls,
            "basis": ("評分、評論數、價位、類型與介紹都是 Google 的資料；"
                      "走路時間是直線距離換算的估算值。排序用評論數加權過，"
                      "所以「十幾則的 4.9 分」不會排在「三千則的 4.3 分」前面。")}


def pick(trip_id: str, day_index: int, slot: str, place_id: str,
         dwell_min: int | None = None) -> dict:
    """使用者選了一家。**0 次計費呼叫** —— 整包資料在搜尋那一步已經存進快取。"""
    if slot not in itinerary.MEAL_SLOT_KEYS:
        return {"error": "不認得這個餐期"}
    place = maps_places.details(place_id, trip_id=trip_id)
    if not place:
        return {"error": "快取裡沒有這個地點 —— 重新查一次候選再選。"}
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
    return {"added": created, "day": day}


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
