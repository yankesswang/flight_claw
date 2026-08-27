"""HTTP surface for 匯率追蹤。

Same call as routes_plan / routes_trip：一個 router，而不是再往 api.py 疊 300 行。

路徑用 `/api/fx/tracked/{base}/{quote}` 兩段而不是 `JPY/TWD` 一段，是因為貨幣對
的自然寫法裡就有一條斜線；把它塞進單一路徑參數會逼每個呼叫端去 encode，然後在
某個忘記 encode 的地方變成 404。
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

try:
    from . import fx, fx_track, settings
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import fx
    import fx_track
    import settings

router = APIRouter(tags=["fx"])


class TrackCurrencyRequest(BaseModel):
    base: str
    quote: Optional[str] = None
    label: Optional[str] = None
    target_rate: Optional[float] = None
    budget_amount: Optional[float] = None
    backfill: bool = True


class UpdateCurrencyRequest(BaseModel):
    label: Optional[str] = None
    target_rate: Optional[float] = None
    budget_amount: Optional[float] = None
    on_target: Optional[bool] = None
    on_drop_pct: Optional[float] = None
    on_new_low: Optional[bool] = None
    on_cheap_pct: Optional[float] = None
    max_per_day: Optional[int] = None
    paused: Optional[bool] = None
    sort_order: Optional[int] = None


# ---------- 清單與分析 ----------

@router.get("/api/fx/tracked")
def tracked(window: int = fx_track.DEFAULT_WINDOW_DAYS, series: Optional[int] = 180):
    """匯率頁的主要請求：每組貨幣的設定 + 分析 + 走勢 + 通知條件，一次回完。"""
    return {
        "home_currency": settings.currency(),
        "items": fx_track.snapshot(window_days=window, series_days=series),
        "fx": fx.status(),
    }


@router.post("/api/fx/tracked", status_code=201)
def add_tracked(req: TrackCurrencyRequest):
    try:
        return fx_track.add_tracked(
            req.base, req.quote, label=req.label, target_rate=req.target_rate,
            budget_amount=req.budget_amount,
            backfill_range=fx_track.DEFAULT_BACKFILL_RANGE if req.backfill else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.patch("/api/fx/tracked/{base}/{quote}")
def update_tracked(base: str, quote: str, req: UpdateCurrencyRequest):
    try:
        return fx_track.update_tracked(f"{base}/{quote}", **req.model_dump(exclude_none=True))
    except KeyError:
        raise HTTPException(status_code=404, detail=f"沒有追蹤 {base}/{quote}")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/api/fx/tracked/{base}/{quote}")
def remove_tracked(base: str, quote: str, drop_history: bool = False):
    try:
        return fx_track.remove_tracked(f"{base}/{quote}", drop_history=drop_history)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"沒有追蹤 {base}/{quote}")


@router.get("/api/fx/analysis/{base}/{quote}")
def analysis(base: str, quote: str, window: int = fx_track.DEFAULT_WINDOW_DAYS,
             budget: Optional[float] = None):
    pair = f"{base}/{quote}"
    tracked_row = fx_track.get_tracked(pair) or {}
    return fx_track.analyze(
        pair, window_days=window,
        budget_amount=budget if budget is not None else tracked_row.get("budget_amount"),
        target_rate=tracked_row.get("target_rate"),
    )


@router.get("/api/fx/history/{base}/{quote}")
def history(base: str, quote: str, days: int = fx_track.DEFAULT_WINDOW_DAYS):
    pair = f"{base}/{quote}"
    return {"pair": pair, "days": days, "points": fx_track.series(pair, days=days)}


# ---------- 抓取 ----------

@router.post("/api/fx/refresh")
def refresh_all():
    """所有追蹤抓一次。UI 的「立即更新」，也是排程失敗時的手動補救。"""
    fx.refresh(force=True)
    return {"results": fx_track.capture_all()}


@router.post("/api/fx/refresh/{base}/{quote}")
def refresh_one(base: str, quote: str):
    return fx_track.capture(f"{base}/{quote}")


@router.post("/api/fx/backfill/{base}/{quote}")
def backfill(base: str, quote: str, range: str = Query(fx_track.DEFAULT_BACKFILL_RANGE)):
    return fx_track.backfill(f"{base}/{quote}", range_=range)


# ---------- 牌價與換算 ----------

@router.get("/api/fx/board")
def board(quote: Optional[str] = None):
    return fx_track.board(quote)


@router.get("/api/fx/convert")
def convert(amount: float, base: str = Query(..., alias="from"),
            quote: Optional[str] = Query(None, alias="to")):
    return fx_track.convert(amount, base, quote)


@router.get("/api/fx/currencies")
def currencies():
    """選單用的幣別清單，附本位幣 —— UI 不必自己維護一份會過期的複本。"""
    return {
        "home_currency": settings.currency(),
        "currencies": [
            {"code": code, "label": label, "flag": flag}
            for code, label, flag in fx_track.COMMON_CURRENCIES
        ],
    }


@router.get("/api/fx/status")
def status():
    return {"live": fx.status(), "tracking": fx_track.status()}
