"""自動排出一趟行程：Shape（整趟的形狀）→ Collect（每天挑地方）→ Schedule（排時間）。

## 三段，而不是原本的兩段

原本只有 Collect 與 Schedule，而那漏掉了一個沒有人在問的問題。實際發生的事：
一趟京都十五天的行程排出來**十五天全部在京都市內**，每天兩個點、十一點多就結束。
每一天單獨看都對，錯在沒有任何一次呼叫站在整趟的高度看過它 —— 模型一天一天被問
「這天去哪」，就一天一天在同一個城市裡挑最有名的點。

所以前面補了一段 Shape（`itinerary_areas`）：先決定這趟要在哪幾個區域展開、
哪幾天出遠門、每一天的時間裡有多少真的能用。那是**排程問題不是品味問題**
（要看的是天數、時間窗、車程、連續幾天會膩），所以它是程式，不是模型。

## 分工，以及為什麼是這樣分

模型做兩件事：提出「這附近有哪些值得整天待著的區域」，以及「這一天在這一區要去
哪些地方」。它擅長這個 —— 它知道奈良值得從京都跑一趟，知道帶小孩的人不會想連兩天
走一萬步。

它不做的事：時間、順序、移動時間。這三樣交給它，實測會出現三種錯，而且三種都不會
自己說（詳見 `itinerary.schedule_day` 的註解）：編造車程、排出「唸起來順」而不是
走起來快的順序、把公休日排進去。

所以這裡的輸出是**一串搜尋詞**，不是一份行程。搜尋詞餵給 Google，回來的是真實座標
與真實營業時間，再交給排程器。模型的話沒有一個字會直接變成使用者看到的時間。

**它講的車程也不算。** 它會說「京都到天橋立一小時」（實際兩小時二十分），而
「這天塞不塞得下」就是靠那個數字決定的。所有車程一律走 `_verify_areas` 去查，
查不到的用直線距離估，兩者都標明來源。

## 一天排幾個點不再是使用者填的數字

以前畫面上有個「每天 3 個點」的輸入框，而那個 3 跟這一天有多長、要不要坐一小時車、
要不要吃兩頓飯全都沒有關係。現在點數由 `itinerary.day_budget` 從時間窗反推 ——
出遠門的那天自己會排得比較少，因為車程真的吃掉了兩個小時。使用者仍然可以指定
（`places_per_day`），那是題目，不是可以被演算法推翻的假設。

## 它推薦的理由是推薦，不是事實

`why` 欄位存進 `ItineraryItem.note`，但**在畫面上要看得出來是誰說的**。模型說
「這裡的夜景很有名」跟 Google 評論說的是兩件事，混在一起使用者會以為都是查證過的。

## 查無就是查無

模型講出一個不存在的地方是常態（尤其是餐廳）。搜尋帶 `expected_name`，找不到就
**記下來並回報**，絕不拿附近另一家頂替 —— 這是 google-maps skill 的第 6 條，
在行程裡代價更高：問答答錯當下就知道，行程排錯是到了現場才知道。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

try:
    from . import (
        agent, cities, itinerary, itinerary_areas, itinerary_versions, settings,
        trip_bookings, trips, web_enrich,
    )
    from .maps import client as maps_client
    from .maps import places as maps_places
    from .maps import routes as maps_routes
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import agent
    import cities
    import itinerary
    import itinerary_areas
    import itinerary_versions
    import settings
    import trip_bookings
    import trips
    import web_enrich
    from maps import client as maps_client
    from maps import places as maps_places
    from maps import routes as maps_routes

MAX_DAYS = 21          # 超過這個天數一次排完，是在燒錢也是在讓人讀不完
LLM_TIMEOUT = 90
# 一次矩陣最多問幾個候選區域。maps.routes 的上限是 12 個點，基地佔一個。
MAX_AREA_HUBS = 11
# 一批送幾天給模型。**一天一次**，而這個數字是實測改下來的：
#
# 一批四天的時候，京都 15 天有兩批（第 5–8、9–12 天）整批落空 —— 而它們不是失敗，
# 是模型把 `day` 從 1 開始重新編號了（我要第 5–8 天，它回 1–4）。程式照 day 對號，
# 於是那八天一個點都沒進去，畫面上看起來就像「這幾天 AI 沒有想法」。
#
# 一天一次同時解掉兩件事：模型漏答一天的機率變低（只有一天可以答），而且**就算它
# 又把 day 寫錯，一批只有一天，對號的答案只有一個**，不必猜。代價是 15 次
# gpt-4o-mini 呼叫，那是幾分錢；收益是十五天都有東西。
DAYS_PER_CALL = 1
# 一次規劃最多送幾次計費搜尋。十五天的行程本來就要六十幾次 —— 這個上限存在
# 不是為了省那幾次，是為了讓「額度用完」變成一句說得出口的話而不是一張帳單。
SEARCH_BUDGET = 150
# 連續這麼多次地點搜尋回空，就當「搜尋那一層壞了」而不是「這幾個地方查無」。
#
# 八次是刻意訂得寬的：模型偶爾會給一個不存在的店名，連兩三次查無在真跑裡看得到；
# 但**連續八個都查無**沒有一次是真的 —— 那個形狀只出現在搜尋層自己掛掉的時候。
# 2026-08-28 那趟大阪就是這樣跑完 300 次的：每一次都查無，每一次都照樣扣預算，
# 兩輪各燒滿 150 次，最後寫下「排好 0 個地方」然後標成成功。
EMPTY_STREAK_MAX = 8
ERROR_STREAK_MAX = 3
_FATAL_MAPS_TOKENS = (
    "quota exceeded",
    "resource_exhausted",
    "http 429",
    "billing",
    "api_key_invalid",
    "permission_denied",
    "request_denied",
)
# 落地之後多久才真的開始玩／起飛前多久要離開市區。這兩個數字讓抵達日與回程日
# 的時間窗變成算得出來的東西，而不是 prompt 裡一句「排少一點」。
AIRPORT_IN_MIN = 120
AIRPORT_OUT_MIN = 210
# 一個點離「那一天的落點」最遠可以多遠。
#
# 實測真跑抓到：模型給了「東茶屋街」，Google 老實地回了金澤那個 ——
# **離京都 192 公里**，而它排進了第 1 天的東山。排程器有講話（「回住宿要 3 小時
# 33 分、23:07 才到得了」），但那已經是下游了：一個在別的縣的點，根本不該進來。
#
# 這跟「行政區」那道過濾是同一類的錯：一個看起來完全正常、也真的存在的搜尋結果，
# 只是**不是使用者要的那一個**。距離分得出來，而且跟語言無關。
MAX_DAY_RADIUS_M = 35000.0
# 少排的那幾天最多補幾輪，以及少幾個才值得補。
MAX_REPAIR_ROUNDS = 1
# 補餐廳時一批送幾天。比排行程寬鬆：一天只要一兩家店，模型不會像產出七十個
# 地點時那樣開始重複。
MEALS_PER_CALL = 3
REPAIR_MIN_SHORT = 2


class GenerateError(RuntimeError):
    pass


def _abort_if_searches_broken(calls: "_Budget") -> None:
    """連續回空或 Google Maps 回報配額／權限／連續錯誤時立刻中止，避免白跑上百次查詢。

    停下來會丟掉還沒排的那幾天，而那正是要的：繼續跑的代價是把預算燒完、
    再交出一份空行程 —— 已經寫進 DB 的那幾天照樣留著（行程是文件，
    中斷不會讓做完的部分消失）。
    """
    if not calls.searches_broken:
        return
    if calls.fatal_error:
        raise GenerateError(
            f"Google Maps 地點查詢中斷（{calls.fatal_error}）—— "
            "這不是景點查無，而是 Google Maps / Composio 配額或權限異常。"
            "請檢查 Composio 的 google_maps 連線帳號與 Google Cloud Places API 配額後再試；"
            "已經排進去的那幾天留著。")
    if calls.error_streak >= ERROR_STREAK_MAX:
        raise GenerateError(
            f"連續 {calls.error_streak} 次呼叫 Google Maps 失敗（{calls.last_error}）—— "
            "先看「地圖狀態」（/api/maps/status）與 Composio 連線帳號，修好再排；"
            "已經排進去的那幾天留著。")
    raise GenerateError(
        f"連續 {calls.streak} 次地點搜尋都回空（這一輪 {calls.spent} 次裡有 "
        f"{calls.empty} 次沒有結果）—— 這不是「這幾個地方查無」，是搜尋那一層壞了。"
        "先看「地圖狀態」（/api/maps/status）與 Composio 的連線帳號，修好再排；"
        "已經排進去的那幾天留著。")


def _llm_json(system: str, user: str, *, operation: str = "itinerary.json") -> dict:
    """一次 LLM 呼叫，強制回 JSON。透過 agent.complete_json 同時支援 OpenAI／地端 LLM／claude -p／codex。"""
    try:
        return agent.complete_json(system, user, operation=operation)
    except agent.AgentError as exc:
        raise GenerateError(str(exc)) from exc


# ---------- 第一段：這趟旅程的形狀（去哪幾個區、要不要出遠門）----------
#
# 這一段是這一輪補上的，而它補的是一個結構性的漏洞：**以前沒有任何一次呼叫問過
# 「這趟十五天要不要離開這個城市」**。模型只被一天一天地問「這天去哪」，於是它
# 一天一天地在同一個城市裡挑最有名的點，十五天都在京都市內，每一天單獨看都對。
#
# 這裡問的是整趟的形狀，而且**只問地名，不問車程**：模型給的車程會是「京都到
# 天橋立一小時」（實際兩小時二十分），而一天塞不塞得下就是靠那個數字決定的。
# 車程一律去 Google 查（`_verify_areas`）。
_SYSTEM_AREAS = """你是熟悉當地的行程規劃者。這一輪**不要排任何一天**，只回答一件事：
這趟旅程應該在哪些區域展開。

分兩種：

1. `districts` —— 基地城市裡值得各排一天的**分區**（例如京都的「東山」「嵐山」
   「洛中」「金閣寺・西陣」「伏見」）。一個分區就是一天走得完的範圍，兩個點之間
   步行或一段公車可達。天數多的旅程需要更多分區，不要只給兩三個最有名的。
2. `excursions` —— 從基地當日來回的**其他城市或地區**（例如從京都出發的奈良、
   宇治、大阪、神戶、姬路）。只列真的當日來回得了的地方。

規則：
- `query` 要能讓 Google 查到那一區的**交通樞紐或代表地標**（「奈良 近鐵奈良站」
  「宇治 平等院」），我們要靠它拿座標算車程。
- `est_one_way_min` 給你印象中的單程時間就好，**我們會自己去查真的車程**，
  查到的跟你說的不一樣時以查到的為準。
- 天數越多，`excursions` 要給越多個候選（我們會挑得下的那幾天用）。
- `why` 一句話，那是你的建議不是事實。

只回 JSON：
{"districts": [{"name": "東山", "query": "京都 清水寺", "why": "..."}],
 "excursions": [{"name": "奈良", "query": "奈良 近鐵奈良站", "est_one_way_min": 45,
                 "why": "..."}]}"""


# ---------- 第二段：這一天在這一區，挑地方 ----------
#
# 跟上一版的差別是**模型不再決定一天排幾個點**。點數由 `itinerary.day_budget`
# 從時間窗反推（扣掉來回車程與吃飯），這裡只是把那個數字告訴它。
# 以前那個數字是使用者在畫面上填的「每天 3 個點」—— 跟這一天有多長、要不要
# 坐一小時車、要不要吃兩頓飯，全都沒有關係。
_SYSTEM_PLACES = """你是幫人排當地行程的助理。你的工作**只有一件**：決定每一天要去哪些地方。

你不排時間、不排順序、不估移動時間 —— 那些由程式用 Google 路線算，你寫的任何時間
都會被丟掉。專心挑地方。

規則：
1. 每個地方要給 `name`（當地慣用的正式名稱）和 `query`（拿去 Google 搜尋的字串，
   **要把城市或地區寫進去**，例如「奈良 東大寺」）。
2. **每一天都指定了區域，你只能在那個區域裡挑。** 寫著「奈良」的那天不要出現
   京都市內的點，寫著「東山」的那天不要跑到嵐山 —— 那一天的車程預算是照那個
   區域算的，跨區就會塞不下。
3. 只提你有把握真實存在的地方。**寧可少排，不要編。** 編出來的店會被查出來是查無，
   那一天就少一個點。
4. `why` 寫 2 到 3 句、約 60 到 120 個中文字。第一句說這裡最值得體驗什麼，
   第二句說它為什麼適合這一天的區域、主題或使用者偏好，第三句可補實際逛法。
   這些是你的推薦與安排建議，不是查證過的歷史、營業或交通事實；不要編年份、典故、
   必吃品項或「一定不用排隊」之類無法從輸入確認的細節。
4b. **盡量給具體的地名**（「東大寺」「錦市場」「平等院」）。具體地名查得準；
   模糊的類別（「街頭小吃」「傳統市場」）Google 會回一家不相干的店 ——
   實測「馬尼拉 街頭小吃」回的是一家台式下午茶咖啡廳。真的只想指一個類別時，
   把 `name` 留空字串、`query` 寫得越具體越好。
5. `kind` 從這裡選：sight（景點）food（用餐）shop（購物）activity（體驗）
   rest（休息）transport（交通節點）。
6. **吃飯是每一天自己的一個欄位 `meals`，不是 `places` 裡的一筆。**
   我會告訴你那一天要排哪幾餐，你就在 `meals` 裡給同樣數量的物件，
   每一個帶 `slot`（"lunch" 或 "dinner"）、`name`、`query`、`dwell_min`。
   餐廳要在那一天的區域裡，`dwell_min` 給真實的用餐時間
   （拉麵 45、定食 60、懷石或名店排隊 90–120）。
   沒有指定餐廳的那一餐我們會自己留一段空白時間，但**有名字的一餐比一段空白有用**。
7. `dwell_min` 是建議停留分鐘數，會被夾在 5 到 480 之間。給真實的數字：
   大神社 60–90、大寺院 60、博物館 120、觀景台 45、老街散步 60–90。
8. 每一天要排到我指定的數量：`需要 N 個景點` 指的是**景點／體驗／購物，不含
   吃飯**，餐廳是另外加上去的。那個 N 是從當天的時間窗扣掉車程與吃飯之後算出來的，
   不是隨便給的 —— 少給一個，那一天就會空出一個多小時。
9. **不要重複已經排過的地方**（清單會列給你）。同一區排到第二次時，挑上次沒去的。

只回 JSON（`meals` 一定要有，數量照我在那一天寫的）：
{"days": [{"day": 1, "theme": "一句話主題",
  "places": [{"name": "...", "query": "...", "kind": "sight",
              "dwell_min": 60, "why": "..."}],
  "meals": [{"slot": "lunch", "name": "...", "query": "...",
             "dwell_min": 60, "why": "..."},
            {"slot": "dinner", "name": "...", "query": "...",
             "dwell_min": 90, "why": "..."}]}]}"""


def _areas_brief(trip: dict, day_rows: list[dict], preferences: str, pace: str,
                 multi_bases: list[str] | None = None) -> str:
    city = trip.get("city_name") or trip.get("destination_label") or trip["destination"]
    lines = [
        f"基地城市：{city}",
        f"總天數：{len(day_rows)} 天（{trip['depart_date']} 到 "
        f"{trip.get('return_date') or trip['depart_date']}）",
        f"人數：{trip.get('adults') or 2} 人",
        f"節奏：{itinerary.pace_conf(pace)['label']}",
        "",
    ]
    if multi_bases and len(multi_bases) >= 2:
        lines.append(
            f"這趟是多城市／換住宿行程，會經過：{' → '.join(multi_bases)}。"
            f"請給至少 {max(3, min(len(day_rows), 8))} 個分區，"
            f"以及至少 {max(2, len(day_rows) // 3)} 個當日來回的候選地。"
        )
    else:
        lines.append(
            f"這趟有 {len(day_rows)} 天都住在同一個基地。"
            f"請給至少 {max(3, min(len(day_rows), 8))} 個分區，"
            f"以及至少 {max(2, len(day_rows) // 3)} 個當日來回的候選地。"
        )
    if preferences.strip():
        lines += ["", f"使用者的偏好與要求：{preferences.strip()}"]
    return "\n".join(lines)


def _places_brief(trip: dict, plans: list[dict], preferences: str,
                  used_names: list[str]) -> str:
    city = trip.get("city_name") or trip.get("destination_label") or trip["destination"]
    lines = [f"基地城市：{city}", f"人數：{trip.get('adults') or 2} 人", ""]
    for plan in plans:
        area = plan["area"]
        budget = plan["budget"]
        weekday = f"（{plan['weekday_zh']}）" if plan.get("weekday_zh") else ""
        day_city = area.get("base_name") or city
        where = area.get("name") or day_city
        kind = "當日來回" if plan["kind"] == "excursion" else ("移動日" if plan.get("transfer_day") else "市區分區")
        meals = "、".join(m["label"] for m in budget["meals"]) or "不用排餐"
        line = (f"第 {plan['day_index']} 天 {plan.get('date')}{weekday}"
                f"｜城市：{day_city}"
                f"｜區域：{where}（{kind}）"
                f"｜現地可用 {budget['on_site_min']} 分鐘（已扣掉車程與吃飯）"
                f"｜需要 {budget['suggested_stops']} 個景點"
                f"｜另外加上：{meals}")
        lines.append(line)
        detail = []
        if area.get("one_way_min"):
            detail.append(f"單程車程 {area['one_way_min']} 分鐘，來回已經從時間裡扣掉")
        for reason in plan.get("reasons") or []:
            detail.append(reason)
        if area.get("why"):
            detail.append(f"這一區的重點：{area['why']}")
        if detail:
            lines.append("    " + "；".join(detail))
    if used_names:
        lines += ["", "已經排過、不要重複的地方："
                  + "、".join(used_names[-60:])]
    if preferences.strip():
        lines += ["", f"使用者的偏好與要求：{preferences.strip()}"]
    return "\n".join(lines)


# ---------- 基地與樞紐 ----------

def _city_base_for_code(code: str | None) -> dict | None:
    if not code:
        return None
    up = str(code).strip().upper()
    candidates = [up]
    mapped = cities.for_airport(up)
    if mapped:
        candidates.append(mapped)
    candidates.extend(cities.resolve(code))
    for c in candidates:
        coords = cities.coords_of(c)
        if coords:
            return {
                "name": f"{cities.name(c) or c}市中心",
                "city_code": c,
                "lat": coords[0],
                "lon": coords[1],
                "source": "city",
            }
    return None


def _base_point(trip: dict, plan: dict, day_index: int | None = None) -> dict | None:
    """這趟旅程（或指定天數）的基地在哪。車程、遠不遠、回不回得去，全部從這一點算。

    支援多城市與不同點進出（P1-1）：給 `day_index` 時會優先使用該天住宿錨點或
    `multi_city` 分段城市座標；查不到才回退主旅程城市，絕不猜一個座標。
    """
    days = plan.get("days") or []
    if day_index is not None:
        target_day = next((d for d in days if d["day_index"] == int(day_index)), None)
        if target_day is not None:
            anchor = target_day.get("anchor") or {}
            if anchor.get("lat") is not None and anchor.get("lon") is not None:
                return {
                    "name": anchor.get("name") or "住宿",
                    "lat": anchor["lat"],
                    "lon": anchor["lon"],
                    "source": anchor.get("kind") or "stay",
                    "city_code": (target_day.get("area") or {}).get("city_code") or trip.get("city_code"),
                }
            # Multi-city / open-jaw segment city for this specific day
            trip_stays = trip_bookings.stays(trip["id"]) if trip.get("id") else []
            day_city = trip_bookings.city_for_day(trip, target_day, trip_stays=trip_stays)
            if day_city:
                city_base = _city_base_for_code(day_city)
                if city_base is not None:
                    return city_base

    for day in days:
        anchor = day.get("anchor") or {}
        if anchor.get("lat") is not None and anchor.get("lon") is not None:
            return {"name": anchor.get("name") or "住宿", "lat": anchor["lat"],
                    "lon": anchor["lon"], "source": anchor.get("kind") or "stay"}
    for code in [trip.get("city_code"), trip.get("destination")]:
        coords = cities.coords_of(code) if code else None
        if coords:
            return {"name": f"{cities.name(code) or code}市中心",
                    "city_code": code,
                    "lat": coords[0], "lon": coords[1], "source": "city"}
    label = (trip.get("city_name") or trip.get("destination_label")
             or trip.get("destination"))
    for code in [trip.get("city_code"), trip.get("destination")]:
        for resolved in (cities.resolve(code) if code else []):
            coords = cities.coords_of(resolved)
            if coords:
                return {"name": f"{cities.name(resolved) or resolved}市中心",
                        "city_code": resolved,
                        "lat": coords[0], "lon": coords[1], "source": "city"}
    if label:
        try:
            found = maps_places.search(f"{label} 車站", limit=1)
        except (maps_client.MapsError, maps_client.MapsUnconfigured):
            return None
        hit = (found.get("places") or [None])[0]
        if hit and hit.get("lat") is not None:
            return {"name": hit["name"], "lat": hit["lat"], "lon": hit["lon"],
                    "source": "search"}
    return None


def _base_points_by_day(trip: dict, plan: dict, fallback: dict | None) -> tuple[dict[int, dict], set[int]]:
    """Resolve per-day base coordinates and detect multi-city / stay-change transfer days."""
    by_day: dict[int, dict] = {}
    transfer_days: set[int] = set()
    prev_key = None
    for day in plan.get("days") or []:
        idx = day["day_index"]
        day_base = _base_point(trip, plan, day_index=idx) or fallback
        if day_base is not None:
            by_day[idx] = day_base
            cur_key = (
                day_base.get("city_code") or day_base.get("name"),
                round(day_base["lat"], 2),
                round(day_base["lon"], 2),
            )
            if day.get("end_anchor") is not None:
                transfer_days.add(idx)
            elif prev_key is not None and cur_key != prev_key:
                transfer_days.add(idx)
            prev_key = cur_key
    return by_day, transfer_days


def _verify_areas(spots: list[dict], base: dict, trip_id: str,
                  calls: "_Budget | None" = None) -> tuple[list[dict], list[dict]]:
    """把模型講的地名變成座標與**真實車程**。

    兩件事在這裡發生，而它們都是模型做不到的：

      1. 地名 → 座標（一次搜尋一個，`limit=1`）。查無就是查無，不拿附近的頂替。
      2. 一次矩陣拿回全部的單程車程。**絕不迴圈 get_route** —— 那是 google-maps
         skill 第 7 條，這裡一次呼叫就能拿到十一個目的地。

    大眾運輸目前拿不到（見 maps/client.py 的實測），所以這是開車時間 ——
    它是下限，會標成 basis=google 但畫面上的說明會講清楚。查不到路線的那幾個
    退回直線距離估算，標 basis=estimated，一樣看得出來是估的。
    """
    resolved: list[dict] = []
    missing: list[dict] = []
    for spot in spots:
        query = str(spot.get("query") or spot.get("name") or "").strip()
        name = str(spot.get("name") or "").strip()
        if not query:
            continue
        base_bias = (
            {"lat": base["lat"], "lon": base["lon"], "radius_m": 80000}
            if base and base.get("lat") is not None and base.get("lon") is not None
            else None
        )
        try:
            found = maps_places.search(query, limit=1, bias=base_bias, trip_id=trip_id)
        except (maps_client.MapsError, maps_client.MapsUnconfigured) as exc:
            if calls is not None:
                calls.record_error(str(exc), fatal=isinstance(exc, maps_client.MapsUnconfigured))
            missing.append({**spot, "reason": f"查詢失敗：{exc}"})
            if calls is not None and calls.searches_broken:
                break
            continue
        hit = (found.get("places") or [None])[0]
        if hit is None or hit.get("lat") is None:
            if calls is not None:
                calls.record_empty()
            missing.append({**spot, "reason": "Google 查不到這個地區的樞紐，算不出車程"})
            continue
        if calls is not None:
            calls.record_hit()
        resolved.append({**spot, "name": name or hit["name"],
                         "hub": {"name": hit["name"], "lat": hit["lat"],
                                 "lon": hit["lon"], "place_id": hit.get("place_id")}})

    if not resolved:
        return [], missing

    points = [(base["lat"], base["lon"])] + [
        (s["hub"]["lat"], s["hub"]["lon"]) for s in resolved[:MAX_AREA_HUBS]]
    cells: dict = {}
    if len(points) >= 2:
        try:
            cells = maps_routes.matrix(points, "DRIVE",
                                      pairs=[(0, i) for i in range(1, len(points))],
                                      trip_id=trip_id)
        except Exception:
            cells = {}

    for index, spot in enumerate(resolved, start=1):
        cell = cells.get((0, index)) if index < len(points) else None
        seconds = (cell or {}).get("duration_seconds")
        if seconds:
            spot["one_way_min"] = max(1, int(round(seconds / 60)))
            spot["basis"] = (cell or {}).get("basis") or "google"
        else:
            leg = itinerary._estimate_leg(base["lat"], base["lon"],
                                          spot["hub"]["lat"], spot["hub"]["lon"])
            spot["one_way_min"] = leg["minutes"]
            spot["basis"] = "estimated"
    return resolved, missing


def _flight_windows(trip: dict, day_rows: list[dict]) -> list[dict]:
    """抵達日與回程日的時間窗。

    以前這兩天跟其他天一樣是 09:00–21:00，然後 prompt 裡寫一句「排少一點」讓
    模型自己看著辦 —— 而模型看不懂那句話代表幾點到幾點。班機時刻是**已知的
    數字**，把它變成時間窗，排程器就自己會少排，不需要任何人自制。
    """
    changed = []
    if not day_rows:
        return changed
    arr = _hhmm_of(trip.get("outbound_arr"))
    if arr is not None:
        first = day_rows[0]
        start = itinerary._to_hhmm(min(arr + AIRPORT_IN_MIN, 20 * 60))
        if first.get("window_start") in (None, "09:00") and start > "09:00":
            changed.append({"day_index": first["day_index"], "window_start": start,
                            "why": f"班機 {itinerary._to_hhmm(arr)} 落地，"
                                   f"加上入境與進市區"})
    dep = _hhmm_of(trip.get("inbound_dep"))
    if dep is not None and len(day_rows) > 1:
        last = day_rows[-1]
        end = itinerary._to_hhmm(max(dep - AIRPORT_OUT_MIN, 6 * 60))
        if last.get("window_end") in (None, "21:00") and end < "21:00":
            changed.append({"day_index": last["day_index"], "window_end": end,
                            "why": f"班機 {itinerary._to_hhmm(dep)} 起飛，"
                                   f"要提前到機場"})
    return changed


def _hhmm_of(value) -> int | None:
    """從 '2026-09-09T14:35' 或 '14:35' 拿到分鐘數。"""
    text = str(value or "")
    if "T" in text:
        text = text.split("T", 1)[1]
    if " " in text and ":" in text:
        text = text.split(" ")[-1]
    if ":" not in text:
        return None
    minutes = itinerary._to_min(text[:5], -1)
    return minutes if minutes >= 0 else None


def generate(trip_id: str, *, preferences: str = "", places_per_day: int | None = None,
             overwrite: bool = False, pace: str = itinerary.DEFAULT_PACE,
             search_budget: int = SEARCH_BUDGET, fill_meals: bool = True) -> dict:
    """把空的天數排滿 —— 先決定整趟的形狀，再決定每一天去哪。

    **預設只填空的那幾天。** 已經有東西的那天不動 —— 使用者手排過的東西被一鍵蓋掉，
    是這種功能最快失去信任的方式。要重排就明確傳 `overwrite=True`。

    `places_per_day` 現在預設是 None，意思是**由時間反推**。傳一個數字進來仍然
    有效（使用者說「每天就三個點」是題目，不是可以被演算法推翻的假設），但它不再
    是預設值 —— 預設值是「這一天扣掉車程與吃飯之後裝得下幾個」。
    """
    if not maps_client.configured():
        raise GenerateError("還沒設定 COMPOSIO_API_KEY，查不到地點。")

    trip = trips.get(trip_id)
    if trip is None:
        raise GenerateError("找不到這趟旅程。")
    pace = pace if pace in itinerary.PACE else itinerary.DEFAULT_PACE

    itinerary.ensure_days(trip_id)
    plan = itinerary.plan(trip_id)
    if not plan["days"]:
        raise GenerateError("這趟旅程還沒有日期，排不出天數。")

    # 從這裡開始每一步都要講出來。理由在 itinerary.progress_begin 的註解裡：
    # 一個卡住的請求跟一個正在做事的請求，轉圈圈長得一模一樣。
    itinerary.progress_begin(trip_id, current="正在想這趟該去哪幾個區域")
    try:
        return _generate(trip_id, plan, trip, pace=pace, preferences=preferences,
                         places_per_day=places_per_day, overwrite=overwrite,
                         search_budget=search_budget, fill_meals=fill_meals)
    except GenerateError as exc:
        itinerary.progress_finish(trip_id, error=str(exc))
        raise
    except Exception as exc:                     # noqa: BLE001 - 要留下死因
        itinerary.progress_finish(trip_id, error=f"沒有預期到的錯誤：{exc}")
        raise


def _generate(trip_id: str, plan: dict, trip: dict, *, pace: str, preferences: str,
              places_per_day: int | None, overwrite: bool, search_budget: int,
              fill_meals: bool = True) -> dict:

    # 抵達日／回程日的時間窗先照班機時刻收窄，再算預算 —— 順序反過來的話，
    # 排程會先照 09:00–21:00 排滿，然後才發現那天有一半在機場。
    window_notes = []
    for change in _flight_windows(trip, plan["days"][:MAX_DAYS]):
        itinerary.update_day(trip_id, change["day_index"],
                             **{k: v for k, v in change.items()
                                if k in ("window_start", "window_end")})
        window_notes.append(change)
    if window_notes:
        plan = itinerary.plan(trip_id)

    day_rows = plan["days"][:MAX_DAYS]
    targets = day_rows if overwrite else [d for d in day_rows
                                          if not d["items"] and not d["overflow"]]
    if not targets:
        # 沒事做也要收尾。少了這一行，那一列會一直停在 running，前端就會一直
        # 轉圈圈到過期（三分鐘）—— 而它其實一秒鐘就結束了。
        itinerary.progress_finish(trip_id, note="沒有空的天數，什麼都沒排")
        return {"generated": False, "reason": "每一天都已經有安排了。要重排請選「覆蓋」。",
                "plan": plan}

    base = _base_point(trip, plan)
    if base is None:
        raise GenerateError(
            "算不出這趟的基地位置（沒有住宿、城市座標也查不到），"
            "沒有基地就算不出車程 —— 先在行程裡加一個有座標的點或選好住宿。")

    base_by_day, transfer_days = _base_points_by_day(trip, plan, base)
    distinct_base_names: list[str] = []
    for d in day_rows:
        b = base_by_day.get(d["day_index"], base)
        bname = b.get("name") or ""
        if bname and bname not in distinct_base_names:
            distinct_base_names.append(bname)
    is_multi_base = len(distinct_base_names) >= 2

    calls = _Budget(search_budget)

    # ---- 第一段：整趟的形狀 ----
    shape = _llm_json(
        _SYSTEM_AREAS,
        _areas_brief(trip, day_rows, preferences, pace,
                     multi_bases=distinct_base_names if is_multi_base else None),
    )
    districts = [d for d in (shape.get("districts") or []) if d.get("name")]
    proposed = [e for e in (shape.get("excursions") or []) if e.get("name")]
    excursions, area_missing = ([], [])
    if proposed:
        names = "、".join(str(e.get("name")) for e in proposed[:MAX_AREA_HUBS])
        itinerary.progress_set(
            trip_id, phase="areas", bump=1,
            current=f"正在查這幾個地方的實際車程：{names}")
        calls.spend(len(proposed[:MAX_AREA_HUBS]))
        excursions, area_missing = _verify_areas(
            proposed[:MAX_AREA_HUBS], base, trip_id, calls)
        # 這是整輪第一批真的搜尋。壞了的話在這裡就攔下來，
        # 而不是等它把每一天都跑過一遍才發現一個點都沒排進去。
        _abort_if_searches_broken(calls)

    allocation = itinerary_areas.allocate(
        day_rows, districts, excursions, pace=pace,
        arrival_index=day_rows[0]["day_index"] if len(day_rows) > 1 else None,
        departure_index=day_rows[-1]["day_index"] if len(day_rows) > 1 else None,
        arrival_cost_min=0 if any(c.get("window_start") for c in window_notes)
        else itinerary_areas.AIRPORT_DAY_COST_MIN,
        departure_cost_min=0 if any(c.get("window_end") for c in window_notes)
        else itinerary_areas.AIRPORT_DAY_COST_MIN,
        base_by_day=base_by_day if is_multi_base else None,
        transfer_days=transfer_days if transfer_days else None)

    wanted = {d["day_index"] for d in targets}
    plans = [p for p in allocation["days"] if p["day_index"] in wanted]

    # 到這裡才算得出總量：要排幾個點取決於分區與車程，而那是上一段的產出。
    # 一步 = 一次模型呼叫或一次地點查詢或排一天。**估的，而且會被超過**
    # （補漏那一輪），所以百分比停在 99 而不是衝過去（見 itinerary.progress）。
    steps = 2 + len(plans) + sum(
        (p["budget"]["suggested_stops"] + len(p["budget"]["meals"])) for p in plans
    ) + len(day_rows)
    itinerary.progress_set(trip_id, phase="places", total=steps,
                           current=f"排 {len(plans)} 天，已經知道每天要去哪一區")
    for entry in plans:
        if places_per_day:
            entry["budget"]["suggested_stops"] = max(
                1, min(int(places_per_day), itinerary.MAX_STOPS_PER_DAY))
        itinerary.set_area(trip_id, entry["day_index"], entry["area"], pace=pace)
        # 起點錨：沒有住宿的時候用基地，但**名字要講出它是暫定的**。
        # 一個寫著「京都市中心」的起點，跟一個寫著飯店名字的起點，使用者要分得出來 ——
        # 前者的車程會在他訂了住宿之後全部變一次。
        day_row = next((d for d in day_rows if d["day_index"] == entry["day_index"]), None)
        day_base = base_by_day.get(entry["day_index"], base)
        if day_row and not day_row.get("anchor"):
            itinerary.set_anchor(
                trip_id, entry["day_index"],
                kind="city" if day_base["source"] != "stay" else "stay",
                name=(day_base["name"] if day_base["source"] == "stay"
                      else f"{day_base['name']}（暫定，還沒選住宿）"),
                lat=day_base["lat"], lon=day_base["lon"])

    # ---- 第二段：每一天挑地方 ----
    #
    # 分批送，不是一次送十五天。實測模型在一次要產出七十個地點時會開始重複、
    # 開始把類別當店名。分批的代價是多幾次 LLM 呼叫（便宜），換來的是每一批
    # 都看得到「前面已經排過什麼」（不重複）。
    added, missing, themes = [], list(area_missing), []
    placed: dict[int, int] = {}
    used_names = [i["name"] for d in day_rows for i in d["items"]]
    target_days = {d["day_index"] for d in targets}
    # Prompt 裡的名字只能勸模型不要重複，真正的守門要用 Google place_id。
    # 覆蓋模式下，目標日裡尚未清掉的舊資料不能算「已使用」，否則前面的新行程
    # 會被後面尚待重排的舊行程擋住；釘選項目則永遠要保留在去重集合裡。
    seen_place_ids: set[str] = set()
    seen_names: set[str] = set()
    for existing_day in day_rows:
        for item in existing_day["items"] + existing_day["overflow"]:
            if overwrite and existing_day["day_index"] in target_days and not item.get("locked"):
                continue
            if item.get("place_id"):
                seen_place_ids.add(item["place_id"])
            if item.get("name"):
                seen_names.add(item["name"].strip().casefold())
    stopped_at = None
    for start in range(0, len(plans), DAYS_PER_CALL):
        batch = plans[start:start + DAYS_PER_CALL]
        if calls.exhausted:
            stopped_at = batch[0]["day_index"]
            break
        where = "、".join((e["area"].get("name") or "") for e in batch)
        itinerary.progress_set(
            trip_id, phase="places", bump=1, day_index=batch[0]["day_index"],
            current=f"第 {batch[0]['day_index']} 天・{where}：AI 正在挑地方")
        proposal = _llm_json(_SYSTEM_PLACES,
                             _places_brief(trip, batch, preferences, used_names))
        returned = list(proposal.get("days") or [])
        by_day = {}
        for entry in returned:
            try:
                by_day[int(entry.get("day"))] = entry
            except (TypeError, ValueError):
                continue
        # 一批只有一天的時候，模型把 day 寫成 1 也不影響對號 —— 答案只有一個。
        # 這不是寬容，是這個批次大小換來的確定性（見 DAYS_PER_CALL 的註解）。
        if len(batch) == 1 and returned and batch[0]["day_index"] not in by_day:
            by_day[batch[0]["day_index"]] = returned[0]
        for entry in batch:
            day_index = entry["day_index"]
            proposal_day = by_day.get(day_index)
            if entry.get("area", {}).get("name"):
                themes.append({"day": day_index, "area": entry["area"]["name"],
                               "kind": entry["kind"],
                               "theme": (proposal_day or {}).get("theme"),
                               "budget": entry["budget"]})
            if not proposal_day:
                missing.append({"day": day_index,
                                "name": entry["area"].get("name") or "這一天",
                                "reason": "模型沒有回這一天"})
                continue
            if overwrite:
                _clear_day(trip_id, day_index)
            # 景點 + 餐 + 一格寬容。**這裡曾經是 `suggested_stops + 1`，而那讓
            # 每一天少掉兩個景點** —— suggested_stops 已經是「扣掉吃飯之後」的
            # 景點數，再讓餐廳去佔那幾格就等於把吃飯的時間扣了兩次，
            # 於是十二小時的一天排出三個點、空著四個小時。
            limit = entry["budget"]["suggested_stops"] + 1
            wanted_meals = {m["slot"] for m in entry["budget"]["meals"]}
            picked = list((proposal_day.get("places") or [])[:limit])
            # `meals` 是模型自己的一個鍵，這裡才把它併回同一串 —— 對排程器來說
            # 一頓飯就是一個 kind=food、帶餐期的點，沒有第二種處理方式。
            for meal in (proposal_day.get("meals") or []):
                slot = str(meal.get("slot") or "").strip()
                if slot in wanted_meals:
                    picked.append({**meal, "kind": "food", "meal_slot": slot})
                    wanted_meals.discard(slot)
            for spot in picked:
                if calls.exhausted:
                    stopped_at = stopped_at or day_index
                    break
                asked = str(spot.get("name") or spot.get("query") or "").strip()
                itinerary.progress_set(
                    trip_id, bump=1, day_index=day_index,
                    current=f"第 {day_index} 天・{entry['area'].get('name') or ''}："
                            f"正在向 Google 查「{asked}」的座標與營業時間")
                outcome = _add_one(
                    trip_id, day_index, spot, calls,
                    reference=_day_reference(entry, base_by_day.get(day_index, base)),
                    seen_place_ids=seen_place_ids, seen_names=seen_names)
                _abort_if_searches_broken(calls)
                if outcome.get("added"):
                    added.append(outcome["added"])
                    used_names.append(outcome["added"]["name"])
                    placed[day_index] = placed.get(day_index, 0) + 1
                elif outcome.get("missing"):
                    missing.append({"day": day_index, **outcome["missing"]})

        # 少排的那幾天補一次。模型不會說它少給了，而少給的後果在畫面上長得跟
        # 「這一區真的沒那麼多東西」一模一樣。
        for entry in _repair_short_days(
                trip_id, batch, placed, used_names, trip, preferences, calls,
                day_index=batch[0]["day_index"],
                references={e["day_index"]: _day_reference(e, base_by_day.get(e["day_index"], base)) for e in batch},
                seen_place_ids=seen_place_ids, seen_names=seen_names):
            if entry.get("added"):
                added.append(entry["added"])
                used_names.append(entry["added"]["name"])
            elif entry.get("missing"):
                missing.append(entry["missing"])

    itinerary.progress_set(trip_id, phase="schedule",
                           current="地點都找到了，正在算順序、路線與時間")
    schedule_note = None
    itinerary.schedule_all(trip_id, on_day=lambda index, position, total: (
        itinerary.progress_set(
            trip_id, bump=1, day_index=index,
            current=f"正在排第 {index} 天的順序與路線（{position}/{total}）")))
    # ---- 沒有著落的那幾餐，用搜尋補（不再問模型）----
    #
    # 實測（京都 15 天真跑）：模型平均只給 1.6 家餐廳，**六天缺一餐**。
    # 再問模型一次是上一版的做法，而它會編出不存在的店；
    # 現在有一條嚴格比較好的路 —— `itinerary_meals` 用算出來的字串搜尋一次，
    # 候選就是搜尋結果本身，一家一次查詢、而且不可能查無。
    #
    # 自動選排第一名的那一家。使用者仍然可以按「🍜 找餐廳」看完整的候選再換 ——
    # 這裡要的是「行程交出去的時候是完整的」，不是「替他做最後的決定」。
    meals_added, meals_failed = [], []
    if fill_meals and not calls.exhausted:
        meals_added, meals_failed = _autofill_meals(trip_id, calls, preferences)

    # ---- 景點在地資訊補強：Google 搜尋 + crawl4ai 抓頁 + LLM 摘要 ----
    #
    # 只補 sight/activity —— 使用者的原話是「景點」，不是這一輪排進去的每一個
    # 點。開關、SERPAPI_API_KEY、crawl4ai 有沒有裝，`web_enrich.enabled()`
    # 一次檢查完，任何一個沒滿足就完全不會發生任何呼叫。
    enrich_stats = {"attempted": 0, "enriched": 0, "stopped_early": False}
    to_enrich = [a for a in added
                if a.get("kind") in ("sight", "activity") and a.get("place_id")]
    if to_enrich and web_enrich.enabled():
        city_hint = trip.get("city_name") or trip.get("city_code") or trip.get("destination") or ""
        streak = _EnrichStreak(settings.web_enrich_fail_streak_max())
        itinerary.progress_set(trip_id, phase="enrich", total=len(to_enrich),
                               current=f"正在補充 {len(to_enrich)} 個景點的在地資訊")
        for i, a in enumerate(to_enrich, start=1):
            if streak.broken:
                enrich_stats["stopped_early"] = True
                break
            itinerary.progress_set(
                trip_id, bump=1,
                current=f"正在補充在地資訊（{i}/{len(to_enrich)}）：{a['name']}")
            enrich_stats["attempted"] += 1
            result = web_enrich.enrich_item(
                a["place_id"], a["name"], a.get("address"), city_hint,
                llm_json=_llm_json)
            if result:
                itinerary.set_web_tips(a["item_id"], result["tips"], result["sources"])
                enrich_stats["enriched"] += 1
                streak.record_ok()
            else:
                streak.record_fail()

    result_plan = itinerary.plan(trip_id)
    note = (f"排好 {len(added)} 個地方"
            + (f"、補了 {len(meals_added)} 家餐廳" if meals_added else "")
            + f"，用了 {calls.spent} 次地點查詢"
            + (f"（其中 {calls.empty} 次回空）" if calls.empty else "")
            + (f"、在地資訊補了 {enrich_stats['enriched']} 個後中斷"
               "（SerpApi 連續失敗）" if enrich_stats["stopped_early"] else
               f"、補了 {enrich_stats['enriched']} 個景點的在地資訊"
               if enrich_stats["enriched"] else ""))
    # **一個地方都沒排進去 = 失敗。** 舊版在這裡照樣寫 status=done、error 空白，
    # 於是「排好 0 個地方」跟「排好 98 個地方」在畫面上是同一種綠色 ——
    # 使用者要自己去讀那個數字，才知道剛才那三分鐘什麼都沒發生。
    # 連續回空的那條路（`_abort_if_searches_broken`）攔得住搜尋層整個掛掉，
    # 攔不住「零星地失敗、加起來全滅」；這一句是最後一道。
    failed_reason = None
    if not added and not meals_added:
        if calls.errors:
            detail = f"（{calls.last_error}）" if calls.last_error else ""
            why = f"送了 {calls.spent} 次地點查詢，其中 {calls.errors} 次 Google Maps 回報錯誤{detail}"
            hint = "先看「地圖狀態」（/api/maps/status）與 Composio 的 google_maps 連線帳號或 Google Cloud 配額。"
        elif calls.empty:
            why = f"送了 {calls.spent} 次地點查詢，其中 {calls.empty} 次回空"
            hint = ("搜尋層很可能是壞的 —— 先看「地圖狀態」與 Composio 連線帳號。"
                    if calls.empty > calls.spent // 2
                    else "每一個被排除的理由在下面的 missing 裡。")
        else:
            why = f"送了 {calls.spent} 次地點查詢，有結果但每一個都被排除"
            hint = "每一個被排除的理由在下面的 missing 裡。"
        failed_reason = f"這一輪 {len(targets)} 天一個地方都沒排進去（{why}）。{hint}"
    # 標成 failed **但照樣回完整的結果**。丟 GenerateError 會變成 400，
    # 而那會把 `missing` 一起丟掉 —— 使用者最需要的正好是那一串理由。
    # 要的是「這次沒成」講得夠大聲，不是把證據一起收走。
    itinerary.progress_finish(trip_id, error=failed_reason, note=note)
    return {
        "generated": True,
        # 一個地方都沒排進去的時候，這兩個欄位是畫面唯一分得出「這次沒成」的依據。
        "failed": failed_reason is not None,
        "failed_reason": failed_reason,
        "added": added,
        "missing": missing,
        # 名字對不上但仍排進去的那些。畫面一定要講 —— 見 _add_one 的註解。
        "resolved": [a for a in added if a.get("resolved_as")],
        "themes": themes,
        # 整趟的形狀，以及**被排除的每一個地方與理由**。使用者說「我想去天橋立」
        # 而它不在行程上時，這裡就是他要看的東西。
        "shape": {
            "base": base,
            "areas": allocation["days"] and [
                {"day": p["day_index"], "name": p["area"].get("name"),
                 "kind": p["kind"], "one_way_min": p["area"].get("one_way_min"),
                 "basis": p["area"].get("basis")}
                for p in allocation["days"]],
            "skipped": allocation["skipped"],
            "notes": allocation["notes"] + [
                f"第 {c['day_index']} 天的時間窗照班機調整了（{c['why']}）"
                for c in window_notes],
            "pace": pace,
        },
        "budget_used": calls.spent,
        # 送出去而什麼都沒拿回來的次數。跟 budget_used 分開 —— 前者是帳單，
        # 後者是收穫，而它們一樣高的時候代表的是壞掉，不是冷門。
        "search_empty": calls.empty,
        "search_errors": calls.errors,
        "meals_added": meals_added,
        # 補不上的那幾餐要講出來 —— 使用者可以按「🍜 找餐廳」自己挑，
        # 前提是他知道還缺。
        "meals_failed": meals_failed,
        "stopped_at": stopped_at,
        "plan": result_plan,
        "model": agent.model_name(),
    }


def _day_reference(entry: dict, base: dict | None) -> dict | None:
    """這一天的落點：出遠門的日子是那一區的樞紐，市區的日子是基地。"""
    hub = (entry.get("area") or {}).get("hub") or {}
    if hub.get("lat") is not None:
        return {"name": (entry.get("area") or {}).get("name") or hub.get("name"),
                "lat": hub["lat"], "lon": hub["lon"]}
    return base


def _repair_short_days(trip_id: str, batch: list[dict], placed: dict[int, int],
                       used_names: list[str], trip: dict, preferences: str,
                       calls: "_Budget", day_index: int | None = None,
                       references: dict | None = None,
                       seen_place_ids: set[str] | None = None,
                       seen_names: set[str] | None = None) -> list[dict]:
    """把這一批裡明顯少排的幾天補到該有的數量。回傳跟 `_add_one` 一樣的結果串。"""
    short = []
    for entry in batch:
        want = entry["budget"]["suggested_stops"] + len(entry["budget"]["meals"])
        gap = want - placed.get(entry["day_index"], 0)
        if gap >= REPAIR_MIN_SHORT:
            short.append((entry, gap))
    if not short or calls.exhausted:
        return []

    lines = ["下面這幾天你上一輪給得不夠，請**只回這幾天**，補足差額。",
             "不要重複已經排過的地方（清單在最後面）。", ""]
    for entry, gap in short:
        area = entry["area"].get("name") or ""
        lines.append(f"第 {entry['day_index']} 天（{area}）：還缺 {gap} 個，"
                     f"現地還有時間，請給具體地名。")
    if used_names:
        lines += ["", "已經排過、不要重複的：" + "、".join(used_names[-60:])]
    if preferences.strip():
        lines += ["", f"使用者的偏好：{preferences.strip()}"]

    itinerary.progress_set(
        trip_id, day_index=day_index,
        current=f"第 {short[0][0]['day_index']} 天還少 {short[0][1]} 個點，正在補")
    try:
        proposal = _llm_json(_SYSTEM_PLACES, "\n".join(lines))
    except GenerateError:
        return []

    out = []
    references = references or {}
    wanted = {entry["day_index"]: gap for entry, gap in short}
    for day_entry in (proposal.get("days") or []):
        try:
            day_index = int(day_entry.get("day"))
        except (TypeError, ValueError):
            continue
        if day_index not in wanted:
            continue
        spots = list(day_entry.get("places") or [])
        for meal in (day_entry.get("meals") or []):
            slot = str(meal.get("slot") or "").strip()
            if slot in itinerary.MEAL_SLOT_KEYS:
                spots.append({**meal, "kind": "food", "meal_slot": slot})
        for spot in spots[:wanted[day_index]]:
            if calls.exhausted:
                return out
            outcome = _add_one(
                trip_id, day_index, spot, calls,
                reference=references.get(day_index),
                seen_place_ids=seen_place_ids, seen_names=seen_names)
            _abort_if_searches_broken(calls)
            if outcome.get("missing"):
                outcome["missing"] = {"day": day_index, **outcome["missing"]}
            out.append(outcome)
    return out


class _Budget:
    """一次規劃最多送幾個計費搜尋。

    存在的理由很實際：十五天 × 五個點 = 七十五次搜尋，而使用者按下按鈕之前
    看不到這個數字。額度用完就停下來並**說清楚停在哪一天**（設計文件第 11 節：
    降級不 500、不偷偷用估算值填），而已經寫進 DB 的那幾天留著 —— 行程是文件，
    中斷不會讓做完的部分消失。

    `spent` 是**帳單**：送出去就算，回空的那些一樣被計費，少算它們等於讓花費頁
    說謊。`empty` 是**收穫**：送出去而什麼都沒拿回來的次數。兩個分開記，
    「跑了三分鐘、花了 150 次、排到 0 個」這件事才有辦法在事後被看出來 ——
    只有一個總數的時候，它跟「一切正常」長得一模一樣。
    """

    def __init__(self, limit: int):
        self.limit = max(1, int(limit))
        self.spent = 0
        self.empty = 0        # 送出去、也被計費，但回來一個結果都沒有
        self.streak = 0       # 連續回空幾次 —— 這是「搜尋層壞了」的訊號
        self.errors = 0       # Google Maps / Composio 直接回錯誤的次數
        self.error_streak = 0
        self.last_error = ""
        self.fatal_error = ""

    def spend(self, n: int = 1) -> None:
        self.spent += n

    def record_hit(self) -> None:
        self.streak = 0
        self.error_streak = 0

    def record_empty(self) -> None:
        self.empty += 1
        self.streak += 1
        self.error_streak = 0

    def record_error(self, message: str, *, fatal: bool = False) -> None:
        self.errors += 1
        self.error_streak += 1
        self.last_error = str(message or "").strip()
        lowered = self.last_error.lower()
        if fatal or any(token in lowered for token in _FATAL_MAPS_TOKENS):
            self.fatal_error = self.last_error

    @property
    def exhausted(self) -> bool:
        return self.spent >= self.limit

    @property
    def searches_broken(self) -> bool:
        return (bool(self.fatal_error)
                or self.error_streak >= ERROR_STREAK_MAX
                or self.streak >= EMPTY_STREAK_MAX)


class _EnrichStreak:
    """景點在地資訊補強的連續失敗計數器。

    跟 `_Budget` 分開算，不是共用同一個 —— 補強是額外加值，不是排行程的必要
    步驟。如果混在同一個 streak 裡，SerpApi 額度用完會被誤判成「Google Places
    搜尋層壞了」，反而擋掉還排得出來的景點。
    """

    def __init__(self, limit: int):
        self.limit = max(1, int(limit))
        self.streak = 0

    def record_ok(self) -> None:
        self.streak = 0

    def record_fail(self) -> None:
        self.streak += 1

    @property
    def broken(self) -> bool:
        return self.streak >= self.limit


def _too_far(hit: dict, reference: dict | None) -> str | None:
    if not reference or reference.get("lat") is None or hit.get("lat") is None:
        return None
    metres = cities.distance_m(reference["lat"], reference["lon"],
                               hit["lat"], hit["lon"])
    if metres <= MAX_DAY_RADIUS_M:
        return None
    return (f"Google 查到的「{hit['name']}」在 {metres / 1000:.0f} 公里外"
            f"（離{reference.get('name') or '這天的落點'}），不是這一天走得到的地方")


def _add_one(trip_id: str, day_index: int, spot: dict, calls: _Budget,
             reference: dict | None = None, *,
             seen_place_ids: set[str] | None = None,
             seen_names: set[str] | None = None) -> dict:
    """一個提案 → 一次搜尋 → 一個行程項目。"""
    name = str(spot.get("name") or "").strip()
    query = str(spot.get("query") or name).strip()
    if not query:
        return {}
    calls.spend()
    bias = (
        {"lat": reference["lat"], "lon": reference["lon"], "radius_m": 25000}
        if reference and reference.get("lat") is not None and reference.get("lon") is not None
        else None
    )
    try:
        found = maps_places.search(
            query, limit=1, expected_name=name, bias=bias, trip_id=trip_id)
    except (maps_client.MapsError, maps_client.MapsUnconfigured) as exc:
        calls.record_error(str(exc), fatal=isinstance(exc, maps_client.MapsUnconfigured))
        return {"missing": {"name": name or query, "reason": f"搜尋失敗：{exc}"}}
    hit = (found.get("places") or [None])[0]
    if hit is None:
        calls.record_empty()
        return {"missing": {"name": name or query, "reason": "Google 查無這個地方"}}
    calls.record_hit()
    # Google 回了一塊行政區而不是一個地方 —— 問「馬尼拉堡」回「馬尼拉」。
    # 排進去會變成「09:00–11:00 馬尼拉」，看起來像景點但不是。
    if not hit.get("place_like", True):
        return {"missing": {"name": name or query,
                            "reason": f"Google 回的是行政區「{hit['name']}」，"
                                      "不是一個可以去的地點"}}

    # 名字對不起來時 **不丟掉，但要講出來**。
    #
    # 靠名字判斷「是不是同一個地方」在跨語言時根本做不到：「Intramuros」跟
    # 「古城區」零重疊卻是同一個地方。第一版用 substring 當守門員，結果
    # 馬尼拉 9 個地點死了 8 個 —— 而其中 6 個其實都查對了。
    #
    # 所以改成 google-maps skill 第 15 條的做法（recovered_endpoint）：
    # 照排，但把「你要的是 X、實際查到的是 Y」講出來，讓使用者有機會說
    # 「我要的是另一個」。不講的話，幫上忙的修正和答非所問長得一模一樣。
    # 跑到別的縣去了。用那一天的落點當基準：出遠門的日子是那一區的樞紐，
    # 市區的日子是基地。查得到座標才判斷 —— 沒有基準就不擋（不猜）。
    far = _too_far(hit, reference)
    if far:
        return {"missing": {"name": hit["name"], "reason": far}}

    # 同一天不准出現同一個地方兩次。這在補漏的那一輪（`_repair_short_days`）
    # 幾乎一定會發生 —— 模型被要求「再給兩個」時，最省力的答案就是再給一次剛才
    # 那兩個。而重複的那一筆看起來完全正常：它有座標、有營業時間、排得進去。
    if _already_on_day(trip_id, day_index, hit):
        return {"missing": {"name": hit["name"], "reason": "這一天已經有這個地方了"}}
    normalized_name = str(hit.get("name") or "").strip().casefold()
    if ((hit.get("place_id") and seen_place_ids is not None
         and hit["place_id"] in seen_place_ids)
            or (normalized_name and seen_names is not None
                and normalized_name in seen_names)):
        return {"missing": {"name": hit["name"], "reason": "這趟旅程已經排過這個地方了"}}

    resolved_as = hit["name"] if (name and found.get("expected_name_found") is False) else None
    kind = str(spot.get("kind") or "sight")
    meal_slot = spot.get("meal_slot")
    meal_slot = meal_slot if meal_slot in itinerary.MEAL_SLOT_KEYS else None
    if meal_slot:
        kind = "food"
    # OSM 餐廳提案必須真的屬於餐飲類別，避免把同名公司／政府機關排成午餐或晚餐。
    if kind == "food" and hit.get("source") == "osm":
        hit_types = {str(t).lower() for t in (hit.get("types") or [])}
        if not (hit_types & {"restaurant", "food", "cafe", "bakery", "bar"}):
            return {"missing": {"name": hit["name"],
                                "reason": f"OSM 查到的「{hit['name']}」不是餐飲店家"}}
    created = itinerary.add_item(
        trip_id, hit["name"], day_index=day_index, kind=kind,
        dwell_min=spot.get("dwell_min"), meal_slot=meal_slot,
        lat=hit.get("lat"), lon=hit.get("lon"), address=hit.get("address"),
        place_id=hit.get("place_id"), hours_json=hit.get("hours_json"),
        # note 前面掛上來源。模型的推薦理由跟 Google 的資料混在一起，
        # 使用者會以為兩者都查證過。
        note=(f"AI 建議：{spot['why'].strip()}" if spot.get("why") else None),
        source="llm", place_payload=hit,
    )
    if hit.get("place_id") and seen_place_ids is not None:
        seen_place_ids.add(hit["place_id"])
    if normalized_name and seen_names is not None:
        seen_names.add(normalized_name)
    # item_id/place_id/address 讓後面的景點在地資訊補強知道要補強哪一列、
    # 用什麼查詢字串 —— 不然那一段又得靠 name 重查一次。
    return {"added": {"day": day_index, "name": hit["name"], "kind": kind,
                      "meal_slot": meal_slot, "asked_for": name or None,
                      "resolved_as": resolved_as,
                      "item_id": created.get("id") if created else None,
                      "place_id": hit.get("place_id"),
                      "address": hit.get("address")}}


def _already_on_day(trip_id: str, day_index: int, hit: dict) -> bool:
    """這一天已經有這個地方了嗎。place_id 優先，沒有就比名字。"""
    day = next((d for d in itinerary.plan(trip_id)["days"]
                if d["day_index"] == day_index), None)
    if not day:
        return False
    for item in day["items"] + day["overflow"]:
        if hit.get("place_id") and item.get("place_id") == hit["place_id"]:
            return True
        if item["name"] == hit.get("name"):
            return True
    return False


def _clear_day(trip_id: str, day_index: int) -> None:
    """重排一天之前先清空 —— 但**釘住的留著**。釘住的意思就是不准移走。"""
    plan_day = next((d for d in itinerary.plan(trip_id)["days"]
                     if d["day_index"] == day_index), None)
    if not plan_day:
        return
    for item in plan_day["items"] + plan_day["overflow"]:
        if not item.get("locked"):
            itinerary.delete_item(item["id"])


# ---------- 只補餐廳 ----------
#
# 使用者的話：「沒有幫我找吃飯的選項」。而他看的那一份行程是新演算法之前排的 ——
# 23 個點裡只有兩個是餐廳，而且沒有標餐期，所以排程連「這一餐已經有著落了」都
# 判斷不出來。
#
# 叫他整趟重排（`overwrite=True`）可以解決，但那會**丟掉他已經排好的東西**，
# 而且要花上百次地點查詢。他要的不是一份新行程，是那份行程裡的餐廳。
#
# 所以這是一個獨立的、便宜的動作：**只看缺哪幾餐，只補那幾餐，其他一個都不動。**
# 一天最多兩次搜尋，而且只發生在那一天真的缺餐的時候。

def _autofill_meals(trip_id: str, calls: "_Budget", preferences: str) -> list[dict]:
    """把剩下沒有著落的餐用搜尋補齊，每一家選排第一名的。

    **沒有模型參與**，所以不可能補進一家不存在的店。一餐一次搜尋，
    而且只發生在那一天真的缺餐的時候。
    """
    try:
        from . import itinerary_meals
    except ImportError:
        import itinerary_meals

    gaps = meal_gaps(trip_id)
    if not gaps:
        return [], []
    itinerary.progress_set(
        trip_id, phase="places",
        current=f"還有 {sum(len(g['missing']) for g in gaps)} 餐沒有著落，正在找餐廳")

    added, failed = [], []
    for gap in gaps:
        if calls.exhausted:
            break
        itinerary.progress_set(
            trip_id, day_index=gap["day_index"],
            current=f"第 {gap['day_index']} 天：正在找"
                    f"{'、'.join(m['label'] for m in gap['missing'])}")
        calls.spend(len(gap["missing"]))
        try:
            found = itinerary_meals.options(
                trip_id, day_index=gap["day_index"], limit=1,
                preferences=preferences)
        except Exception as exc:                       # noqa: BLE001
            # **不准靜靜跳過。** 這裡原本是 `except: continue`，而實測那一輪
            # 有兩天就是這樣消失的 —— 補完之後畫面上仍然缺兩餐，
            # 而沒有任何地方說得出為什麼（重跑一次同樣的查詢就成功了）。
            failed.append({"day": gap["day_index"], "reason": f"搜尋失敗：{exc}"})
            continue
        for meal in found.get("meals") or []:
            if not meal.get("candidates"):
                failed.append({"day": meal["day_index"], "slot": meal.get("slot"),
                               "reason": meal.get("note") or "附近沒有查到餐廳"})
                continue
            top = meal["candidates"][0]
            outcome = itinerary_meals.pick(trip_id, meal["day_index"],
                                           meal["slot"], top["place_id"])
            if outcome.get("error"):
                failed.append({"day": meal["day_index"], "slot": meal.get("slot"),
                               "reason": outcome["error"]})
                continue
            added.append({"day": meal["day_index"], "slot": meal["slot"],
                          "name": top["name"], "rating": top.get("rating")})

    # 最後再看一次。補完之後仍然缺的那幾餐要講出來，而且**理由可能跟一開始不一樣**
    # —— 實測：補進一家午餐之後，那天原本的晚餐被擠進 overflow，於是「缺晚餐」是
    # 這一步自己造成的。沒有這一輪回頭看，它會靜靜地消失。
    said = {(f["day"], f.get("slot")) for f in failed}
    for gap in meal_gaps(trip_id):
        for want in gap["missing"]:
            if (gap["day_index"], want["slot"]) in said:
                continue
            failed.append({"day": gap["day_index"], "slot": want["slot"],
                           "reason": "補完之後這一餐還是沒有著落 —— "
                                     "按「找餐廳」可以看候選自己挑"})
    return added, failed


# ---------- 這一天缺哪一餐 ----------
#
# 這裡曾經還有一個 `fill_meals()`：叫模型講一家店名，我們去 Google 查。
# **它被拿掉了**，因為同一件事現在有一條嚴格比較好的路（`itinerary_meals`）：
# 用算出來的字串搜尋一次，拿回四五家真的存在的店讓使用者挑。
#
# 差別不是「比較好用」，是**一整類失敗消失了** —— 模型會講出不存在的店，
# 而那在補餐廳這件事上特別貴：查無就少一餐，查到「像那家」的另一家更糟。
# 候選就是搜尋結果本身的話，這種錯不可能發生。
#
# 留下來的是 `meal_gaps()`：判斷「哪幾天缺哪一餐」跟去哪裡找是兩件事，
# 而前者兩邊都要用。

def meal_gaps(trip_id: str) -> list[dict]:
    """哪幾天缺哪一餐。

    判準跟排程器一致（`itinerary.meal_slots_in`）：**那一餐的時段要真的落在這一天
    的時間窗裡**才算缺 —— 一天排到 15:00 就結束的話，它不缺晚餐。

    已經有 `kind=food` 的項目蓋住那個時段就不算缺，即使它沒有標餐期 ——
    使用者自己排的「錦市場 11:00–13:00」就是他的午餐，不該再塞一家店給他。
    """
    plan = itinerary.plan(trip_id)
    if plan is None:
        return []
    gaps = []
    for day in plan["days"]:
        if not day["items"]:
            continue
        start = itinerary._to_min(day["window_start"], 9 * 60)
        end = itinerary._to_min(day["window_end"], 21 * 60)
        wanted = itinerary.meal_slots_in(start, end, day.get("pace"))
        missing = []
        for meal in wanted:
            covered = False
            for item in day["items"]:
                if item["kind"] != "food":
                    continue
                if item.get("meal_slot") == meal["slot"]:
                    covered = True
                    break
                # 沒標餐期的餐廳：看它的時間有沒有蓋住那個時段。
                if item["planned_start"] and item["planned_end"]:
                    a = itinerary._to_min(item["planned_start"], 0)
                    b = itinerary._to_min(item["planned_end"], 0)
                    if min(b, meal["end_min"]) - max(a, meal["start_min"]) >= \
                            itinerary.MEAL_COVER_MIN:
                        covered = True
                        break
            if not covered:
                missing.append({"slot": meal["slot"], "label": meal["label"]})
        if missing:
            gaps.append({
                "day_index": day["day_index"],
                "date": day["date"],
                "area": (day.get("area") or {}).get("name"),
                "stops": [i["name"] for i in day["items"] if i["kind"] != "food"],
                "missing": missing,
            })
    return gaps


# ---------- 單日重新生成（P0-7：含 Diff 與 API 成本預覽） ----------

def regenerate_day(
    trip_id: str,
    day_index: int,
    *,
    preferences: str = "",
    places_per_day: int | None = None,
    pace: str | None = None,
    fill_meals: bool = True,
    confirm: bool = False,
    search_budget: int = 30,
) -> dict:
    """Regenerate a single day, returning diff + API cost preview when confirm=False."""
    trip = trips.get(trip_id)
    if trip is None:
        raise GenerateError("找不到這趟旅程。")
    itinerary.ensure_days(trip_id)
    plan = itinerary.plan(trip_id)
    target_day = next((d for d in plan["days"] if d["day_index"] == int(day_index)), None)
    if target_day is None:
        raise GenerateError(f"沒有 Day {day_index}")

    preview = itinerary.diff_preview(trip_id, day_index=int(day_index))
    if not confirm:
        return {
            "confirm_required": True,
            "generated": False,
            "trip_id": trip_id,
            "day_index": int(day_index),
            "diff_preview": preview,
            "estimated_api_calls": preview.get("estimated_api_calls"),
            "estimated_cost_twd": preview.get("estimated_cost_twd"),
            "summary": preview.get("summary"),
        }

    if not maps_client.configured():
        raise GenerateError("還沒設定 COMPOSIO_API_KEY，查不到地點。")

    day_base = _base_point(trip, plan, day_index=int(day_index))
    if day_base is None:
        raise GenerateError("算不出這一天的基地位置，無法重排。")

    eff_pace = pace if pace in itinerary.PACE else (target_day.get("pace") or itinerary.DEFAULT_PACE)
    area = target_day.get("area") or {
        "name": day_base["name"].removesuffix("市中心"),
        "kind": "district",
        "one_way_min": 0,
        "source": "regenerate_day",
    }
    budget = itinerary.day_budget(
        target_day.get("window_start"),
        target_day.get("window_end"),
        one_way_min=area.get("one_way_min") or 0,
        pace=eff_pace,
    )
    if places_per_day:
        budget["suggested_stops"] = max(1, min(int(places_per_day), itinerary.MAX_STOPS_PER_DAY))

    entry = {
        "day_index": int(day_index),
        "date": target_day.get("date"),
        "weekday_zh": target_day.get("weekday_zh"),
        "kind": area.get("kind") or "district",
        "area": area,
        "budget": budget,
        "reasons": [],
    }

    used_names: list[str] = []
    seen_place_ids: set[str] = set()
    seen_names: set[str] = set()
    for d in plan["days"]:
        for item in d["items"] + d["overflow"]:
            if d["day_index"] == int(day_index) and not item.get("locked"):
                continue
            used_names.append(item["name"])
            if item.get("place_id"):
                seen_place_ids.add(item["place_id"])
            if item.get("name"):
                seen_names.add(item["name"].strip().casefold())

    calls = _Budget(search_budget)
    added, missing = [], []
    with itinerary_versions.checkpoint(trip_id, "agent_generate"):
        proposal = _llm_json(
            _SYSTEM_PLACES,
            _places_brief(trip, [entry], preferences, used_names),
        )
        returned = list(proposal.get("days") or [])
        by_day = {}
        for row in returned:
            try:
                by_day[int(row.get("day"))] = row
            except (TypeError, ValueError):
                continue
        if returned and int(day_index) not in by_day:
            by_day[int(day_index)] = returned[0]
        proposal_day = by_day.get(int(day_index))
        if not proposal_day:
            return {
                "generated": False,
                "trip_id": trip_id,
                "day_index": int(day_index),
                "error": "模型沒有回傳這一天的建議，原有行程已保留。",
                "plan": itinerary.plan(trip_id),
            }

        _clear_day(trip_id, int(day_index))
        if pace and pace in itinerary.PACE:
            itinerary.update_day(trip_id, int(day_index), pace=pace)
        if not target_day.get("anchor"):
            itinerary.set_anchor(
                trip_id, int(day_index),
                kind="city" if day_base["source"] != "stay" else "stay",
                name=(day_base["name"] if day_base["source"] == "stay"
                      else f"{day_base['name']}（暫定，還沒選住宿）"),
                lat=day_base["lat"], lon=day_base["lon"],
            )

        limit = budget["suggested_stops"] + 1
        wanted_meals = {m["slot"] for m in budget["meals"]}
        picked = list((proposal_day.get("places") or [])[:limit])
        for meal in (proposal_day.get("meals") or []):
            slot = str(meal.get("slot") or "").strip()
            if slot in wanted_meals:
                picked.append({**meal, "kind": "food", "meal_slot": slot})
                wanted_meals.discard(slot)

        reference = _day_reference(entry, day_base)
        for spot in picked:
            if calls.exhausted:
                break
            outcome = _add_one(
                trip_id, int(day_index), spot, calls,
                reference=reference,
                seen_place_ids=seen_place_ids,
                seen_names=seen_names,
            )
            _abort_if_searches_broken(calls)
            if outcome.get("added"):
                added.append(outcome["added"])
            elif outcome.get("missing"):
                missing.append({"day": int(day_index), **outcome["missing"]})

        itinerary.schedule_day(trip_id, int(day_index), optimise=True)

        if fill_meals and not calls.exhausted:
            try:
                from . import itinerary_meals
            except ImportError:
                import itinerary_meals
            day_gaps = [g for g in meal_gaps(trip_id) if g["day_index"] == int(day_index)]
            if day_gaps:
                calls.spend(len(day_gaps[0]["missing"]))
                found = itinerary_meals.options(
                    trip_id, day_index=int(day_index), limit=1, preferences=preferences,
                )
                for meal in found.get("meals") or []:
                    if meal.get("candidates"):
                        top = meal["candidates"][0]
                        itinerary_meals.pick(trip_id, int(day_index), meal["slot"], top["place_id"])

    return {
        "generated": True,
        "trip_id": trip_id,
        "day_index": int(day_index),
        "added": added,
        "missing": missing,
        "diff_preview": preview,
        "budget_used": calls.spent,
        "search_empty": calls.empty,
        "search_errors": calls.errors,
        "plan": itinerary.plan(trip_id),
    }
