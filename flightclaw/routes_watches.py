"""Persistent targeted and flexible flight-watch API."""
from datetime import datetime
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing import Literal

try:
    from . import watches
except ImportError:
    import watches

router = APIRouter(prefix="/api/watches", tags=["flight watches"])


class FlexScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    origin: str = Field(default_factory=watches.settings.home_origin)
    destination: str
    anchor_date: str
    anchor_side: Literal["depart", "return"] = "depart"
    min_days: int = Field(default=3, ge=1, le=60)
    max_days: int = Field(default=10, ge=1, le=60)
    include_stay_band: bool = True
    verify_top_k: int = Field(default=3, ge=0, le=10)

    @model_validator(mode="after")
    def validate_fields(self):
        self.origin = self.origin.strip().upper()
        self.destination = self.destination.strip().upper()
        if not watches.airports.exists(self.origin):
            raise ValueError(f"未知出發機場：{self.origin}")
        if not watches.airports.exists(self.destination):
            raise ValueError(f"未知目的機場：{self.destination}")
        if self.origin == self.destination:
            raise ValueError("目的地不可與出發地相同")
        parsed = datetime.strptime(self.anchor_date, "%Y-%m-%d")
        if parsed.strftime("%Y-%m-%d") != self.anchor_date:
            raise ValueError("anchor_date 格式須為 YYYY-MM-DD")
        if self.min_days > self.max_days:
            raise ValueError("max_days 不可小於 min_days")
        return self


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


@router.post("/flex-scan")
def flex_scan(req: FlexScanRequest):
    try:
        return watches.anchor_flex_scan(
            req.origin,
            req.destination,
            req.anchor_date,
            req.anchor_side,
            req.min_days,
            req.max_days,
            include_stay_band=req.include_stay_band,
            verify_top_k=req.verify_top_k,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc))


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
