"""HTTP surface for 當地行程。

跟 routes_plan / routes_trip 同一個判斷：一個 router，不是在 api.py 再加幾百行。

端點分兩組，形狀不一樣是故意的：
  /api/trips/{trip_id}/itinerary/...   整趟或整天的操作（讀、重排、改時間窗）
  /api/trips/itinerary/items/{id}      單一項目的操作（改、移、刪）

第二組不帶 trip_id，跟既有的 `/api/trips/checklist/{item_id}` 一致 —— 前端手上有
item id 的時候就已經知道它屬於哪一趟了，再要求它傳一次只是多一個對不起來的機會。
"""

from __future__ import annotations

import json
import threading
from typing import Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

try:
    from . import (
        cities, database, itinerary, itinerary_agent, itinerary_meals,
        itinerary_models, itinerary_stays, itinerary_versions, transit_passes,
        travel_research, trips, usage,
    )
    from .maps import client as maps_client
    from .maps import osm as maps_osm
    from .maps import places as maps_places
    from .maps import routes as maps_routes
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import cities
    import database
    import itinerary
    import itinerary_agent
    import itinerary_meals
    import itinerary_models
    import itinerary_stays
    import itinerary_versions
    import transit_passes
    import travel_research
    import trips
    import usage
    from maps import client as maps_client
    from maps import osm as maps_osm
    from maps import places as maps_places
    from maps import routes as maps_routes

router = APIRouter(tags=["itinerary"])

_GENERATE_LOCK = threading.Lock()
_GENERATE_THREADS: dict[str, threading.Thread] = {}
_GENERATE_RESULTS: dict[str, dict] = {}


# ---------- 讀 ----------

@router.get("/api/trips/{trip_id}/itinerary")
def read_itinerary(trip_id: str):
    """整份行程，一個請求。天、點、每段移動、候選池都在裡面。"""
    data = itinerary.plan(trip_id)
    if data is None:
        raise HTTPException(404, "找不到這趟旅程")
    return data


@router.get("/api/trips/{trip_id}/transit-passes")
def read_transit_passes(trip_id: str):
    """依已排好的行程路段、外縣市一日遊與機場接送試算 JR Pass／區域周遊券是否回本。"""
    result = transit_passes.calculate(trip_id)
    if result.get("error"):
        raise HTTPException(404, result["error"])
    return result


# ---------- 依行程推薦住宿 ----------

@router.get("/api/trips/{trip_id}/itinerary/stay-areas")
def stay_areas_for_itinerary(trip_id: str):
    """只分析住哪一區；不查房價、不產生供應商呼叫。"""
    result = itinerary_stays.analyse(trip_id)
    if result.get("error"):
        raise HTTPException(400, result["error"])
    return result


class ItineraryStayRequest(BaseModel):
    area_id: Optional[str] = None
    budget_nightly: Optional[float] = None
    min_rating: Optional[float] = None
    limit: int = 6


@router.post("/api/trips/{trip_id}/itinerary/stay-recommendations")
def stays_for_itinerary(trip_id: str, req: ItineraryStayRequest):
    """用已排行程選住宿區，再走既有住宿搜尋或免費 OSM 車站周邊飯店清單。"""
    result = itinerary_stays.recommend(
        trip_id, area_id=req.area_id, budget_nightly=req.budget_nightly,
        min_rating=req.min_rating, limit=req.limit)
    if result.get("error"):
        raise HTTPException(400, result["error"])
    return result


# ---------- 天 ----------

@router.post("/api/trips/{trip_id}/itinerary/rebuild-days")
def rebuild_days(trip_id: str):
    """依旅程日期重建天數。縮短時多出來的那幾天，項目退回候選池而不是刪掉。"""
    itinerary_versions.touch(trip_id, "edit")
    return itinerary.rebuild_days(trip_id)


class DayPatch(BaseModel):
    """PATCH 語義：空值代表「不要動」，不是「清空」。"""

    window_start: Optional[str] = None
    window_end: Optional[str] = None
    note: Optional[str] = None
    start_anchor_kind: Optional[str] = None
    start_anchor_name: Optional[str] = None
    start_anchor_lat: Optional[float] = None
    start_anchor_lon: Optional[float] = None
    pace: Optional[str] = None


@router.patch("/api/trips/{trip_id}/itinerary/days/{day_index}")
def patch_day(trip_id: str, day_index: int, req: DayPatch):
    itinerary_versions.touch(trip_id, "edit")
    updated = itinerary.update_day(
        trip_id, day_index, **{k: v for k, v in req.model_dump().items() if v is not None})
    if updated is None:
        raise HTTPException(404, "找不到這一天")
    return updated


# ---------- 點 ----------

class ItemRequest(BaseModel):
    name: str
    day_index: Optional[int] = None
    kind: str = "sight"
    lat: Optional[float] = None
    lon: Optional[float] = None
    address: Optional[str] = None
    place_id: Optional[str] = None
    dwell_min: Optional[int] = None
    note: Optional[str] = None
    hours_json: Optional[str] = None
    locked: bool = False
    meal_slot: Optional[str] = None


@router.post("/api/trips/{trip_id}/itinerary/items", status_code=201)
def add_item(trip_id: str, req: ItemRequest):
    itinerary_versions.touch(trip_id, "edit")
    # 沒帶座標的新增會去 Google 查一次地點，所以這裡也要歸戶。
    with usage.attribute("itinerary", trip_id):
        created = itinerary.add_item(
            trip_id, req.name, day_index=req.day_index, kind=req.kind,
            lat=req.lat, lon=req.lon, address=req.address, place_id=req.place_id,
            dwell_min=req.dwell_min, note=req.note, hours_json=req.hours_json,
            locked=req.locked, source="user", meal_slot=req.meal_slot,
        )
    if created is None:
        raise HTTPException(404, "找不到這趟旅程，或名稱是空的")
    if created.get("error"):
        raise HTTPException(400, created["error"])
    return created


class ItemPatch(BaseModel):
    name: Optional[str] = None
    kind: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    address: Optional[str] = None
    dwell_min: Optional[int] = None
    note: Optional[str] = None
    hours_json: Optional[str] = None
    status: Optional[str] = None
    locked: Optional[bool] = None
    meal_slot: Optional[str] = None


@router.patch("/api/trips/itinerary/items/{item_id}")
def patch_item(item_id: int, req: ItemPatch):
    trip_id = itinerary_versions.item_trip_id(item_id)
    if trip_id:
        itinerary_versions.touch(trip_id, "edit")
    updated = itinerary.update_item(
        item_id, **{k: v for k, v in req.model_dump().items() if v is not None})
    if updated is None:
        raise HTTPException(404, "找不到這個項目")
    return updated


class MoveRequest(BaseModel):
    day_index: Optional[int] = None
    sort_order: Optional[int] = None


@router.post("/api/trips/itinerary/items/{item_id}/move")
def move_item(item_id: int, req: MoveRequest):
    """換一天，或換位置。day_index 給 null 代表退回候選池。"""
    trip_id = itinerary_versions.item_trip_id(item_id)
    if trip_id:
        itinerary_versions.touch(trip_id, "edit")
    moved = itinerary.move_item(item_id, req.day_index, req.sort_order)
    if moved is None:
        raise HTTPException(404, "找不到這個項目")
    return moved


@router.delete("/api/trips/itinerary/items/{item_id}")
def remove_item(item_id: int):
    trip_id = itinerary_versions.item_trip_id(item_id)
    if trip_id:
        itinerary_versions.touch(trip_id, "edit")
    if not itinerary.delete_item(item_id):
        raise HTTPException(404, "找不到這個項目")
    return {"deleted": item_id}


# ---------- 排程 ----------

class ReorderRequest(BaseModel):
    item_ids: list[int]


@router.post("/api/trips/{trip_id}/itinerary/days/{day_index}/reorder")
def reorder(trip_id: str, day_index: int, req: ReorderRequest):
    """使用者拖出來的順序。時間重算，但**順序照他排的** —— 見 schedule_day 的
    optimise 參數：這裡用 True 會讓拖拉變成一個彈回去的假功能。"""
    itinerary_versions.touch(trip_id, "edit")
    with usage.attribute("itinerary", trip_id):
        itinerary.reorder_day(trip_id, day_index, req.item_ids)
        return itinerary.schedule_day(trip_id, day_index, optimise=False) or {}


@router.post("/api/trips/{trip_id}/itinerary/days/{day_index}/schedule")
def schedule_one(trip_id: str, day_index: int, optimise: bool = True):
    """optimise=false：只重算時間，不動順序（改了停留時間、加減一個點之後用這個）。"""
    itinerary_versions.touch(trip_id, "edit")
    with usage.attribute("itinerary", trip_id):
        result = itinerary.schedule_day(trip_id, day_index, optimise=optimise)
    if result is None:
        raise HTTPException(404, "找不到這一天")
    return result


@router.post("/api/trips/{trip_id}/itinerary/schedule")
def schedule_all(trip_id: str, optimise: bool = True):
    """一次改掉每一天的順序與時間，跟 generate 一樣是「一鍵動全部」等級的
    動作，所以走 `checkpoint()`：動作前先幫使用者手動編輯留一版，動作本身
    自己是獨立一版，而不是被吸進使用者剛好開著的那段編輯裡。"""
    with itinerary_versions.checkpoint(trip_id, "agent_schedule"), \
            usage.attribute("itinerary", trip_id):
        return itinerary.schedule_all(trip_id, optimise=optimise)


# ---------- 地圖 ----------

@router.get("/api/trips/{trip_id}/itinerary/map")
def read_map(trip_id: str):
    """畫圖要的資料，一個請求。**瀏覽器絕不自己呼叫 Places / Directions。**

    一旦前端自己查，快取、預算、MapsCallLog 三個東西同時失效，而且 key 的權限
    得放大到可以搜尋。這裡給的是座標、顏色、以及**已經在快取裡**的 polyline ——
    開一次分頁不該產生帳單。
    """
    data = itinerary.map_data(trip_id)
    if data is None:
        raise HTTPException(404, "找不到這趟旅程")
    return data


@router.post("/api/trips/{trip_id}/itinerary/days/{day_index}/trace")
def trace_day(trip_id: str, day_index: int):
    """把這一天的每一段路真的查一次，拿實際路線回來畫。使用者按的，不是自動跑的
    —— 一段路一次計費呼叫，回傳裡帶著花了幾次。"""
    with usage.attribute("itinerary_view", trip_id):
        result = itinerary.trace_day(trip_id, day_index)
    if result.get("error") and not result.get("traced"):
        raise HTTPException(400, result["error"])
    return result


@router.get("/api/trips/{trip_id}/itinerary/meal-gaps")
def read_meal_gaps(trip_id: str):
    """哪幾天還沒有著落的餐。不花任何呼叫 —— 純粹讀已經排好的行程。"""
    return {"gaps": itinerary_agent.meal_gaps(trip_id)}


class MealOptionsRequest(BaseModel):
    day_index: Optional[int] = None
    slot: Optional[str] = None
    limit: int = 4
    preferences: str = ""
    # 連已經排好的那幾餐也給選項 —— 「提供選項，而不是只推薦一家」對它們一樣成立。
    include_filled: bool = False
    # 單餐搜尋預設自動結合網路攻略與 YouTube 推薦，不另拆獨立頁面
    include_research: bool = True


@router.post("/api/trips/{trip_id}/itinerary/meal-options")
def meal_options(trip_id: str, req: MealOptionsRequest):
    """每一個缺的餐期，給幾家附近評價高的候選讓使用者挑。

    單餐查詢預設同時彙整附近名店（米其林／食べログ／地圖）與網路攻略／YouTube 推薦，
    附照片、推薦餐點、價位與出處供使用者直接判斷與挑選。
    """
    return itinerary_meals.options(
        trip_id, day_index=req.day_index, slot=req.slot,
        limit=req.limit, preferences=req.preferences,
        include_filled=req.include_filled,
        include_research=req.include_research)


class TabelogDetailRequest(BaseModel):
    url: str


@router.post("/api/itinerary/tabelog-detail")
def tabelog_detail(req: TabelogDetailRequest):
    """一家店在食べログ 上的詳情：口コミ（什麼好吃）與注意事項（予約／付款／定休日），
    附中文層（`zh`）。

    不掛在 trip 底下 —— 詳情是店的屬性，不是行程的。**使用者點開那一家才呼叫**
    （幾十家全抓一輪是幾十次對別人伺服器的請求），抓過存 30 天，重看免費。
    抓取本身不計費；中文層是一次 LLM 翻譯（`itinerary.tabelog_zh`，花費頁拆得出來），
    一家店只付一次，翻不了就回日文原文 —— 翻譯是加分項，不是相依。
    """
    result = itinerary_meals.detail_with_zh(
        req.url, llm_json=itinerary_agent._llm_json)
    if not result:
        raise HTTPException(
            502, "食べログ詳情抓不到 —— 稍後再試，或直接開店家頁看。")
    return result


class MealPickRequest(BaseModel):
    day_index: int
    slot: str
    # 二選一：Google 候選給 place_id（0 次呼叫），食べログ 榜單上的店給 query
    # （要一次搜尋去換座標，因為食べログ 不給座標而排程需要）。
    place_id: Optional[str] = None
    query: Optional[str] = None
    dwell_min: Optional[int] = None


@router.post("/api/trips/{trip_id}/itinerary/meal-options/pick", status_code=201)
def pick_meal(trip_id: str, req: MealPickRequest):
    """使用者選了一家。0 次計費呼叫 —— 整包資料在搜尋那一步已經進了快取。"""
    itinerary_versions.touch(trip_id, "edit")
    if not req.place_id and not req.query:
        raise HTTPException(400, "要給 place_id 或 query 其中一個")
    result = itinerary_meals.pick(trip_id, req.day_index, req.slot,
                                  req.place_id, dwell_min=req.dwell_min,
                                  query=req.query)
    if result.get("error"):
        raise HTTPException(400, result["error"])
    return result


@router.get("/api/trips/{trip_id}/itinerary/generate/progress")
def read_generate_progress(trip_id: str):
    """「開始規劃」現在跑到哪了。前端每 1.5 秒問一次。

    這個端點只讀一列，不碰 Google、不碰模型 —— 輪詢一個會花錢的端點，等於讓
    看進度本身變成一筆帳單。

    沒有任何一次規劃跑過的時候回 `{"status": "idle"}` 而不是 404：前端在開頁時
    就會問一次（重新整理之後要能接回正在跑的那一次），而「還沒跑過」不是錯誤。
    """
    data = itinerary.progress(trip_id)
    if data is None:
        return {"trip_id": trip_id, "status": "idle", "active": False}
    with _GENERATE_LOCK:
        saved = _GENERATE_RESULTS.get(trip_id)
    if saved is not None and not data.get("active"):
        data = {**data, "result": saved}
    return data


@router.get("/api/maps/status")
def maps_status():
    """連線狀態與**能力邊界**。不花計費呼叫。

    `capabilities` 不是裝飾：畫面要靠它說得出「為什麼沒有大眾運輸時間」。
    一個沉默的缺席跟一個壞掉的功能，從使用者那邊看起來一模一樣。
    """
    return maps_client.status()


@router.get("/api/maps/spend")
def maps_spend(trip_id: Optional[str] = None, days: int = 30):
    """花了多少。改需求的成本要看得見，否則沒有人知道哪個動作貴。"""
    return maps_routes.spend_summary(trip_id=trip_id, days=days)


class PlaceSearchRequest(BaseModel):
    query: str
    limit: int = 8
    # 使用者指名了一家店就傳這個。找不到要說找不到 —— 絕不可以拿另一家頂替。
    expected_name: str = ""
    near_lat: Optional[float] = None
    near_lon: Optional[float] = None


@router.post("/api/trips/{trip_id}/itinerary/search-places")
def search_places(trip_id: str, req: PlaceSearchRequest):
    """找地點。區域寫在 query 裡（「京都 清水寺附近的咖啡廳」），不先 geocode。"""
    bias = None
    if req.near_lat is not None and req.near_lon is not None:
        bias = {"lat": req.near_lat, "lon": req.near_lon, "radius_m": 3000}
    try:
        return maps_places.search(req.query, limit=req.limit,
                                  expected_name=req.expected_name,
                                  bias=bias, trip_id=trip_id)
    except maps_client.MapsUnconfigured as exc:
        raise HTTPException(503, str(exc))
    except maps_client.MapsError as exc:
        raise HTTPException(502, str(exc))


class AddFromPlaceRequest(BaseModel):
    place_id: str
    day_index: Optional[int] = None
    kind: str = "sight"
    dwell_min: Optional[int] = None


@router.post("/api/trips/{trip_id}/itinerary/items/from-place", status_code=201)
def add_from_place(trip_id: str, req: AddFromPlaceRequest):
    """把搜尋結果加進行程。座標與營業時間一起帶進來 —— 這正是手貼座標會漏掉的東西。"""
    itinerary_versions.touch(trip_id, "edit")
    # 從搜尋快取拿，不再打 Place Details（這個連線拿不到，見 maps/places.py）。
    # 所以加入一個地點是 **0 次計費呼叫** —— 該付的錢在搜尋那一步已經付過了。
    place = maps_places.details(req.place_id, trip_id=trip_id)
    if not place:
        raise HTTPException(
            404, "快取裡沒有這個地點 —— 先搜尋一次，再從結果裡選。")
    created = itinerary.add_item(
        trip_id, place["name"], day_index=req.day_index, kind=req.kind,
        lat=place.get("lat"), lon=place.get("lon"), address=place.get("address"),
        place_id=place.get("place_id"), dwell_min=req.dwell_min,
        hours_json=place.get("hours_json"), source="google",
        # 整包存下來：照片、評分、一句話介紹都在裡面，展示模式直接讀，
        # 不必為了畫一次畫面再去 Google 要一次。
        place_payload=place,
    )
    if created is None:
        raise HTTPException(404, "找不到這趟旅程")
    if created.get("error"):
        raise HTTPException(400, created["error"])
    return created


@router.get("/api/maps/photo")
def maps_photo(name: str, max_width: int = 900, trip_id: Optional[str] = None,
               refresh: bool = False):
    """把 Places 的照片資源名換成瀏覽器可直接載入的網址，然後轉過去。

    為什麼是 302 而不是把圖片 proxy 過來：圖片本身不必經過這台伺服器，
    Google 的 CDN 比我們快，也省下一次轉手的頻寬。

    為什麼不把網址存進 DB：**它會過期**。存起來等於保證某天畫面上出現一排破圖，
    而那天沒有人會知道為什麼 —— 它在行程建立的當下是好的。所以是行程內記憶體
    加短 TTL，過期就重解一次；瀏覽器那邊 `no-store`，不讓它把過期網址黏住。
    """
    # 開一次行程頁會解析一整排照片，每張都是一次計費呼叫 —— 而且是被動發生的，
    # 沒有人「按」了什麼。歸到瀏覽行程底下，才不會全部沉進「未歸戶」。
    try:
        with usage.attribute("itinerary_view", trip_id):
            uri = maps_places.photo_uri(name, max_width=max_width, trip_id=trip_id,
                                        refresh=refresh)
    except maps_client.MapsUnconfigured as exc:
        raise HTTPException(503, str(exc))
    except maps_client.MapsError as exc:
        raise HTTPException(502, str(exc))
    if not uri:
        raise HTTPException(404, "這張照片拿不到")
    return RedirectResponse(uri, status_code=302,
                            headers={"Cache-Control": "no-store"})


# ---------- 自動排（Collect → Schedule） ----------

class GenerateRequest(BaseModel):
    """`preferences` 是使用者自己的話：「想看古蹟」「帶小孩」「一天不要走太多」。

    原樣送進 prompt，不解析成欄位 —— 一個把「不想太早起」硬塞進 window_start 的
    解析器，猜錯的時候使用者完全看不出來是哪裡出的錯。
    """

    preferences: str = ""
    # None = 由時間反推（時間窗扣掉車程與吃飯）。給數字就照數字排 ——
    # 使用者說「每天就三個點」是題目，不是可以被演算法推翻的假設。
    places_per_day: Optional[int] = None
    pace: str = "normal"
    # 預設 false：一鍵蓋掉使用者手排過的東西，是這種功能最快失去信任的方式。
    overwrite: bool = False
    # True 時立即背景執行並由前端輪詢 /generate/progress，避免長行程造成瀏覽器同步請求逾時。
    async_run: bool = False


def _run_generate_background(trip_id: str, req: GenerateRequest) -> None:
    try:
        with itinerary_versions.checkpoint(trip_id, "agent_generate"), \
                usage.attribute("itinerary", trip_id):
            result = itinerary_agent.generate(
                trip_id, preferences=req.preferences,
                places_per_day=req.places_per_day, pace=req.pace,
                overwrite=req.overwrite)
        with _GENERATE_LOCK:
            _GENERATE_RESULTS[trip_id] = result
    except itinerary_agent.GenerateError as exc:
        with _GENERATE_LOCK:
            _GENERATE_RESULTS[trip_id] = {
                "generated": False, "failed": True, "failed_reason": str(exc),
            }
    except Exception as exc:  # noqa: BLE001
        with _GENERATE_LOCK:
            _GENERATE_RESULTS[trip_id] = {
                "generated": False, "failed": True,
                "failed_reason": f"沒有預期到的錯誤：{exc}",
            }
    finally:
        with _GENERATE_LOCK:
            _GENERATE_THREADS.pop(trip_id, None)


@router.post("/api/trips/{trip_id}/itinerary/generate")
def generate_itinerary(trip_id: str, req: GenerateRequest):
    """讓模型決定每天去哪，程式決定怎麼走。

    支援兩種呼叫模式：
      * `async_run=False`（預設）：同步執行並直接回完整結果（相容既有 API 與測試）。
      * `async_run=True`（Web UI 使用）：立即啟動背景執行緒並回 `{accepted: true}`，
        由前端輪詢 `/generate/progress` 取得即時進度與最終結果，不因瀏覽器休眠斷線。
    """
    if req.async_run:
        if not maps_client.configured():
            raise HTTPException(400, "尚未設定地圖來源，無法查詢地點。")
        if trips.get(trip_id) is None:
            raise HTTPException(404, "找不到這趟旅程。")
        with _GENERATE_LOCK:
            existing = _GENERATE_THREADS.get(trip_id)
            if existing is not None and existing.is_alive():
                return {"accepted": True, "running": True, "trip_id": trip_id}
            _GENERATE_RESULTS.pop(trip_id, None)
            itinerary.progress_begin(trip_id, current="正在啟動 AI 行程規劃…")
            worker = threading.Thread(
                target=_run_generate_background,
                args=(trip_id, req),
                name=f"itin-gen-{trip_id}",
                daemon=True,
            )
            _GENERATE_THREADS[trip_id] = worker
            worker.start()
        return {"accepted": True, "running": True, "trip_id": trip_id}

    try:
        with itinerary_versions.checkpoint(trip_id, "agent_generate"), \
                usage.attribute("itinerary", trip_id):
            return itinerary_agent.generate(
                trip_id, preferences=req.preferences,
                places_per_day=req.places_per_day, pace=req.pace,
                overwrite=req.overwrite)
    except itinerary_agent.GenerateError as exc:
        raise HTTPException(400, str(exc))


# ---------- 單站替換建議（給使用者挑其他選項） + 免費實景照片補強 ----------

class AlternativesRequest(BaseModel):
    limit: int = 5
    radius_m: int = 2500


class SwapItemRequest(BaseModel):
    place_id: Optional[str] = None
    overflow_item_id: Optional[int] = None


def _item_display_card(item: dict, ref_lat: float | None, ref_lon: float | None,
                       *, from_overflow: bool = False) -> dict:
    dist_m = None
    if ref_lat is not None and ref_lon is not None and item.get("lat") is not None and item.get("lon") is not None:
        dist_m = int(round(cities.distance_m(ref_lat, ref_lon, item["lat"], item["lon"])))
    walk_min = max(1, int(round(dist_m / 75.0))) if dist_m is not None else None
    photo = item.get("photo") or {}
    return {
        "place_id": item.get("place_id"),
        "overflow_item_id": item.get("id") if from_overflow else None,
        "from_overflow": from_overflow,
        "name": item.get("name"),
        "primary_type": item.get("primary_type"),
        "summary": item.get("summary") or item.get("note"),
        "photo_name": item.get("photo_name") or photo.get("name"),
        "photo_attribution": item.get("photo_attribution") or photo.get("attribution"),
        "address": item.get("address"),
        "lat": item.get("lat"),
        "lon": item.get("lon"),
        "rating": item.get("rating"),
        "review_count": item.get("review_count"),
        "distance_m": item.get("distance_m") if item.get("distance_m") is not None else dist_m,
        "walk_min": walk_min,
        "source": item.get("source") or ("overflow" if from_overflow else "osm"),
    }


@router.post("/api/trips/{trip_id}/itinerary/items/{item_id}/alternatives")
def suggest_item_alternatives(trip_id: str, item_id: int, req: AlternativesRequest = AlternativesRequest()):
    """為行程中的任一站提供 3–6 個同區替代選項（附照片、繁中簡介與距離），讓使用者一鍵替換。"""
    plan = itinerary.plan(trip_id)
    if plan is None:
        raise HTTPException(404, "找不到這趟旅程")

    target_day = None
    target_item = None
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    for day in plan.get("days") or []:
        for it in (day.get("items") or []) + (day.get("overflow") or []):
            if it.get("place_id"):
                seen_ids.add(str(it["place_id"]))
            if it.get("name"):
                seen_names.add(str(it["name"]).strip().casefold())
            if it.get("id") == item_id:
                target_day = day
                target_item = it

    if target_item is None or target_day is None:
        raise HTTPException(404, "找不到這一站")

    ref_lat = target_item.get("lat")
    ref_lon = target_item.get("lon")
    if ref_lat is None or ref_lon is None:
        anchor = target_day.get("anchor") or {}
        ref_lat, ref_lon = anchor.get("lat"), anchor.get("lon")

    limit = max(1, min(int(req.limit or 5), 8))
    options: list[dict] = []

    # 1. 同天候補池裡的項目優先列出（零網路成本）
    for ov in (target_day.get("overflow") or []):
        if ov.get("id") == item_id:
            continue
        options.append(_item_display_card(ov, ref_lat, ref_lon, from_overflow=True))

    # 2. 用免費 Overpass 找周邊同類型的真實景點／商場／餐廳並附維基照片與簡介
    need = max(0, limit - len(options))
    if need > 0 and ref_lat is not None and ref_lon is not None and maps_osm.enabled():
        pois = maps_osm.nearby_pois(
            float(ref_lat), float(ref_lon),
            kind=str(target_item.get("kind") or "sight"),
            radius_m=float(req.radius_m or 2500),
            limit=need + 2,
            exclude_ids=seen_ids,
            exclude_names=seen_names,
        )
        for poi in pois:
            maps_places.cache_summary(poi, language="zh-TW")
            options.append(_item_display_card(poi, ref_lat, ref_lon, from_overflow=False))
            if len(options) >= limit:
                break

    # 3. 只有候選仍不足 3 個、且目前設定以 Google 為主（直連 key）時才補打關鍵字搜尋
    if len(options) < min(3, limit) and maps_client.can_use_google() and not maps_client.prefer_osm_for_places():
        area_name = ((target_day.get("area") or {}).get("name")
                     or (plan.get("trip") or {}).get("city_name")
                     or target_item.get("name") or "")
        kind_word = {"food": "餐廳", "shop": "逛街 商場"}.get(target_item.get("kind"), "景點")
        bias = (
            {"lat": float(ref_lat), "lon": float(ref_lon), "radius_m": float(req.radius_m or 2500)}
            if ref_lat is not None and ref_lon is not None else None
        )
        try:
            found = maps_places.search(
                f"{area_name} 附近 {kind_word}".strip(),
                limit=limit + 3, bias=bias, trip_id=trip_id,
            )
            for p in (found.get("places") or []):
                pid = str(p.get("place_id") or "")
                pname = str(p.get("name") or "").strip().casefold()
                if (pid and pid in seen_ids) or (pname and pname in seen_names):
                    continue
                if not p.get("place_like", True):
                    continue
                seen_ids.add(pid)
                seen_names.add(pname)
                options.append(_item_display_card(p, ref_lat, ref_lon, from_overflow=False))
                if len(options) >= limit:
                    break
        except (maps_client.MapsError, maps_client.MapsUnconfigured):
            pass

    return {
        "trip_id": trip_id,
        "item": {
            "id": target_item["id"],
            "name": target_item["name"],
            "day_index": target_day["day_index"],
            "kind": target_item.get("kind"),
            "area": (target_day.get("area") or {}).get("name"),
        },
        "options": options[:limit],
    }


@router.post("/api/trips/{trip_id}/itinerary/items/{item_id}/swap")
def swap_itinerary_item(trip_id: str, item_id: int, req: SwapItemRequest):
    """用使用者挑好的替代地點原地替換某一站，並重新排程這一天（留下版本復原點）。"""
    if not req.place_id and not req.overflow_item_id:
        raise HTTPException(400, "請提供 place_id 或 overflow_item_id。")

    with itinerary_versions.checkpoint(trip_id, "edit"):
        with database.get_session() as session:
            row = session.get(itinerary_models.ItineraryItem, item_id)
            if row is None or row.trip_id != trip_id:
                raise HTTPException(404, "找不到這一站")
            day_index = row.day_index

            if req.overflow_item_id:
                cand = session.get(itinerary_models.ItineraryItem, req.overflow_item_id)
                if cand is None or cand.trip_id != trip_id:
                    raise HTTPException(404, "找不到這個候補項目")
                # 交換兩個項目的位置與排程狀態
                old_order = row.sort_order
                cand.day_index = day_index
                cand.sort_order = old_order
                cand.status = "scheduled"
                cand.overflow_reason = None
                row.status = "overflow"
                row.overflow_reason = "已由替代建議換下"
                row.planned_start = None
                row.planned_end = None
                session.commit()
            else:
                place = maps_places.details(str(req.place_id), trip_id=trip_id)
                if not place:
                    raise HTTPException(404, "快取裡沒有這個替代地點，請先重新載入建議。")
                row.place_id = place.get("place_id")
                row.name = place.get("name") or row.name
                row.address = place.get("address")
                row.lat = place.get("lat")
                row.lon = place.get("lon")
                row.hours_json = place.get("hours_json")
                row.source = place.get("source") or "osm"
                row.place_payload_json = json.dumps(place, ensure_ascii=False)
                row.note = None
                row.overflow_reason = None
                session.commit()

        itinerary.schedule_day(trip_id, day_index, optimise=False)
    return {"swapped": True, "day_index": day_index, "plan": itinerary.plan(trip_id)}


@router.post("/api/trips/{trip_id}/itinerary/enrich-media")
def enrich_itinerary_media(trip_id: str):
    """用免費 Wikipedia / Wikimedia 幫既有行程中缺少圖片或簡介的地點補圖與繁中說明。"""
    plan = itinerary.plan(trip_id)
    if plan is None:
        raise HTTPException(404, "找不到這趟旅程")

    enriched = 0
    total = 0
    with database.get_session() as session:
        rows = (
            session.query(itinerary_models.ItineraryItem)
            .filter(itinerary_models.ItineraryItem.trip_id == trip_id)
            .all()
        )
        for row in rows:
            total += 1
            payload = {}
            if row.place_payload_json:
                try:
                    payload = json.loads(row.place_payload_json)
                except (ValueError, TypeError):
                    payload = {}
            has_photo = bool((payload.get("photo") or {}).get("name"))
            has_summary = bool(payload.get("summary"))
            if payload.get("primary_type"):
                payload["primary_type"] = maps_osm.humanize_primary_type(payload.get("primary_type"))
            if not has_photo or not has_summary:
                wiki = maps_osm.wiki_enrich(row.name, lat=row.lat, lon=row.lon)
                if wiki:
                    if not has_photo and wiki.get("photo"):
                        payload["photo"] = wiki["photo"]
                    if not has_summary and wiki.get("summary"):
                        payload["summary"] = wiki["summary"]
                    enriched += 1
            row.place_payload_json = json.dumps(payload, ensure_ascii=False)
        session.commit()

    return {"enriched": enriched, "total": total, "plan": itinerary.plan(trip_id)}


# ---------- 版本（像 git 一樣可以回頭） ----------
#
# 版本的邊界不是一次 API 呼叫，是一段編輯累積下來的結果 —— 見
# itinerary_versions.py 開頭那段對照表。這裡只是把它接成端點：讀歷史、
# 手動封版、回到某一版（整趟或只回一天）。

@router.get("/api/trips/{trip_id}/itinerary/versions")
def read_versions(trip_id: str):
    """`git log`：這個 trip 的版本，新到舊，含目前開著（尚未封版）的那一筆。"""
    return {"versions": itinerary_versions.list_versions(trip_id)}


@router.get("/api/trips/{trip_id}/itinerary/versions/{seq}")
def read_version(trip_id: str, seq: int):
    """單一版本的完整快照，給唯讀預覽用 —— 展示模式沒有任何會改資料的按鈕，
    拿它渲染歷史版本是天生唯讀的。"""
    data = itinerary_versions.get_version(trip_id, seq)
    if data is None:
        raise HTTPException(404, "找不到這個版本")
    return data


@router.post("/api/trips/{trip_id}/itinerary/versions/seal")
def seal_version(trip_id: str):
    """使用者明講「完成編輯」。沒有開著的編輯時回 `{"sealed": null}` ——
    沒有東西可封不是錯誤。"""
    return {"sealed": itinerary_versions.seal(trip_id)}


class RevertRequest(BaseModel):
    # 給的話只復原那一天，其他天不動 —— 對應 `git checkout <commit> -- <path>`。
    day_index: Optional[int] = None


@router.post("/api/trips/{trip_id}/itinerary/versions/{seq}/revert")
def revert_version(trip_id: str, seq: int, req: RevertRequest):
    """`git revert` 語意：長出新的一版指向目標，歷史不倒退改寫。

    使用者還沒封版的編輯不會被默默蓋掉 —— 復原前一定先幫它封成它自己的一版。
    """
    result = itinerary_versions.revert(trip_id, seq, day_index=req.day_index)
    if result is None:
        raise HTTPException(404, "找不到這個版本")
    return result


# ---------- 爬文＋YouTube 做功課（餐廳／好玩景點推薦搜集） ----------

class TravelResearchRequest(BaseModel):
    query: str = ""
    category: str = "all"
    sources: list[str] = ["web", "youtube"]
    day_index: Optional[int] = None
    area: str = ""
    max_web: int = 5
    max_youtube: int = 4
    refresh: bool = False


@router.post("/api/trips/{trip_id}/itinerary/research")
def research_itinerary_places(trip_id: str, req: TravelResearchRequest):
    """像旅人平常做功課一樣，爬取網路攻略文章與 YouTube 旅遊影片並彙整完整推薦清單。"""
    result = travel_research.research_places(
        trip_id=trip_id,
        query=req.query,
        area=req.area,
        day_index=req.day_index,
        category=req.category,
        sources=req.sources,
        max_web=req.max_web,
        max_youtube=req.max_youtube,
        refresh=req.refresh,
    )
    if result.get("error"):
        raise HTTPException(int(result.get("status") or 400), result["error"])
    return result


@router.get("/api/trips/{trip_id}/itinerary/research/progress")
def read_research_progress(trip_id: str):
    """回報目前爬文做功課進行到哪一步（前端輪詢用，不花外部請求）。"""
    return travel_research.get_progress(trip_id)


@router.get("/api/trips/{trip_id}/itinerary/research/history")
def read_research_history(trip_id: str, limit: int = 8):
    """回傳這趟旅程最近做過的爬文功課紀錄。"""
    if trips.get(trip_id) is None:
        raise HTTPException(404, "找不到這趟旅程")
    return {"history": travel_research.list_history(trip_id, limit=max(1, min(limit, 20)))}


class AddResearchedSpotRequest(BaseModel):
    spot: dict
    day_index: Optional[int] = None
    meal_slot: Optional[str] = None


@router.post("/api/trips/{trip_id}/itinerary/research/add", status_code=201)
def add_researched_itinerary_spot(trip_id: str, req: AddResearchedSpotRequest):
    """將爬文功課裡的一個推薦地點加入某天或候選池，自動定位並帶入攻略筆記與來源連結。"""
    result = travel_research.add_researched_spot(
        trip_id,
        req.spot,
        day_index=req.day_index,
        meal_slot=req.meal_slot,
    )
    if result.get("error"):
        raise HTTPException(int(result.get("status") or 400), result["error"])
    return result
