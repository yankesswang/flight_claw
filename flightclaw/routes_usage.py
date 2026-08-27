"""HTTP surface for API 花費。

跟 routes_fx / routes_plan 同一個判斷：一個 router，不是往 api.py 再疊。

只有讀取端點。單價不開放從 UI 改 —— 改單價會回溯重算整段歷史，那是一個「畫面
上按一下、上個月的帳就變了」的操作。要改就改環境變數，改動留在版本控制裡。
"""

from __future__ import annotations

from fastapi import APIRouter, Query

try:
    from . import usage
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import usage

router = APIRouter(tags=["usage"])


@router.get("/api/usage/summary")
def usage_summary(days: int = Query(30, ge=1, le=365),
                  recent: int = Query(60, ge=0, le=300),
                  vendors: str | None = Query(None)):
    """一頁儀表板要的全部東西。

    一個端點而不是五個：這頁的每張表都是同一批列的不同切法，分成五個端點只會
    讓它們在不同時間點各掃一次同一張表，然後在畫面上加總不起來。

    `vendors` 用逗號分隔（例如 `vendors=openai`）。UI 目前只算 LLM 的錢，
    所以帶著這個參數來 —— 過濾在後端做，五張表才加總得起來。
    """
    vendor_list = [v.strip() for v in vendors.split(",") if v.strip()] if vendors else None
    return usage.summary(days, recent_limit=recent, vendors=vendor_list)


@router.get("/api/usage/pricing")
def usage_pricing():
    """這些金額怎麼算出來的，連同每一項的可信度。

    單獨開一個端點是為了讓「數字怎麼來的」在畫面上可以獨立展開，而不是只在
    summary 的角落塞一行小字 —— 全部都是估算，讀的人有權看到算式。
    """
    return {"ok": True, "pricing": usage.pricing_table(),
            "actors": usage.ACTOR_LABELS,
            "automated_actors": sorted(usage.AUTOMATED_ACTORS)}
