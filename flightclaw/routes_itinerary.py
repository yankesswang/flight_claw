"""HTTP surface for 當地行程。

跟 routes_plan / routes_trip 同一個判斷：一個 router，不是在 api.py 再加幾百行。

端點分兩組，形狀不一樣是故意的：
  /api/trips/{trip_id}/itinerary/...   整趟或整天的操作（讀、重排、改時間窗）
  /api/trips/itinerary/items/{id}      單一項目的操作（改、移、刪）

第二組不帶 trip_id，跟既有的 `/api/trips/checklist/{item_id}` 一致 —— 前端手上有
item id 的時候就已經知道它屬於哪一趟了，再要求它傳一次只是多一個對不起來的機會。
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

try:
    from . import (
        itinerary, itinerary_agent, itinerary_meals, itinerary_stays, itinerary_versions, usage,
    )
    from .maps import client as maps_client
    from .maps import places as maps_places
    from .maps import routes as maps_routes
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import itinerary
    import itinerary_agent
    import itinerary_meals
    import itinerary_stays
    import itinerary_versions
    import usage
    from maps import client as maps_client
    from maps import places as maps_places
    from maps import routes as maps_routes

router = APIRouter(tags=["itinerary"])


# ---------- 讀 ----------

@router.get("/api/trips/{trip_id}/itinerary")
def read_itinerary(trip_id: str):
    """整份行程，一個請求。天、點、每段移動、候選池都在裡面。"""
    data = itinerary.plan(trip_id)
    if data is None:
        raise HTTPException(404, "找不到這趟旅程")
    return data


# ---------- 依行程推薦住宿 ----------

@router.get("/api/trips/{trip_id}/itinerary/stay-areas")
def stay_areas_for_itinerary(trip_id: str):
    """只分析住哪一區；不查房價、不產生供應商呼叫。"""
    result = itinerary_stays.analyse(trip_id)
    if result.get("error"):
        raise HTTPException(400, result["error"])
    return result


class ItineraryStayRequest(BaseModel):
    budget_nightly: Optional[float] = None
    min_rating: Optional[float] = None
    limit: int = 5


@router.post("/api/trips/{trip_id}/itinerary/stay-recommendations")
def stays_for_itinerary(trip_id: str, req: ItineraryStayRequest):
    """用已排行程選住宿區，再走既有住宿搜尋與評分流程。"""
    result = itinerary_stays.recommend(
        trip_id, budget_nightly=req.budget_nightly,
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


@router.post("/api/trips/{trip_id}/itinerary/meal-options")
def meal_options(trip_id: str, req: MealOptionsRequest):
    """每一個缺的餐期，給幾家附近評價高的候選讓使用者挑。

    **這條路上沒有模型**，所以不可能出現「一家不存在的餐廳」：候選就是搜尋結果
    本身。評分、評論數、價位、類型、介紹全部是 Google 的欄位，原樣回傳。

    一餐一次計費搜尋 —— 呼叫端（UI）在按下去之前就會把「要查幾次」講出來。
    """
    return itinerary_meals.options(
        trip_id, day_index=req.day_index, slot=req.slot,
        limit=req.limit, preferences=req.preferences,
        include_filled=req.include_filled)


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
    """「幫我排」現在跑到哪了。前端每 1.5 秒問一次。

    這個端點只讀一列，不碰 Google、不碰模型 —— 輪詢一個會花錢的端點，等於讓
    看進度本身變成一筆帳單。

    沒有任何一次規劃跑過的時候回 `{"status": "idle"}` 而不是 404：前端在開頁時
    就會問一次（重新整理之後要能接回正在跑的那一次），而「還沒跑過」不是錯誤。
    """
    data = itinerary.progress(trip_id)
    if data is None:
        return {"trip_id": trip_id, "status": "idle", "active": False}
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


@router.post("/api/trips/{trip_id}/itinerary/generate")
def generate_itinerary(trip_id: str, req: GenerateRequest):
    """讓模型決定每天去哪，程式決定怎麼走。

    模型輸出的是**搜尋詞**，不是行程：搜尋詞餵給 Google，回來的是真實座標與真實
    營業時間，再交給排程器。模型寫的任何時間都不會變成使用者看到的時間。

    `overwrite=True` 會刪掉使用者手排過的東西，是這個功能唯一真正危險的動作
    （DESIGN 第 11a 節那個「AI 重排一次把整份行程洗掉、畫面卻全綠」的事故就是
    在這條路上發生的）。`checkpoint()` 在動作前後各留一版：按下去之前的手動
    編輯先封成它自己的一版，這次生成不管成功、部分成功還是失敗，結束時都會
    留下一個「回到按下『幫我排』之前」的一鍵復原點。
    """
    # 一次生成會打 LLM 好幾次、Google 幾十次，是全站最貴的單一動作。歸戶到
    # trip_id 之後，「這趟京都排了三次花了多少」在花費頁上是一列，不是要自己
    # 從時間戳去猜。
    try:
        with itinerary_versions.checkpoint(trip_id, "agent_generate"), \
                usage.attribute("itinerary", trip_id):
            return itinerary_agent.generate(
                trip_id, preferences=req.preferences,
                places_per_day=req.places_per_day, pace=req.pace,
                overwrite=req.overwrite)
    except itinerary_agent.GenerateError as exc:
        raise HTTPException(400, str(exc))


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
