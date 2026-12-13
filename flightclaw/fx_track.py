"""匯率追蹤：把「現在多少」變成「現在算便宜嗎」。

fx.py 回答的是換算：一張 40,000 日圓的機票折台幣多少，用的是哪一筆匯率、多舊。
它答不了旅行者真正會問的那一句 ——「**現在換日圓划算嗎**」—— 因為它沒有歷史，
只有此刻。

而這一段在整趟花費裡並不小。一趟東京行手上換 20 萬日圓，0.213 換到 0.195 就是
NT$3,600 的差距；那比大多數人熬夜搶到的機票折扣還多，而且不必跟任何人搶、也不
必等票價掉 —— 它只需要**知道現在在哪個位置**。這個 App 已經對機票和住宿做了同
一件事：記錄觀測、算出分布、說出今天落在哪裡。匯率是第三段，也是唯一一段可以
在出發前任何一天單獨行動的。

三個設計決定：

**一天一列。** 匯率日內的跳動對「要不要換錢」沒有意義，一年 250 個交易日的分布
才有。同一天重抓就覆蓋，所以手動按十次刷新不會把當天灌成十筆、把百分位變成自己
按出來的結果。

**方向固定成「1 base = ? quote」。** 使用者的問題永遠是同一句：「現在換日圓划算
嗎」。固定方向之後，數字愈小愈划算，整個模組不必再處理反向的語意。

**先講金額，再講百分比。** 「比近一年中位數低 1.8%」說服不了任何人；「這趟要換
的 20 萬日圓，現在換比中位數省 NT$3,120」可以。所以每組貨幣可以填一個預算金額，
所有分析都會用它把百分比翻譯成錢。

歷史從哪裡來：Yahoo Finance 的 chart 端點一次給得出好幾年的日收盤（免金鑰），
所以新增一組貨幣時直接回填兩年，第一天就有分布可用，而不是「請先追蹤三個月」。
抓不到的冷門貨幣對，退回用 fx.py 的 TWD 牌價做交叉匯率 —— 只有當下、沒有歷史，
而且會標記成 `cross`，因為那和一筆真的收盤價不是同一種東西。
"""

from __future__ import annotations

import json as _json
import math
import os
import statistics
import urllib.request
from datetime import date, datetime, timedelta, timezone

try:
    from . import fx, notify, settings
    from .alerts import Decision
    from .database import FxRateHistory, TrackedCurrency, get_session
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import fx
    import notify
    import settings
    from alerts import Decision
    from database import FxRateHistory, TrackedCurrency, get_session

YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
# Yahoo 對沒帶 UA 的請求會回 429。這個字串沒有要假裝成別人，只是要有一個。
_UA = "Mozilla/5.0 (compatible; flightclaw/1.0; +https://github.com/)"

# 回填長度。兩年蓋得到一次完整的季節循環外加一次趨勢反轉，足以判斷「現在算低嗎」；
# 拉到十年反而會讓早就回不去的舊價位一直把百分位往上頂。
DEFAULT_BACKFILL_RANGE = "2y"
# 分析窗口：問「現在划算嗎」時，人心裡比的是最近一年，不是史上最低。
DEFAULT_WINDOW_DAYS = 365
# 少於這個樣本數就只給結論不給信心 —— 十筆資料算出來的「近一年最低」是巧合。
MIN_SAMPLES_STRONG = 180
MIN_SAMPLES_USABLE = 60
# 低於這個樣本數時自動補回填：新增的幣別、以及被刪掉歷史又加回來的幣別。
BACKFILL_WHEN_UNDER = 30

# 匯率沒有週末。連續兩天沒有新資料是正常的（週六日），四天沒有就是壞了。
STALE_AFTER_DAYS = 4

# 百分位分界。低 = 便宜 = 值得換。
BAND_CHEAP = 10.0
BAND_GOOD = 30.0
BAND_NEUTRAL = 70.0

VERDICTS = {
    "CHEAP": ("換匯時機佳", "近一年最低的一成，這是會後悔沒換的位置"),
    "GOOD": ("偏低，可以分批換", "比多數日子便宜，但還不是極端值"),
    "NEUTRAL": ("普通，沒有優勢", "落在中間帶，換或不換差別不大"),
    "EXPENSIVE": ("偏貴，能等就等", "近一年裡偏高的位置，非必要不必急著換"),
}

# UI 幣別選單。不是全世界的貨幣，是這個 App 的航線真的會去的地方 —— 一份 160 種
# 貨幣的下拉選單只會讓人找不到日圓。
COMMON_CURRENCIES = [
    ("JPY", "日圓", "🇯🇵"),
    ("USD", "美元", "🇺🇸"),
    ("EUR", "歐元", "🇪🇺"),
    ("KRW", "韓元", "🇰🇷"),
    ("HKD", "港幣", "🇭🇰"),
    ("SGD", "新加坡幣", "🇸🇬"),
    ("THB", "泰銖", "🇹🇭"),
    ("VND", "越南盾", "🇻🇳"),
    ("MYR", "馬來西亞令吉", "🇲🇾"),
    ("PHP", "菲律賓披索", "🇵🇭"),
    ("IDR", "印尼盾", "🇮🇩"),
    ("CNY", "人民幣", "🇨🇳"),
    ("GBP", "英鎊", "🇬🇧"),
    ("CHF", "瑞士法郎", "🇨🇭"),
    ("AUD", "澳幣", "🇦🇺"),
    ("NZD", "紐西蘭幣", "🇳🇿"),
    ("CAD", "加幣", "🇨🇦"),
    ("TRY", "土耳其里拉", "🇹🇷"),
    ("TWD", "新台幣", "🇹🇼"),
]
_CURRENCY_LABEL = {code: label for code, label, _ in COMMON_CURRENCIES}
_CURRENCY_FLAG = {code: flag for code, _, flag in COMMON_CURRENCIES}

# 每組貨幣的通知預設值。對齊 alerts.DEFAULTS 的命名，UI 才能沿用同一個編輯器。
DEFAULTS = {
    "on_target": True,
    "on_drop_pct": None,
    "on_new_low": False,
    "on_cheap_pct": BAND_CHEAP,
    "max_per_day": 1,
    "paused": False,
}

TIER_TARGET = 3
TIER_CHEAP = 2
TIER_NEW_LOW = 1
TIER_DROP = 1

_UNSET = object()


# ---------- 基本型別 ----------

def _now() -> datetime:
    return datetime.now(timezone.utc)


def label_for(code: str) -> str:
    return _CURRENCY_LABEL.get(code.upper(), code.upper())


def flag_for(code: str) -> str:
    return _CURRENCY_FLAG.get(code.upper(), "🏳️")


def home_currency() -> str:
    return settings.currency()


def pair_id(base: str, quote: str | None = None) -> str:
    quote = (quote or home_currency()).upper()
    return f"{base.upper()}/{quote}"


def parse_pair(pair: str) -> tuple[str, str]:
    """"JPY/TWD" → ("JPY", "TWD")。也接受 "JPY-TWD"，因為它會走網址路徑。"""
    raw = (pair or "").replace("-", "/").upper().strip()
    if "/" not in raw:
        raise ValueError(f"無法解析的貨幣對：{pair!r}")
    base, quote = raw.split("/", 1)
    base, quote = base.strip(), quote.strip()
    if len(base) != 3 or len(quote) != 3:
        raise ValueError(f"貨幣代碼必須是三個字母：{pair!r}")
    return base, quote


def yahoo_symbol(base: str, quote: str) -> str:
    return f"{base.upper()}{quote.upper()}=X"


# ---------- 抓取 ----------

def _fetch_yahoo(url: str, timeout: int = 12) -> dict:
    """Live Yahoo Finance JSON fetch, fail-closed under `FLIGHTCLAW_TEST_MODE=1`."""
    if os.environ.get("FLIGHTCLAW_TEST_MODE") == "1":
        raise RuntimeError("blocked live Yahoo FX fetch in test mode")
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return _json.loads(resp.read())


def _http_json(url: str, timeout: int = 12) -> dict:
    return _fetch_yahoo(url, timeout=timeout)


def fetch_yahoo_series(base: str, quote: str, range_: str = DEFAULT_BACKFILL_RANGE) -> dict:
    """一次拿回這組貨幣的日收盤序列。回傳 {points, latest, symbol}。

    Yahoo 的時間戳是交易所當地時間的開盤秒數。用本機時區去解讀它，在台北會把
    倫敦時間的匯率整整推後一天 —— 同樣的坑在這個專案的財報日期上出現過一次，
    所以這裡明確地用 meta.gmtoffset 換算成交易所當地日期，不碰本機時區。
    """
    symbol = yahoo_symbol(base, quote)
    data = _http_json(f"{YAHOO_CHART.format(symbol=symbol)}?range={range_}&interval=1d")
    chart = (data or {}).get("chart") or {}
    if chart.get("error"):
        raise RuntimeError(f"Yahoo 回覆錯誤：{chart['error']}")
    results = chart.get("result") or []
    if not results:
        raise RuntimeError(f"{symbol} 查無資料")
    result = results[0]
    meta = result.get("meta") or {}
    offset = int(meta.get("gmtoffset") or 0)
    stamps = result.get("timestamp") or []
    closes = ((result.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []

    points: list[tuple[str, float]] = []
    for ts, close in zip(stamps, closes):
        if close is None or close <= 0:
            continue  # 休市日 Yahoo 也會給一格，值是 null
        day = datetime.fromtimestamp(ts + offset, tz=timezone.utc).date().isoformat()
        points.append((day, float(close)))
    points.sort(key=lambda item: item[0])

    latest = meta.get("regularMarketPrice")
    return {
        "symbol": symbol,
        "points": points,
        "latest": float(latest) if latest else (points[-1][1] if points else None),
        "latest_date": (
            datetime.fromtimestamp(int(meta["regularMarketTime"]) + offset, tz=timezone.utc)
            .date().isoformat()
            if meta.get("regularMarketTime") else (points[-1][0] if points else None)
        ),
        "fifty_two_week_high": meta.get("fiftyTwoWeekHigh"),
        "fifty_two_week_low": meta.get("fiftyTwoWeekLow"),
    }


def cross_rate(base: str, quote: str) -> float | None:
    """用 fx.py 的 TWD 牌價換算的交叉匯率 —— 只有當下，沒有歷史。

    冷門貨幣對（例如 THB/KRW）Yahoo 未必有；與其讓那組貨幣完全不能追蹤，不如給
    一個當下的數字並標記成 `cross`。它足以回答「大概多少」，不足以宣稱是收盤價，
    所以來源必須跟著寫進資料列。
    """
    base, quote = base.upper(), quote.upper()
    table = fx.rates()  # 1 foreign = X TWD
    twd_per_base = 1.0 if base == "TWD" else table.get(base)
    twd_per_quote = 1.0 if quote == "TWD" else table.get(quote)
    if not twd_per_base or not twd_per_quote:
        return None
    return twd_per_base / twd_per_quote


# ---------- 歷史存取 ----------

def upsert_rate(pair: str, day: str, rate: float, source: str,
                overwrite: bool = True) -> str:
    """寫入一天的匯率。回傳 "created" / "updated" / "skipped"。"""
    with get_session() as session:
        row = (
            session.query(FxRateHistory)
            .filter(FxRateHistory.pair == pair, FxRateHistory.date == day)
            .first()
        )
        if row is None:
            session.add(FxRateHistory(pair=pair, date=day, rate=float(rate),
                                      source=source, captured_at=_now()))
            session.commit()
            return "created"
        if not overwrite:
            return "skipped"
        row.rate = float(rate)
        row.source = source
        row.captured_at = _now()
        session.commit()
        return "updated"


def record_series(pair: str, points, source: str, overwrite: bool = False) -> dict:
    """回填一段序列。預設**只補洞**：回填不覆寫已經記下的觀測。

    理由跟機票的 provenance 一樣：今天這一列是今天真的抓到的即時價，Yahoo 的
    當日「收盤」在收盤前只是盤中價。補洞不會有這個問題，覆寫會。
    """
    created = updated = skipped = 0
    for day, rate in points:
        outcome = upsert_rate(pair, day, rate, source, overwrite=overwrite)
        created += outcome == "created"
        updated += outcome == "updated"
        skipped += outcome == "skipped"
    return {"created": created, "updated": updated, "skipped": skipped}


def series(pair: str, days: int | None = None, now: datetime | None = None) -> list[dict]:
    """這組貨幣的歷史，由舊到新。`days` 是日曆天，不是筆數。"""
    query_filter = [FxRateHistory.pair == pair]
    if days:
        cutoff = ((now or _now()).date() - timedelta(days=days)).isoformat()
        query_filter.append(FxRateHistory.date >= cutoff)
    with get_session() as session:
        rows = (
            session.query(FxRateHistory)
            .filter(*query_filter)
            .order_by(FxRateHistory.date)
            .all()
        )
        return [{"date": row.date, "rate": row.rate, "source": row.source} for row in rows]


def sample_count(pair: str) -> int:
    with get_session() as session:
        return session.query(FxRateHistory).filter(FxRateHistory.pair == pair).count()


def latest_point(pair: str) -> dict | None:
    with get_session() as session:
        row = (
            session.query(FxRateHistory)
            .filter(FxRateHistory.pair == pair)
            .order_by(FxRateHistory.date.desc())
            .first()
        )
        if row is None:
            return None
        return {"date": row.date, "rate": row.rate, "source": row.source}


# ---------- 追蹤清單 ----------

def _serialize(row: TrackedCurrency) -> dict:
    return {
        "pair": row.id,
        "base": row.base,
        "quote": row.quote,
        "label": row.label or label_for(row.base),
        "flag": flag_for(row.base),
        "target_rate": row.target_rate,
        "budget_amount": row.budget_amount,
        "on_target": bool(row.on_target),
        "on_drop_pct": row.on_drop_pct,
        "on_new_low": bool(row.on_new_low),
        "on_cheap_pct": row.on_cheap_pct,
        "max_per_day": row.max_per_day if row.max_per_day is not None else 1,
        "paused": bool(row.paused),
        "sort_order": row.sort_order or 0,
        "added_at": row.added_at.isoformat() if row.added_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def list_tracked() -> list[dict]:
    with get_session() as session:
        rows = (
            session.query(TrackedCurrency)
            .order_by(TrackedCurrency.sort_order, TrackedCurrency.id)
            .all()
        )
        return [_serialize(row) for row in rows]


def get_tracked(pair: str) -> dict | None:
    base, quote = parse_pair(pair)
    with get_session() as session:
        row = session.get(TrackedCurrency, f"{base}/{quote}")
        return _serialize(row) if row else None


def add_tracked(base: str, quote: str | None = None, label: str | None = None,
                target_rate: float | None = None, budget_amount: float | None = None,
                backfill_range: str | None = DEFAULT_BACKFILL_RANGE) -> dict:
    """新增一組追蹤，並立刻回填歷史。

    回填不是可有可無的加分項：沒有歷史的匯率頁只能顯示一個數字，而一個數字正是
    使用者打開這個頁面之前就已經有的東西。抓不到就照樣建立（至少會記錄從今天起
    的觀測），但會把失敗原因回報出來，而不是假裝成功。
    """
    base = base.upper().strip()
    quote = (quote or home_currency()).upper().strip()
    if base == quote:
        raise ValueError("兩邊是同一種貨幣，沒有匯率可以追蹤")
    pid = f"{base}/{quote}"

    with get_session() as session:
        row = session.get(TrackedCurrency, pid)
        created = row is None
        if row is None:
            order = (session.query(TrackedCurrency).count() or 0)
            row = TrackedCurrency(
                id=pid, base=base, quote=quote, label=label or label_for(base),
                on_target=int(DEFAULTS["on_target"]),
                on_drop_pct=DEFAULTS["on_drop_pct"],
                on_new_low=int(DEFAULTS["on_new_low"]),
                on_cheap_pct=DEFAULTS["on_cheap_pct"],
                max_per_day=DEFAULTS["max_per_day"],
                paused=int(DEFAULTS["paused"]),
                sort_order=order,
            )
            session.add(row)
        if label is not None:
            row.label = label
        if target_rate is not None:
            row.target_rate = float(target_rate) or None
        if budget_amount is not None:
            row.budget_amount = float(budget_amount) or None
        session.commit()
        payload = _serialize(row)

    payload["created"] = created
    if backfill_range:
        payload["backfill"] = backfill(pid, range_=backfill_range)
    return payload


def update_tracked(pair: str, **fields) -> dict:
    """改一組追蹤的目標／預算／通知條件。未給的欄位不動。"""
    base, quote = parse_pair(pair)
    pid = f"{base}/{quote}"
    numeric_or_none = {"target_rate", "budget_amount", "on_drop_pct", "on_cheap_pct"}
    with get_session() as session:
        row = session.get(TrackedCurrency, pid)
        if row is None:
            raise KeyError(pid)
        for key, value in fields.items():
            if value is None or not hasattr(row, key):
                continue
            if key in numeric_or_none:
                # 0 或負數一律代表「這個條件不要」，存 NULL 而不是 0 —— 一個
                # target_rate=0 會讓「低於目標價」永遠不成立，看起來像壞掉。
                number = float(value)
                setattr(row, key, number if number > 0 else None)
            elif key in ("on_target", "on_new_low", "paused"):
                setattr(row, key, 1 if value else 0)
            elif key == "max_per_day":
                row.max_per_day = max(0, int(value))
            elif key in ("label", "sort_order"):
                setattr(row, key, value)
        row.updated_at = _now()
        session.commit()
        return _serialize(row)


def remove_tracked(pair: str, drop_history: bool = False) -> dict:
    """取消追蹤。預設**留著歷史**：重新加回來時分布還在。"""
    base, quote = parse_pair(pair)
    pid = f"{base}/{quote}"
    with get_session() as session:
        row = session.get(TrackedCurrency, pid)
        if row is None:
            raise KeyError(pid)
        session.delete(row)
        removed_rows = 0
        if drop_history:
            removed_rows = (
                session.query(FxRateHistory)
                .filter(FxRateHistory.pair == pid)
                .delete(synchronize_session=False)
            )
        session.commit()
    return {"pair": pid, "removed": True, "history_rows_deleted": removed_rows}


# ---------- 抓取與回填 ----------

def backfill(pair: str, range_: str = DEFAULT_BACKFILL_RANGE) -> dict:
    base, quote = parse_pair(pair)
    pid = f"{base}/{quote}"
    try:
        payload = fetch_yahoo_series(base, quote, range_)
    except Exception as exc:
        return {"pair": pid, "ok": False, "error": str(exc), "created": 0}
    stats = record_series(pid, payload["points"], "yahoo_backfill", overwrite=False)
    return {
        "pair": pid, "ok": True, "symbol": payload["symbol"],
        "points": len(payload["points"]), **stats,
    }


def ensure_history(pair: str, minimum: int = BACKFILL_WHEN_UNDER) -> dict | None:
    """樣本太少就自動回填。分布是這個功能的全部，樣本不足時它什麼也證明不了。"""
    if sample_count(pair) >= minimum:
        return None
    return backfill(pair)


def capture(pair: str, now: datetime | None = None) -> dict:
    """抓一次現在的匯率，寫成「今天」那一列（覆寫同日舊值）。

    先問 Yahoo，因為它給的是真的市場報價；失敗才用 fx.py 的牌價做交叉匯率，並且
    把來源標成 `cross`，讓之後任何一次分析都還能分辨這一列的成色。
    """
    base, quote = parse_pair(pair)
    pid = f"{base}/{quote}"
    today = (now or _now()).date().isoformat()

    try:
        payload = fetch_yahoo_series(base, quote, "5d")
        rate = payload["latest"]
        day = payload.get("latest_date") or today
        if rate:
            outcome = upsert_rate(pid, day, rate, "yahoo", overwrite=True)
            # 週末抓到的是週五收盤：一併補上序列裡缺的那幾天，成本是零。
            record_series(pid, payload["points"], "yahoo_backfill", overwrite=False)
            return {"pair": pid, "ok": True, "rate": rate, "date": day,
                    "source": "yahoo", "outcome": outcome}
        error = "Yahoo 沒有回報價格"
    except Exception as exc:
        error = str(exc)

    rate = cross_rate(base, quote)
    if rate:
        outcome = upsert_rate(pid, today, rate, "cross", overwrite=True)
        return {"pair": pid, "ok": True, "rate": rate, "date": today,
                "source": "cross", "outcome": outcome, "fallback_reason": error}
    return {"pair": pid, "ok": False, "error": error}


def capture_all(now: datetime | None = None) -> list[dict]:
    """排程用：每一組追蹤抓一次，順便把樣本不足的補回來。"""
    results = []
    for tracked in list_tracked():
        pid = tracked["pair"]
        filled = ensure_history(pid)
        result = capture(pid, now=now)
        if filled:
            result["backfilled"] = filled
        results.append(result)
    return results


# ---------- 分析 ----------

def _pick_earlier(rows: list[dict], target_day: str) -> dict | None:
    """離 target_day 最近、但不晚於它的那一列（週末與假日沒有報價）。"""
    candidates = [row for row in rows if row["date"] <= target_day]
    return candidates[-1] if candidates else None


def _volatility(rows: list[dict]) -> float | None:
    """近期日變動幅度的標準差（%）—— 「這個幣最近有多會跳」。"""
    changes = []
    for prev, curr in zip(rows, rows[1:]):
        if prev["rate"]:
            changes.append((curr["rate"] - prev["rate"]) / prev["rate"] * 100)
    if len(changes) < 5:
        return None
    return round(statistics.pstdev(changes), 3)


def analyze(pair: str, window_days: int = DEFAULT_WINDOW_DAYS,
            budget_amount: float | None = None, target_rate: float | None = None,
            now: datetime | None = None) -> dict:
    """這組貨幣現在的位置，以及那個位置值多少錢。

    回傳的形狀刻意跟 advice.build_price_advice 一致：一個結論、一組證據、一句
    人話。差別只在它講的是匯率，而證據裡多了一項「用你的預算換算成金額」。
    """
    now = now or _now()
    base, quote = parse_pair(pair)
    pid = f"{base}/{quote}"
    rows = series(pid, days=window_days, now=now)
    today = now.date().isoformat()

    if not rows:
        return {
            "pair": pid, "base": base, "quote": quote,
            "action": "UNKNOWN", "verdict": "尚無資料",
            "verdict_note": "還沒有任何匯率紀錄，先按一次「立即更新」或等排程回填。",
            "confidence": "LOW", "samples": 0,
            "current": None, "current_date": None, "stale": True,
            "stats": {}, "changes": {}, "target": None, "budget": None,
            "summary": "尚無匯率紀錄。",
        }

    rates = [row["rate"] for row in rows]
    current_row = rows[-1]
    current = current_row["rate"]
    low, high = min(rates), max(rates)
    med = statistics.median(rates)
    samples = len(rates)

    # 百分位由低到高：0 = 這段期間最便宜。愈低愈值得換。
    at_or_below = sum(1 for rate in rates if rate <= current)
    percentile = round(at_or_below / samples * 100, 1)
    rank = sorted(rates).index(current) + 1 if current in rates else None
    cheaper_than_pct = round(100 - percentile, 1)

    age_days = (date.fromisoformat(today) - date.fromisoformat(current_row["date"])).days
    stale = age_days > STALE_AFTER_DAYS

    def _change(days: int) -> dict | None:
        ref_day = (date.fromisoformat(current_row["date"]) - timedelta(days=days)).isoformat()
        ref = _pick_earlier(rows, ref_day)
        if not ref or not ref["rate"]:
            return None
        diff_pct = (current - ref["rate"]) / ref["rate"] * 100
        return {"days": days, "from": ref["rate"], "from_date": ref["date"],
                "pct": round(diff_pct, 2)}

    changes = {key: value for key, value in {
        "d7": _change(7), "d30": _change(30), "d90": _change(90),
    }.items() if value}

    median_30 = statistics.median(
        [row["rate"] for row in rows if row["date"] >= (
            date.fromisoformat(current_row["date"]) - timedelta(days=30)).isoformat()]
    ) if samples > 1 else current

    if samples >= MIN_SAMPLES_STRONG:
        confidence = "HIGH"
    elif samples >= MIN_SAMPLES_USABLE:
        confidence = "MEDIUM"
    else:
        confidence = "LOW"

    if percentile <= BAND_CHEAP:
        action = "CHEAP"
    elif percentile <= BAND_GOOD:
        action = "GOOD"
    elif percentile <= BAND_NEUTRAL:
        action = "NEUTRAL"
    else:
        action = "EXPENSIVE"
    verdict, verdict_note = VERDICTS[action]
    if confidence == "LOW":
        verdict_note += f"（只有 {samples} 筆觀測，還不夠下結論）"

    target_block = None
    if target_rate:
        gap_pct = (current - target_rate) / target_rate * 100
        target_block = {
            "rate": target_rate,
            "hit": current <= target_rate,
            "gap_pct": round(gap_pct, 2),
            "gap": round(current - target_rate, 6),
            # 目標訂在近一年沒出現過的價位是「永遠不會通知」的另一種寫法。
            "seen_in_window": any(rate <= target_rate for rate in rates),
        }

    budget_block = None
    if budget_amount:
        budget_block = {
            "amount": budget_amount,
            "quote_now": round(current * budget_amount),
            "vs_median": round((med - current) * budget_amount),
            "vs_median_30d": round((median_30 - current) * budget_amount),
            "vs_year_high": round((high - current) * budget_amount),
            "vs_year_low": round((low - current) * budget_amount),
            "per_1pct": round(current * budget_amount * 0.01),
        }

    return {
        "pair": pid, "base": base, "quote": quote,
        "action": action, "verdict": verdict, "verdict_note": verdict_note,
        "confidence": confidence, "samples": samples,
        "window_days": window_days,
        "current": current, "current_date": current_row["date"],
        "current_source": current_row.get("source"),
        "age_days": age_days, "stale": stale,
        "percentile": percentile, "cheaper_than_pct": cheaper_than_pct, "rank": rank,
        "stats": {
            "low": low, "high": high, "median": med, "median_30d": median_30,
            "range_pct": round((high - low) / low * 100, 2) if low else None,
            "volatility_30d": _volatility(rows[-31:]),
            "first_date": rows[0]["date"], "last_date": current_row["date"],
        },
        "changes": changes,
        "target": target_block,
        "budget": budget_block,
        "summary": _summary(pid, base, quote, current, percentile, cheaper_than_pct,
                            rank, samples, changes, budget_block, target_block, stale,
                            age_days),
    }


def _fmt_rate(rate: float) -> str:
    """匯率的有效位數差三個數量級：0.0244（韓元）和 32.1（美元）不能同一套格式。"""
    if rate >= 100:
        return f"{rate:,.2f}"
    if rate >= 1:
        return f"{rate:.4f}".rstrip("0").rstrip(".")
    return f"{rate:.6f}".rstrip("0").rstrip(".")


def _fmt_money(amount: float, quote: str) -> str:
    symbol = "NT$" if quote == "TWD" else f"{quote} "
    return f"{symbol}{abs(round(amount)):,}"


def _summary(pair, base, quote, current, percentile, cheaper_than_pct, rank, samples,
             changes, budget, target, stale, age_days) -> str:
    """一句話講完位置、方向與金額 —— 卡片上唯一一定會被讀完的那行字。"""
    parts = [f"1 {base} = {_fmt_rate(current)} {quote}"]
    if samples >= MIN_SAMPLES_USABLE and rank:
        parts.append(f"是近一年 {samples} 次觀測中的第 {rank} 低（比 {cheaper_than_pct:.0f}% 的日子便宜）")
    elif rank:
        parts.append(f"目前只有 {samples} 筆觀測，暫時排第 {rank} 低")
    change30 = changes.get("d30")
    if change30:
        direction = "低" if change30["pct"] < 0 else "高"
        parts.append(f"比 30 天前{direction} {abs(change30['pct']):.1f}%")
    if budget and budget["vs_median"]:
        verb = "省" if budget["vs_median"] > 0 else "多花"
        parts.append(
            f"換 {budget['amount']:,.0f} {base} 比近一年中位數{verb} {_fmt_money(budget['vs_median'], quote)}"
        )
    if target and target["hit"]:
        parts.append(f"已低於你設定的 {_fmt_rate(target['rate'])}")
    line = "；".join(parts) + "。"
    if stale:
        line += f"（資料已 {age_days} 天沒更新）"
    return line


def downsample(rows: list[dict], max_points: int = 120) -> list[dict]:
    """給走勢圖用的抽樣：保留形狀、丟掉畫不出來的解析度。

    一年 260 個點畫在 240px 寬的小圖上，多出來的每一個點都只是傳輸成本。最後一
    筆一定保留 —— 圖的右端就是「現在」，抽樣把它抽掉的話整張圖就在說謊。
    """
    if len(rows) <= max_points:
        return rows
    step = math.ceil(len(rows) / max_points)
    sampled = rows[::step]
    if sampled[-1] is not rows[-1]:
        sampled.append(rows[-1])
    return sampled


def snapshot(pair: str | None = None, window_days: int = DEFAULT_WINDOW_DAYS,
             series_days: int | None = None) -> list[dict]:
    """追蹤清單 + 每組的分析（可選走勢），一次回完 —— 匯率頁只打這一支。

    走勢一起回，是因為每張卡片都要畫一條線：分成 N+1 個請求的話，卡片會先出現
    再一張張跳出圖，而那是一個沒必要的閃爍。
    """
    tracked = [row for row in list_tracked() if pair is None or row["pair"] == pair]
    out = []
    for row in tracked:
        analysis = analyze(
            row["pair"], window_days=window_days,
            budget_amount=row.get("budget_amount"), target_rate=row.get("target_rate"),
        )
        item = {**row, "analysis": analysis, "rule_text": describe(row)}
        if series_days:
            item["series"] = downsample(series(row["pair"], days=series_days))
        out.append(item)
    return out


# ---------- 換算 ----------

def convert(amount: float, base: str, quote: str | None = None) -> dict:
    """把一筆金額換成另一種貨幣，並附上「現在換划不划算」。

    這不是又一個線上換算器：差別在於它同時回答第二個問題。單純的換算網站告訴你
    20 萬日圓等於多少台幣；這裡還會說那個數字在近一年裡站在哪個位置。
    """
    base = base.upper()
    quote = (quote or home_currency()).upper()
    if base == quote:
        return {"amount": amount, "base": base, "quote": quote, "rate": 1.0,
                "converted": amount, "source": "identity", "analysis": None}

    pid = f"{base}/{quote}"
    point = latest_point(pid)
    source = point["source"] if point else None
    rate = point["rate"] if point else None
    if rate is None or (point and point["date"] < (
            _now().date() - timedelta(days=STALE_AFTER_DAYS)).isoformat()):
        live = capture(pid) if get_tracked(pid) else None
        if live and live.get("ok"):
            rate, source = live["rate"], live["source"]
        else:
            rate, source = cross_rate(base, quote), "cross"

    if rate is None:
        return {"amount": amount, "base": base, "quote": quote, "rate": None,
                "converted": None, "source": "unknown", "analysis": None}

    analysis = analyze(pid, budget_amount=amount) if sample_count(pid) else None
    return {
        "amount": amount, "base": base, "quote": quote, "rate": rate,
        "converted": round(amount * rate, 2), "source": source,
        "rate_date": point["date"] if point else None,
        "analysis": analysis,
    }


def board(quote: str | None = None, now: datetime | None = None) -> dict:
    """所有常用貨幣對本位幣的牌價 —— 追蹤清單以外的那一張總表。

    有追蹤（因而有市場收盤價）的貨幣，這裡就用**同一個數字**，不另外算一次交叉
    匯率。原因很無聊但很重要：同一個畫面上，卡片寫 0.1979、下面的表寫 0.2002，
    使用者不會覺得「這是兩個來源」，只會覺得「這個 App 算錯了」—— 而在 1% 就是
    幾千塊的事情上，那個懷疑是對的。

    其餘的貨幣只有 fx.py 的每日 TWD 牌價可用，標成 `cross`，UI 會說明差異。
    """
    quote = (quote or home_currency()).upper()
    fresh_before = ((now or _now()).date() - timedelta(days=STALE_AFTER_DAYS)).isoformat()
    table = fx.rates()
    twd_per_quote = 1.0 if quote == "TWD" else table.get(quote)
    rows = []
    for code, label, flag in COMMON_CURRENCIES:
        if code == quote:
            continue
        pair = f"{code}/{quote}"
        point = latest_point(pair)
        if point and point["date"] >= fresh_before:
            rate, source, as_of = point["rate"], point["source"], point["date"]
        else:
            twd_per_base = 1.0 if code == "TWD" else table.get(code)
            if not twd_per_base or not twd_per_quote:
                continue
            rate, source, as_of = twd_per_base / twd_per_quote, "cross", None
        rows.append({
            "base": code, "label": label, "flag": flag, "pair": pair,
            "rate": round(rate, 6), "source": source, "as_of": as_of,
        })
    return {"quote": quote, "rows": rows, "fx": fx.status()}


# ---------- 通知 ----------

def describe(tracked: dict) -> str:
    """卡片上那句「什麼情況會通知我」。"""
    if tracked.get("paused"):
        return "通知已暫停"
    parts = []
    if tracked.get("on_target") and tracked.get("target_rate"):
        parts.append(f"低於 {_fmt_rate(tracked['target_rate'])}")
    if tracked.get("on_cheap_pct"):
        parts.append(f"落入近一年最低 {tracked['on_cheap_pct']:.0f}%")
    if tracked.get("on_new_low"):
        parts.append("創觀測新低")
    if tracked.get("on_drop_pct"):
        parts.append(f"單日跌超過 {tracked['on_drop_pct']:.1f}%")
    if not parts:
        return "沒有啟用任何通知條件"
    cap = tracked.get("max_per_day", 1)
    return "、".join(parts) + (f"，每天最多 {cap} 次" if cap else "")


def evaluate(tracked: dict, analysis: dict, prev_rate: float | None = None,
             sent_today: int | None = None, last_sent=_UNSET) -> Decision:
    """這組貨幣現在值不值得吵你一次。條件由最可行動的往下比，第一個成立的算數。"""
    pid = tracked["pair"]
    if tracked.get("paused"):
        return Decision(False, reason="此貨幣的通知已暫停")
    current = analysis.get("current")
    if current is None:
        return Decision(False, reason="沒有可用的匯率")
    if analysis.get("stale"):
        return Decision(False, reason=f"資料已 {analysis.get('age_days')} 天沒更新，不據此通知")

    cap = tracked.get("max_per_day", 1)
    if cap:
        used = notify.sent_today(pid) if sent_today is None else sent_today
        if used >= cap:
            return Decision(False, reason=f"今日已發送 {used}/{cap} 則，達上限")

    target = tracked.get("target_rate")
    cheap_pct = tracked.get("on_cheap_pct")
    matched: Decision | None = None
    if tracked.get("on_target") and target and current <= target:
        matched = Decision(True, TIER_TARGET, "🎯達標", "低於你設定的目標匯率")
    elif cheap_pct and analysis.get("percentile") is not None \
            and analysis["percentile"] <= cheap_pct \
            and analysis.get("confidence") != "LOW":
        matched = Decision(True, TIER_CHEAP, f"💱最低{analysis['percentile']:.0f}%",
                           f"落在近一年最低的 {cheap_pct:.0f}% 區間")
    elif tracked.get("on_new_low") and analysis.get("rank") == 1:
        matched = Decision(True, TIER_NEW_LOW, "🆕新低", "刷新觀測期間最低匯率")
    else:
        drop_pct = tracked.get("on_drop_pct")
        if drop_pct and prev_rate and prev_rate > 0:
            change = (prev_rate - current) / prev_rate * 100
            if change >= drop_pct:
                matched = Decision(True, TIER_DROP, f"📉跌{change:.1f}%",
                                   f"單日下跌 {change:.2f}%，超過 {drop_pct:.1f}% 門檻")

    if matched is None:
        return Decision(False, reason="沒有符合的通知條件")

    # 重複抑制與機票同一套：同一件事只有在升級或再創低點時才會再講一次。連續兩週
    # 低於目標價的貨幣每天吵一遍，就是訓練使用者忽略這個頻道。
    previous = notify.last_alert(pid) if last_sent is _UNSET else last_sent
    if previous is None:
        return matched
    prev_tier = previous.tier or 0
    if matched.tier > prev_tier:
        return matched
    if previous.price is not None and current < previous.price:
        return Decision(True, matched.tier, matched.tag + "・再低",
                        matched.reason + "，且低於上次通知的匯率")
    return Decision(False, reason="與上次通知相同且沒有更低，本次不重複通知")


def alert_line(tracked: dict, analysis: dict, decision: Decision) -> str:
    """Telegram 摘要裡的一行。"""
    base, quote = tracked["base"], tracked["quote"]
    line = (f"{decision.tag} {flag_for(base)} {base}/{quote} "
            f"{_fmt_rate(analysis['current'])}")
    budget = analysis.get("budget")
    if budget and budget.get("vs_median"):
        verb = "省" if budget["vs_median"] > 0 else "多花"
        line += f"（換 {budget['amount']:,.0f} {base} 比中位數{verb} {_fmt_money(budget['vs_median'], quote)}）"
    elif analysis.get("cheaper_than_pct") is not None:
        line += f"（比 {analysis['cheaper_than_pct']:.0f}% 的日子便宜）"
    return line


# ---------- 系統狀態 ----------

def status() -> dict:
    """匯率追蹤的健康度，掛在系統狀態頁上 fx 即時牌價的旁邊。"""
    tracked = list_tracked()
    today = _now().date()
    pairs = []
    stale = 0
    for row in tracked:
        point = latest_point(row["pair"])
        age = None
        if point:
            age = (today - date.fromisoformat(point["date"])).days
        is_stale = age is None or age > STALE_AFTER_DAYS
        stale += is_stale
        pairs.append({
            "pair": row["pair"], "samples": sample_count(row["pair"]),
            "last_date": point["date"] if point else None,
            "last_source": point["source"] if point else None,
            "age_days": age, "stale": is_stale,
        })
    return {
        "tracked": len(tracked),
        "stale_pairs": stale,
        "healthy": bool(tracked) and stale == 0,
        "pairs": pairs,
    }
