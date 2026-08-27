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
    from . import itinerary, itinerary_agent, itinerary_meals, usage
    from .maps import client as maps_client
    from .maps import places as maps_places
    from .maps import routes as maps_routes
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import itinerary
    import itinerary_agent
    import itinerary_meals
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


# ---------- 天 ----------

@router.post("/api/trips/{trip_id}/itinerary/rebuild-days")
def rebuild_days(trip_id: str):
    """依旅程日期重建天數。縮短時多出來的那幾天，項目退回候選池而不是刪掉。"""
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
    moved = itinerary.move_item(item_id, req.day_index, req.sort_order)
    if moved is None:
        raise HTTPException(404, "找不到這個項目")
    return moved


@router.delete("/api/trips/itinerary/items/{item_id}")
def remove_item(item_id: int):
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
    with usage.attribute("itinerary", trip_id):
        itinerary.reorder_day(trip_id, day_index, req.item_ids)
        return itinerary.schedule_day(trip_id, day_index, optimise=False) or {}


@router.post("/api/trips/{trip_id}/itinerary/days/{day_index}/schedule")
def schedule_one(trip_id: str, day_index: int, optimise: bool = True):
    """optimise=false：只重算時間，不動順序（改了停留時間、加減一個點之後用這個）。"""
    with usage.attribute("itinerary", trip_id):
        result = itinerary.schedule_day(trip_id, day_index, optimise=optimise)
    if result is None:
        raise HTTPException(404, "找不到這一天")
    return result


@router.post("/api/trips/{trip_id}/itinerary/schedule")
def schedule_all(trip_id: str, optimise: bool = True):
    with usage.attribute("itinerary", trip_id):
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


@router.post("/api/trips/{trip_id}/itinerary/meal-options")
def meal_options(trip_id: str, req: MealOptionsRequest):
    """每一個缺的餐期，給幾家附近評價高的候選讓使用者挑。

    **這條路上沒有模型**，所以不可能出現「一家不存在的餐廳」：候選就是搜尋結果
    本身。評分、評論數、價位、類型、介紹全部是 Google 的欄位，原樣回傳。

    一餐一次計費搜尋 —— 呼叫端（UI）在按下去之前就會把「要查幾次」講出來。
    """
    return itinerary_meals.options(
        trip_id, day_index=req.day_index, slot=req.slot,
        limit=req.limit, preferences=req.preferences)


class MealPickRequest(BaseModel):
    day_index: int
    slot: str
    place_id: str
    dwell_min: Optional[int] = None


@router.post("/api/trips/{trip_id}/itinerary/meal-options/pick", status_code=201)
def pick_meal(trip_id: str, req: MealPickRequest):
    """使用者選了一家。0 次計費呼叫 —— 整包資料在搜尋那一步已經進了快取。"""
    result = itinerary_meals.pick(trip_id, req.day_index, req.slot,
                                  req.place_id, dwell_min=req.dwell_min)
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
    """
    # 一次生成會打 LLM 好幾次、Google 幾十次，是全站最貴的單一動作。歸戶到
    # trip_id 之後，「這趟京都排了三次花了多少」在花費頁上是一列，不是要自己
    # 從時間戳去猜。
    try:
        with usage.attribute("itinerary", trip_id):
            return itinerary_agent.generate(
                trip_id, preferences=req.preferences,
                places_per_day=req.places_per_day, pace=req.pace,
                overwrite=req.overwrite)
    except itinerary_agent.GenerateError as exc:
        raise HTTPException(400, str(exc))
