"""Persistent targeted and flexible flight-watch API."""
from fastapi import APIRouter, HTTPException, Query
from typing import Literal

try:
    from . import watches
except ImportError:
    import watches

router = APIRouter(prefix="/api/watches", tags=["flight watches"])


@router.get("")
def list_watches():
    return watches.list_watches()


@router.get("/dashboard")
def dashboard(country: str | None = Query(default=None), trip_type: Literal["any", "oneway", "roundtrip"] = "any"):
    return watches.dashboard(country=country, trip_type=trip_type)


@router.get("/options")
def options():
    return {"countries": watches.airports.country_names(),
            "suggested_countries": ["日本", "韓國", "越南", "泰國"]}


@router.post("", status_code=201)
def create_watch(spec: watches.WatchSpec):
    return watches.save_watch(spec)


@router.put("/{watch_id}")
def update_watch(watch_id: str, spec: watches.WatchSpec):
    try:
        return watches.save_watch(spec, watch_id)
    except KeyError:
        raise HTTPException(404, "找不到追蹤")


@router.delete("/{watch_id}", status_code=204)
def delete_watch(watch_id: str):
    try:
        watches.delete_watch(watch_id)
    except KeyError:
        raise HTTPException(404, "找不到追蹤")
