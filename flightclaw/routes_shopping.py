"""HTTP surface for shopping wishlist (P1-6) and itinerary extension routes (P0-7)."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

try:
    from . import itinerary, itinerary_agent, itinerary_versions, trip_shopping, usage
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import itinerary
    import itinerary_agent
    import itinerary_versions
    import trip_shopping
    import usage

router = APIRouter(tags=["shopping", "itinerary-ext"])


def _check_result(res: dict) -> dict:
    if res.get("error"):
        raise HTTPException(res.get("status", 400), res["error"])
    return res


# ---------- 購物清單（P1-6） ----------

class ShoppingCreateRequest(BaseModel):
    title: str
    category: str = "souvenir"
    area_name: Optional[str] = None
    store_name: Optional[str] = None
    recipient: Optional[str] = None
    est_jpy: Optional[float] = None
    est_twd: Optional[float] = None
    tax_free_eligible: bool = False
    bought: bool = False
    actual_twd: Optional[float] = None
    weight_kg: Optional[float] = None
    notes: Optional[str] = None


class ShoppingPatchRequest(BaseModel):
    title: Optional[str] = None
    category: Optional[str] = None
    area_name: Optional[str] = None
    store_name: Optional[str] = None
    recipient: Optional[str] = None
    est_jpy: Optional[float] = None
    est_twd: Optional[float] = None
    tax_free_eligible: Optional[bool] = None
    bought: Optional[bool] = None
    actual_twd: Optional[float] = None
    weight_kg: Optional[float] = None
    notes: Optional[str] = None


@router.get("/api/trips/{trip_id}/shopping")
def list_shopping(trip_id: str):
    return _check_result(trip_shopping.list_items(trip_id))


@router.post("/api/trips/{trip_id}/shopping", status_code=201)
def create_shopping_item(trip_id: str, req: ShoppingCreateRequest):
    return _check_result(trip_shopping.add_item(trip_id, **req.model_dump()))


@router.patch("/api/trips/shopping/{item_id}")
def patch_shopping_item(item_id: int, req: ShoppingPatchRequest):
    return _check_result(
        trip_shopping.update_item(item_id, **req.model_dump(exclude_unset=True))
    )


@router.delete("/api/trips/shopping/{item_id}")
def remove_shopping_item(item_id: int):
    return _check_result(trip_shopping.delete_item(item_id))


# ---------- 行程對話修改延伸路由（P0-7） ----------

class RegenerateDayRequest(BaseModel):
    preferences: str = ""
    places_per_day: Optional[int] = None
    pace: Optional[str] = None
    fill_meals: bool = True
    confirm: bool = False


class CustomItemRequest(BaseModel):
    name: str
    day_index: Optional[int] = None
    kind: str = "sight"
    dwell_min: Optional[int] = None
    note: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None


class DiffPreviewRequest(BaseModel):
    target_seq: Optional[int] = None
    day_index: Optional[int] = None


@router.post("/api/trips/{trip_id}/itinerary/days/{day_index}/regenerate")
def regenerate_day_route(trip_id: str, day_index: int, req: RegenerateDayRequest):
    try:
        with usage.attribute("itinerary", trip_id):
            return itinerary_agent.regenerate_day(
                trip_id,
                day_index,
                preferences=req.preferences,
                places_per_day=req.places_per_day,
                pace=req.pace,
                fill_meals=req.fill_meals,
                confirm=req.confirm,
            )
    except itinerary_agent.GenerateError as exc:
        raise HTTPException(400, str(exc))


@router.post("/api/trips/{trip_id}/itinerary/items/custom", status_code=201)
def add_custom_item_route(trip_id: str, req: CustomItemRequest):
    if itinerary.plan(trip_id) is None:
        raise HTTPException(404, "找不到這趟旅程")
    itinerary_versions.touch(trip_id, "edit")
    created = itinerary.add_item(
        trip_id,
        req.name,
        day_index=req.day_index,
        kind=req.kind,
        lat=req.lat,
        lon=req.lon,
        dwell_min=req.dwell_min,
        note=req.note,
        source="user",
    )
    if created is None:
        raise HTTPException(400, "地點名稱不能是空的")
    if created.get("error"):
        raise HTTPException(400, created["error"])
    if req.day_index is not None:
        itinerary.schedule_day(trip_id, req.day_index, optimise=False)
    return {"item": created}


@router.post("/api/trips/{trip_id}/itinerary/diff-preview")
def itinerary_diff_preview(trip_id: str, req: DiffPreviewRequest):
    res = itinerary.diff_preview(
        trip_id, target_seq=req.target_seq, day_index=req.day_index
    )
    return _check_result(res)
