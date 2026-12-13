"""API 用量帳本：一次付費呼叫記一列，而且記得**是誰叫的**。

這個模組補的是一個很具體的洞。花錢的地方一直都有紀錄 —— `maps_call_log` 逐筆
記了每次 Google 呼叫，`~/.arthur-digest/cost_log/flightclaw.jsonl` 逐筆記了每次
LLM 的 token —— 但那些紀錄回答不了唯一重要的那個問題：**這個月的錢是誰花的**。
maps 的帳只知道 endpoint，LLM 的帳連 endpoint 都沒有（每一列的 stage 都寫死成
`chat`，即使那次呼叫其實來自行程規劃）。於是「這個月多花了三塊美金」只能看到
總數，看不到是排程掃描在跑、還是自己昨晚在 AI 助理裡聊了兩小時。

所以這裡只做三件事：

1. **一張表 `api_usage`**，所有 vendor 共用。存的是 *用量*（呼叫次數、element
   數、token 數），不是金額。
2. **`actor`** —— 誰叫的。用 contextvar 從進入點往下傳，呼叫端不必一路傳參數。
3. **金額在讀取時才算**。跟 portal 的 digest 儀表板同一個決定：定價改了，歷史
   會跟著重算。存下來的數字是事實（token 數不會變），金額是推導值。

## 關於「估算」

這裡的金額**沒有一塊錢是帳單上抄下來的**，全部是「用量 × 單價表」。LLM 那部分
誤差很小（token 數是 API 回的，單價是公開的）；Composio / SerpApi 那部分則取決
於方案，方案換了就不準。所以每個 vendor 的單價都帶 `confidence`，而且都可以用
環境變數蓋掉 —— 跟 `costs.py` 對物價的處理是同一個原則：**估算要以資料的形式
被帶著走，而不是在頁尾放一行免責聲明。**
"""

from __future__ import annotations

import contextlib
import contextvars
from datetime import datetime, timedelta, timezone

from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

try:
    from .database import Base, get_session
    from .scripts.env_config import env_str
except ImportError:  # loaded via sys.path, which is how every entry point runs
    from database import Base, get_session
    from env_config import env_str


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------- 資料表 ----------


class ApiUsage(Base):
    """一次對外的付費呼叫。

    刻意不存金額。單價會變（換方案、模型降價），而 token 數與呼叫次數不會 ——
    存事實、算推導值，改價才有辦法回溯重算整段歷史。
    """

    __tablename__ = "api_usage"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)
    # 付錢給誰：openai / composio_maps / serpapi / amadeus …
    vendor: Mapped[str] = mapped_column(String, nullable=False, index=True)
    # 打了什麼：chat.completions / places.searchText / routes.matrix …
    operation: Mapped[str] = mapped_column(String, nullable=False)
    # 誰叫的。這一欄就是這張表存在的理由。
    actor: Mapped[str] = mapped_column(String, nullable=False, default="unknown", index=True)
    # 花在哪個對象上（trip_id、city code、chat session…）。可有可無。
    subject: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    model: Mapped[str | None] = mapped_column(String, nullable=True)
    # 計價單位的數量：呼叫數，或矩陣的 element 數 —— 兩者計價方式不同。
    units: Mapped[int] = mapped_column(Integer, default=1)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    ok: Mapped[int] = mapped_column(Integer, default=1)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


# ---------- 誰花的 ----------
#
# 進入點設定，底下所有 vendor client 自動歸戶。用 contextvar 而不是把 actor 一路
# 當參數傳，是因為中間隔了三四層（route → itinerary → maps.routes → client），
# 每一層都多一個只是為了轉交的參數，最後一定會有人忘記傳。

_actor: contextvars.ContextVar[str] = contextvars.ContextVar("flightclaw_actor", default="unknown")
_subject: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "flightclaw_actor_subject", default=None)

# 歸戶代號 → 人話。UI 不該顯示 `stay_scan`。
ACTOR_LABELS = {
    "chat": "AI 助理對話",
    "itinerary": "行程規劃（產生／重排）",
    "itinerary_view": "瀏覽行程（地圖、照片、實際路線）",
    "plan": "旅程規劃頁",
    "stay_search": "住宿搜尋（你按的）",
    "stay_scan": "住宿掃描（排程）",
    "flight_scan": "機票掃描（排程）",
    "daily_check": "每日追蹤刷新（排程）",
    "trip": "我的旅程",
    "nlq": "自然語言查詢",
    "unknown": "未歸戶",
}

# 哪些歸戶是機器自己跑的。UI 用這個把「我按的」跟「它自己跑掉的」分開 ——
# 對「為什麼這個月比較貴」來說，這是第一個要問的問題。
AUTOMATED_ACTORS = {"stay_scan", "flight_scan", "daily_check"}


def actor_label(actor: str | None) -> str:
    key = actor or "unknown"
    return ACTOR_LABELS.get(key, key)


def current_actor() -> str:
    return _actor.get()


@contextlib.contextmanager
def attribute(actor: str, subject: str | None = None):
    """在這個區塊裡發生的所有付費呼叫都算在 `actor` 頭上。

    巢狀時內層贏：`plan` 裡呼叫行程規劃，那幾次 LLM 應該算 `itinerary`。
    """
    token_a = _actor.set(actor)
    token_s = _subject.set(subject)
    try:
        yield
    finally:
        _actor.reset(token_a)
        _subject.reset(token_s)


@contextlib.contextmanager
def default_attribute(actor: str, subject: str | None = None):
    """只有在還沒有人歸戶的時候才歸戶 —— 給「被很多地方呼叫」的函式用。

    `stays.scan.search()` 是這個東西存在的理由：使用者在住宿頁按搜尋要算
    `stay_search`，但同一個函式也被 AI 助理當工具呼叫，那一次應該算在對話頭上。
    用 `attribute()` 會把對話的歸戶蓋掉，於是帳面上永遠看不到助理有多貴。
    """
    if _actor.get() != "unknown":
        yield
        return
    with attribute(actor, subject):
        yield


# ---------- 單價 ----------
#
# 全部 USD。LLM 是 per 1M tokens，其他是 per unit（unit 的定義各家不同，寫在
# `unit` 欄位裡讓 UI 講得出來）。每一項都可以用環境變數蓋掉，因為方案會換。

LLM_PRICING = {
    # OpenAI 公告價，per 1M tokens。
    "gpt-4o-mini":      {"input": 0.15,  "output": 0.60},
    "gpt-4o":           {"input": 2.50,  "output": 10.00},
    "gpt-4.1":          {"input": 2.00,  "output": 8.00},
    "gpt-4.1-mini":     {"input": 0.40,  "output": 1.60},
    "gpt-4.1-nano":     {"input": 0.10,  "output": 0.40},
    "o4-mini":          {"input": 1.10,  "output": 4.40},
    "gpt-5":            {"input": 1.25,  "output": 10.00},
    "gpt-5-mini":       {"input": 0.25,  "output": 2.00},
}

# vendor → 怎麼算錢。`confidence` 說的是「這個數字有多可信」：
#   high   = 公開單價，而且我們數得出計價單位（token）
#   medium = 公開單價，但攤到每次要看方案
#   low    = 只有方案價，攤下來的單價是推的
#
# `basis` 是這裡最容易記錯的一件事，所以寫成資料而不是留在腦子裡：
#   call = 一列一次錢，不管那次查了幾個 element
#   unit = 按 `units` 欄位計價
#
# 走 Composio 的地圖呼叫是 `call`。Google 直連是按 element 計價的，`units` 也
# 老老實實存著 element 數 —— 但我們付的是 Composio 的工具執行費，一次
# computeRouteMatrix 查 25 個 element 跟查 1 個，帳單上是同一個數字。拿
# element 去乘單價會把行程規劃的花費灌水好幾倍（實測是 $11.7 vs $2.1）。
VENDOR_PRICING = {
    "openai": {
        "label": "OpenAI",
        "kind": "tokens",
        "unit": "1M tokens",
        "confidence": "high",
        "note": "token 數由 API 回傳，單價為公告價。這是這頁上最準的一項。",
    },
    "composio_maps": {
        "label": "Composio → Google Maps",
        "kind": "per_unit",
        "basis": "call",
        "unit": "次工具執行",
        "usd": 0.005,
        "env": "FLIGHTCLAW_PRICE_COMPOSIO_CALL",
        "confidence": "low",
        "note": "Composio 按工具執行次數計價，單價依方案而定 —— "
                "這是全頁最不確定的一項，要準就把方案單價填進 "
                "FLIGHTCLAW_PRICE_COMPOSIO_CALL。",
    },
    "serpapi": {
        "label": "SerpApi（Google Hotels + 網頁搜尋）",
        "kind": "per_unit",
        "basis": "call",
        "unit": "次搜尋",
        "usd": 0.015,
        "env": "FLIGHTCLAW_PRICE_SERPAPI_SEARCH",
        "confidence": "medium",
        "note": "以 $75／5,000 次方案攤算，換方案要改這個數字。",
    },
    "amadeus": {
        "label": "Amadeus",
        "kind": "per_unit",
        "basis": "call",
        "unit": "次呼叫",
        "usd": 0.0,
        "env": "FLIGHTCLAW_PRICE_AMADEUS_CALL",
        "confidence": "low",
        "note": "test 環境免費，所以預設 0；接正式環境要填實際單價。",
    },
    "aerodatabox": {
        "label": "AeroDataBox（即時航班動態）",
        "kind": "per_unit",
        "basis": "call",
        "unit": "次查詢",
        "usd": 0.005,
        "env": "FLIGHTCLAW_PRICE_AERODATABOX_CALL",
        "confidence": "low",
        "note": "依 RapidAPI 方案估算每次查詢單價，實際依訂閱方案而定，可用 FLIGHTCLAW_PRICE_AERODATABOX_CALL 覆寫。",
    },
    "flightaware": {
        "label": "FlightAware AeroAPI（航班動態備援）",
        "kind": "per_unit",
        "basis": "call",
        "unit": "次查詢",
        "usd": 0.005,
        "env": "FLIGHTCLAW_PRICE_FLIGHTAWARE_CALL",
        "confidence": "low",
        "note": "依 AeroAPI Personal 方案估算每次查詢單價，可用 FLIGHTCLAW_PRICE_FLIGHTAWARE_CALL 覆寫。",
    },
    "tavily": {
        "label": "Tavily（旅遊即時搜尋）",
        "kind": "per_unit",
        "basis": "call",
        "unit": "次搜尋",
        "usd": 0.008,
        "env": "FLIGHTCLAW_PRICE_TAVILY_SEARCH",
        "confidence": "medium",
        "note": "以標準付費方案約 $0.008／次搜尋估算，可用 FLIGHTCLAW_PRICE_TAVILY_SEARCH 覆寫。",
    },
    "brave": {
        "label": "Brave Search（旅遊即時搜尋）",
        "kind": "per_unit",
        "basis": "call",
        "unit": "次搜尋",
        "usd": 0.005,
        "env": "FLIGHTCLAW_PRICE_BRAVE_SEARCH",
        "confidence": "medium",
        "note": "以 Brave Search API $5／1,000 次方案攤算，可用 FLIGHTCLAW_PRICE_BRAVE_SEARCH 覆寫。",
    },
    "firecrawl": {
        "label": "Firecrawl（網頁擷取）",
        "kind": "per_unit",
        "basis": "call",
        "unit": "次擷取",
        "usd": 0.01,
        "env": "FLIGHTCLAW_PRICE_FIRECRAWL_CALL",
        "confidence": "low",
        "note": "依 Firecrawl 付費方案攤算每次擷取成本，可用 FLIGHTCLAW_PRICE_FIRECRAWL_CALL 覆寫。",
    },
}


def _env_float(name: str, default: float) -> float:
    raw = env_str(name, "")
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def unit_price(vendor: str) -> float:
    """一個單位多少錢。tokens 類的 vendor 不走這條。"""
    spec = VENDOR_PRICING.get(vendor)
    if not spec or spec.get("kind") != "per_unit":
        return 0.0
    return _env_float(spec.get("env", ""), float(spec.get("usd", 0.0)))


def row_cost(vendor: str, model: str | None, units: int,
             input_tokens: int, output_tokens: int) -> float:
    """一列的錢。找不到定價就回 0 —— 寧可少報，也不要編一個數字出來。

    少報的部分不會被藏起來：`summary()` 會把「有用量但沒有定價」的 vendor 列進
    `unpriced`，讓畫面說得出「這裡還有一塊沒算到」。
    """
    spec = VENDOR_PRICING.get(vendor)
    if not spec:
        return 0.0
    if spec.get("kind") == "tokens":
        price = LLM_PRICING.get(model or "")
        if not price:
            return 0.0
        return (input_tokens / 1_000_000) * price["input"] + \
               (output_tokens / 1_000_000) * price["output"]
    billable = 1 if spec.get("basis", "call") == "call" else max(0, units)
    return unit_price(vendor) * billable


def is_priced(vendor: str, model: str | None) -> bool:
    spec = VENDOR_PRICING.get(vendor)
    if not spec:
        return False
    if spec.get("kind") == "tokens":
        return (model or "") in LLM_PRICING
    return unit_price(vendor) > 0


# ---------- 寫入 ----------


def record(vendor: str, operation: str, *, units: int = 1, model: str | None = None,
           input_tokens: int = 0, output_tokens: int = 0, ok: bool = True,
           error: str | None = None, actor: str | None = None,
           subject: str | None = None) -> None:
    """記一列。**記帳失敗絕不影響呼叫端** —— 這是帳本，不是業務邏輯。"""
    try:
        with get_session() as session:
            session.add(ApiUsage(
                at=_utcnow(),
                vendor=vendor,
                operation=operation,
                actor=actor or _actor.get(),
                subject=subject if subject is not None else _subject.get(),
                model=model,
                units=max(0, int(units or 0)),
                input_tokens=max(0, int(input_tokens or 0)),
                output_tokens=max(0, int(output_tokens or 0)),
                ok=1 if ok else 0,
                error=(error or None) if not ok else None,
            ))
            session.commit()
    except Exception:
        pass


# ---------- 讀出 ----------


def _bucket() -> dict:
    return {"usd": 0.0, "calls": 0, "units": 0, "failed": 0,
            "input_tokens": 0, "output_tokens": 0}


def _add(bucket: dict, row: ApiUsage, usd: float) -> None:
    bucket["usd"] += usd
    bucket["calls"] += 1
    bucket["units"] += row.units or 0
    bucket["input_tokens"] += row.input_tokens or 0
    bucket["output_tokens"] += row.output_tokens or 0
    if not row.ok:
        bucket["failed"] += 1


def _round_bucket(bucket: dict) -> dict:
    out = dict(bucket)
    out["usd"] = round(bucket["usd"], 4)
    return out


def summary(days: int = 30, *, recent_limit: int = 60,
            vendors: list[str] | None = None) -> dict:
    """整份儀表板要的東西，一次查完。

    只掃一次表然後在 Python 裡分組，而不是發五個 GROUP BY：這張表一個月大概幾千
    列，一次全撈遠比五趟 SQLite round-trip 便宜，而且金額是讀取時才算的 ——
    在 SQL 裡算就等於把定價寫進查詢。

    `vendors` 限定只看哪幾家。過濾放在這裡而不是前端，是因為總額、每日、歸戶
    全部從同一批列算出來 —— 前端自己挑列，五張表就會加總不起來。
    """
    days = max(1, min(int(days or 30), 365))
    since = _utcnow() - timedelta(days=days)

    with get_session() as session:
        query = session.query(ApiUsage).filter(ApiUsage.at >= since)
        if vendors:
            query = query.filter(ApiUsage.vendor.in_(vendors))
        rows = query.order_by(ApiUsage.at.desc()).all()

    totals = _bucket()
    by_actor: dict[str, dict] = {}
    by_vendor: dict[str, dict] = {}
    by_model: dict[str, dict] = {}
    by_operation: dict[str, dict] = {}
    by_subject: dict[str, dict] = {}
    daily: dict[str, dict] = {}
    # actor × vendor：一個歸戶點開之後要看得到「這筆錢是付給誰的」。
    actor_vendor: dict[str, dict[str, dict]] = {}
    unpriced: dict[str, dict] = {}

    for row in rows:
        usd = row_cost(row.vendor, row.model, row.units or 0,
                       row.input_tokens or 0, row.output_tokens or 0)
        actor = row.actor or "unknown"
        _add(totals, row, usd)
        _add(by_actor.setdefault(actor, _bucket()), row, usd)
        _add(by_vendor.setdefault(row.vendor, _bucket()), row, usd)
        _add(by_operation.setdefault(f"{row.vendor}:{row.operation}", _bucket()), row, usd)
        if row.model:
            _add(by_model.setdefault(row.model, _bucket()), row, usd)
        if row.subject:
            _add(by_subject.setdefault(f"{actor}|{row.subject}", _bucket()), row, usd)
        day = (row.at or _utcnow()).astimezone(timezone.utc).strftime("%Y-%m-%d")
        _add(daily.setdefault(day, _bucket()), row, usd)
        _add(actor_vendor.setdefault(actor, {}).setdefault(row.vendor, _bucket()), row, usd)
        if not is_priced(row.vendor, row.model):
            entry = unpriced.setdefault(row.vendor, {"vendor": row.vendor, "calls": 0,
                                                     "models": set()})
            entry["calls"] += 1
            if row.model:
                entry["models"].add(row.model)

    grand = totals["usd"] or 0.0

    def vendor_label(name: str) -> str:
        return (VENDOR_PRICING.get(name) or {}).get("label", name)

    actors = []
    for name, bucket in by_actor.items():
        vendor_rows = [
            dict(_round_bucket(b), vendor=v, label=vendor_label(v))
            for v, b in sorted(actor_vendor.get(name, {}).items(),
                               key=lambda kv: -kv[1]["usd"])
        ]
        actors.append(dict(
            _round_bucket(bucket),
            actor=name,
            label=actor_label(name),
            automated=name in AUTOMATED_ACTORS,
            share=round(bucket["usd"] / grand, 4) if grand else 0.0,
            vendors=vendor_rows,
        ))
    actors.sort(key=lambda a: -a["usd"])

    vendors_out = []
    for name, bucket in sorted(by_vendor.items(), key=lambda kv: -kv[1]["usd"]):
        spec = VENDOR_PRICING.get(name) or {}
        vendors_out.append(dict(
            _round_bucket(bucket),
            vendor=name,
            label=spec.get("label", name),
            unit=spec.get("unit"),
            basis=spec.get("basis"),
            confidence=spec.get("confidence", "low"),
            note=spec.get("note"),
            unit_usd=round(unit_price(name), 6) if spec.get("kind") == "per_unit" else None,
            share=round(bucket["usd"] / grand, 4) if grand else 0.0,
        ))

    subjects = [
        dict(_round_bucket(b), actor=k.split("|", 1)[0], label=actor_label(k.split("|", 1)[0]),
             subject=k.split("|", 1)[1])
        for k, b in sorted(by_subject.items(), key=lambda kv: -kv[1]["usd"])[:20]
    ]

    return {
        "ok": True,
        "days": days,
        "since": since.isoformat(),
        "totals": dict(_round_bucket(totals),
                       per_day=round(grand / days, 4),
                       projected_month=round(grand / days * 30, 4)),
        "by_actor": actors,
        "by_vendor": vendors_out,
        "by_model": [dict(_round_bucket(b), model=m)
                     for m, b in sorted(by_model.items(), key=lambda kv: -kv[1]["usd"])],
        "by_operation": [dict(_round_bucket(b), operation=o.split(":", 1)[1],
                              vendor=o.split(":", 1)[0])
                         for o, b in sorted(by_operation.items(), key=lambda kv: -kv[1]["usd"])[:20]],
        "by_subject": subjects,
        "daily": [dict(_round_bucket(b), date=d) for d, b in sorted(daily.items())],
        "recent": [{
            "at": (r.at or _utcnow()).isoformat(),
            "vendor": r.vendor,
            "vendor_label": vendor_label(r.vendor),
            "operation": r.operation,
            "actor": r.actor or "unknown",
            "actor_label": actor_label(r.actor),
            "subject": r.subject,
            "model": r.model,
            "units": r.units,
            "input_tokens": r.input_tokens,
            "output_tokens": r.output_tokens,
            "ok": bool(r.ok),
            "error": r.error,
            "usd": round(row_cost(r.vendor, r.model, r.units or 0,
                                  r.input_tokens or 0, r.output_tokens or 0), 6),
        } for r in rows[:recent_limit]],
        "unpriced": [{"vendor": v, "label": vendor_label(v), "calls": e["calls"],
                      "models": sorted(e["models"])}
                     for v, e in unpriced.items()],
        "pricing": pricing_table(),
    }


def pricing_table() -> dict:
    """畫面上「這些數字怎麼來的」那一段要用的東西。"""
    return {
        "llm": {model: dict(price) for model, price in LLM_PRICING.items()},
        "vendors": {
            name: {
                "label": spec.get("label", name),
                "kind": spec.get("kind"),
                "basis": spec.get("basis"),
                "unit": spec.get("unit"),
                "confidence": spec.get("confidence", "low"),
                "note": spec.get("note"),
                "usd": round(unit_price(name), 6) if spec.get("kind") == "per_unit" else None,
                "env": spec.get("env"),
            }
            for name, spec in VENDOR_PRICING.items()
        },
    }
