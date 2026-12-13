"""景點在地資訊：Google 搜尋 + crawl4ai 抓頁 + LLM 摘要。

## 為什麼要它

Google Places 給的是薄資料 —— 名字、地址、評分、營業時間、幾張照片。使用者的
原話：「景點資訊太薄」。這裡補的是心得/部落格文章裡才有的東西：怎麼逛、什麼
時段人少、有什麼容易錯過的細節。跟 `tabelog.py` 是同一種角色 —— **加分項，
不是相依**：查不到、抓不到、模型摘不出來，任何一步失敗都靜靜地回 `None`，
不該讓「排行程」這個功能被一個網路搜尋卡住或報錯。

## 兩層快取，跟 MapsPlaceCache／place_payload_json 同一個理由

`WebPlaceTip`（`itinerary_models.py`）以 `place_id` 為 key，跨行程共用 ——
同一個清水寺，京都行程排十次不該查十次。`ItineraryItem.web_tips_json` 是
某一個行程項目自己的定格副本，換順序、重排都只讀那裡。

## 不直接 import itinerary_agent

`itinerary_agent.py` 會 import 這個模組（在 `_generate()` 收尾時呼叫
`enrich_item`），所以這個模組不能反過來 import `itinerary_agent` ——
那會變成循環 import。`_llm_json`（強制回 JSON 的 LLM 呼叫）因此用參數傳進來，
呼叫端把 `itinerary_agent._llm_json` 傳進來即可，成本記帳（`operation` 標籤）
不必在這裡重寫一次。

## 為什麼不用 stealth

crawl4ai 的可行性研究（`docs/crawl4ai-scraping-research.md`）只驗證過訂票
網站 —— 那些頁面在等即時報價輪詢，需要 `enable_stealth` 才能過 Google Flights
的機器人偵測。這裡抓的是部落格/心得文章，多半是伺服端直接渲染的靜態內容
（跟 `tabelog.py` 純 `urllib` 就能抓的假設一樣），不需要真瀏覽器等輪詢，
所以用比較輕量的設定（`domcontentloaded` + 2 秒延遲，不開 stealth）。單一
網址抓空或抓到擋頁只跳過那個來源，v1 不做 stealth 重試 —— 那會讓本來該是
輕量的路徑變重，而部落格頁被硬擋的比例目前看起來遠低於訂票網站。
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Callable

try:
    from . import settings, source_health, usage
    from .database import get_session
    from .itinerary_models import WebPlaceTip
    from .scripts.env_config import env_str
    from .stays.http_util import HttpError, get_json
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import settings
    import source_health
    import usage
    from database import get_session
    from itinerary_models import WebPlaceTip
    try:
        from scripts.env_config import env_str
    except ImportError:
        from env_config import env_str
    from stays.http_util import HttpError, get_json

try:
    from crawl4ai import AsyncWebCrawler, BrowserConfig, CacheMode, CrawlerRunConfig
    _CRAWL4AI_AVAILABLE = True
except ImportError:  # 還沒 `pip install crawl4ai` / 沒跑 `crawl4ai-setup`
    _CRAWL4AI_AVAILABLE = False


SERPAPI_BASE = "https://serpapi.com/search.json"
TAVILY_BASE = "https://api.tavily.com/search"
BRAVE_BASE = "https://api.search.brave.com/res/v1/web/search"
# 同一個網域兩次抓取之間至少間隔這麼久 —— 別人的伺服器，不是我們的。
# 研究文件 §2.4：Expedia 短時間內重複打同一網域會被限流。
HOST_COOLDOWN_SECONDS = 3.0
PAGE_CHARS_PER_SOURCE = 3000  # 摘要 prompt 裡每個來源最多帶進去的字數

# 固定分類，不讓模型自己發明 label——這樣不同景點列出來的「在地資訊」才是
# 同一套結構,一眼就看得出哪一條在講時段、哪一條在講注意事項，不用每次重新讀。
#
# 這裡**不設每個 label 最多幾條**——使用者明講不該用固定條數限制模型，該由它
# 自己判斷文章裡有幾件真正必要的事。`_MAX_TIPS_TOTAL` 是唯一的數字上限，而且
# 定得很寬，純粹是防一個失控/被誘導的回應洗出上百條，不是設計上真的想卡在
# 這裡——正常情況下不會被碰到。
_INFO_LABELS = ("最佳時段", "特色看點", "順遊周邊", "注意事項")
_MAX_TIPS_TOTAL = 12

_SYSTEM_WEB_SUMMARY = """你是幫忙整理旅遊資料的助理。你會收到一個景點的名字，以及
幾篇從網路上搜到、跟這個景點有關的文章片段。

你的工作**只有一件**：從這些文章裡挑出真的有寫、對到這裡玩的人有用的「在地資訊」，
分類整理成固定欄位，而不是一整段話——固定欄位才看得出這一條是在講時段還是在講
注意事項，換一個景點也是同一套分類，看得懂在比什麼。

只能用這四個 label，不要自己發明新的：
  "最佳時段"：什麼時候去人比較少、幾點去比較好
  "特色看點"：容易錯過的細節、值得特別留意的地方
  "順遊周邊"：附近還有什麼可以順便去、吃、逛
  "注意事項"：訂票、開放時間變動、其他要注意的事

**同一個 label 可以出現一次、多次，或完全不出現，數量由你自己判斷**——文章裡
真的寫了三件不一樣、都對玩的人有用的細節，就給三條「特色看點」；只寫得出一件
就給一條；完全沒寫就不要放這個 label。不要為了湊出「看起來比較豐富」硬編或
硬拆成好幾條，也不要因為怕重複就少講——**必要的資訊都應該讓使用者看到**。

**目標是整理出至少 5 條**：下面給你的文章通常比一眼看起來的還多細節，四個分類
都仔細找一遍再下結論，不要只挑最明顯的一兩件事就停下來——同一篇文章裡常常同時
藏著時段、看點、周邊、注意事項好幾種資訊，值得多讀一遍。只有在文章真的很空洞、
榨不出第五條的時候，才給少於 5 條；**寧可少也不要編**，這條不能為了湊數破例。

規則：
- 只整理文章裡真的有寫的內容，**不要用你自己的知識補**。文章裡沒寫的，就是沒有，
  不要編。
- 每一條 `text` 只講一件事、一句完整的話，講具體的事，不要講「值得一去」這種空話，
  也不要把好幾件不相關的事塞進同一條。
- 一篇文章看起來跟這個景點無關、或內容太空泛擠不出東西，就不要勉強從裡面挑。
- 如果所有文章都沒有可用的內容，`info` 給空陣列。

只回 JSON：
{"info": [{"label": "最佳時段", "text": "..."},
          {"label": "特色看點", "text": "..."},
          {"label": "特色看點", "text": "..."},
          {"label": "特色看點", "text": "..."},
          {"label": "注意事項", "text": "..."}],
 "used_sources": [1, 3]}

`used_sources` 是你**實際引用到**的文章編號（從 1 開始，對應下面 [1] [2] ... 的順序），
沒有用到的來源不要列進去。"""


def _is_test_mode() -> bool:
    return (os.environ.get("FLIGHTCLAW_TEST_MODE") or env_str("FLIGHTCLAW_TEST_MODE", "")).strip() == "1"


def _is_local_url(url: str) -> bool:
    if not url:
        return False
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host in ("127.0.0.1", "localhost", "::1")


def _test_mode_blocked(url: str = "") -> bool:
    if not _is_test_mode():
        return False
    if url and _is_local_url(url):
        return False
    return True


def _run_async(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def enabled() -> bool:
    """總開關：使用者設定 + SERPAPI_API_KEY + crawl4ai 都要在，缺一個就靜靜不做事。"""
    if not _CRAWL4AI_AVAILABLE:
        return False
    if not settings.web_enrich_enabled():
        return False
    return bool(env_str("SERPAPI_API_KEY"))


def _search_google(query: str, num: int = 5) -> list[dict]:
    """SerpApi 的 `engine=google`，跟 `stays/serpapi.py` 用同一把 SERPAPI_API_KEY。

    這是通用 Google 搜尋，不是 Google Hotels，所以 `operation` 用新字串
    `"google_search"`，成本儀表板才拆得出兩種用途各花了多少。
    """
    if _test_mode_blocked(SERPAPI_BASE):
        return []
    key = env_str("SERPAPI_API_KEY")
    if not key and not _is_local_url(SERPAPI_BASE):
        return []
    params = {
        "engine": "google", "q": query, "num": num,
        "gl": env_str("SERPAPI_GL", "tw").lower(),
        "hl": env_str("SERPAPI_HL", "zh-tw").lower(),
        "api_key": key,
    }
    try:
        payload = get_json(SERPAPI_BASE, params)
    except HttpError as exc:
        usage.record("serpapi", "google_search", subject=query, ok=False,
                     error=str(exc)[:300])
        raise
    usage.record("serpapi", "google_search", subject=query)
    return [r for r in (payload.get("organic_results") or []) if isinstance(r, dict)]


def _post_json(url: str, payload: dict, headers: dict | None = None, timeout: int = 15) -> dict:
    req_headers = {
        "User-Agent": "flightclaw/1.0 (+web_search)",
        "Content-Type": "application/json",
        "Accept": "application/json",
        **(headers or {}),
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=req_headers,
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")[:400]
        except Exception:  # noqa: BLE001
            pass
        cat = source_health.RATE_LIMITED if exc.code == 429 else (
            source_health.CONNECTION if exc.code >= 500 else source_health.ERROR
        )
        raise HttpError(f"HTTP {exc.code}: {body}", cat, exc.code) from exc
    except urllib.error.URLError as exc:
        raise HttpError(str(exc.reason), source_health.CONNECTION) from exc
    except (TimeoutError, OSError) as exc:
        raise HttpError(str(exc), source_health.CONNECTION) from exc
    except ValueError as exc:
        raise HttpError(f"回應不是 JSON: {exc}", source_health.ERROR) from exc


def _search_tavily(query: str, num: int = 5) -> list[dict]:
    """Tavily web search adapter (`TAVILY_API_KEY`)."""
    if _test_mode_blocked(TAVILY_BASE):
        return []
    key = env_str("TAVILY_API_KEY")
    if not key and not _is_local_url(TAVILY_BASE):
        return []
    body = {
        "api_key": key,
        "query": query,
        "max_results": max(1, min(int(num or 5), 10)),
        "search_depth": "basic",
        "include_answer": False,
    }
    try:
        payload = _post_json(TAVILY_BASE, body)
    except HttpError as exc:
        usage.record("tavily", "web_search", subject=query, ok=False, error=str(exc)[:300])
        raise
    usage.record("tavily", "web_search", subject=query)
    return [r for r in (payload.get("results") or []) if isinstance(r, dict)]


def _search_brave(query: str, num: int = 5) -> list[dict]:
    """Brave Search API adapter (`BRAVE_API_KEY`)."""
    if _test_mode_blocked(BRAVE_BASE):
        return []
    key = env_str("BRAVE_API_KEY")
    if not key and not _is_local_url(BRAVE_BASE):
        return []
    params = {
        "q": query,
        "count": max(1, min(int(num or 5), 10)),
    }
    headers = {"X-Subscription-Token": key}
    try:
        payload = get_json(BRAVE_BASE, params=params, headers=headers)
    except HttpError as exc:
        usage.record("brave", "web_search", subject=query, ok=False, error=str(exc)[:300])
        raise
    usage.record("brave", "web_search", subject=query)
    web_obj = payload.get("web") if isinstance(payload, dict) else None
    results = web_obj.get("results") if isinstance(web_obj, dict) else []
    return [r for r in (results or []) if isinstance(r, dict)]


_host_lock = threading.Lock()
_last_fetch_at: dict[str, float] = {}


def _host_of(url: str) -> str:
    try:
        from urllib.parse import urlparse
        return urlparse(url).netloc.lower()
    except ValueError:
        return url


async def _wait_for_host(host: str) -> None:
    while True:
        with _host_lock:
            last = _last_fetch_at.get(host, 0.0)
            now = time.monotonic()
            wait = HOST_COOLDOWN_SECONDS - (now - last)
            if wait <= 0:
                _last_fetch_at[host] = now
                return
        await asyncio.sleep(wait)


async def _fetch_one(crawler, url: str, run_conf, sem: "asyncio.Semaphore") -> str | None:
    async with sem:
        await _wait_for_host(_host_of(url))
        try:
            result = await crawler.arun(url=url, config=run_conf)
        except Exception:  # noqa: BLE001 - 單一來源失敗不該拖垮整批
            return None
        if not getattr(result, "success", True):
            return None
        markdown = getattr(result, "markdown", None)
        text = getattr(markdown, "raw_markdown", None) if markdown is not None else None
        return text or (markdown if isinstance(markdown, str) else None)


async def _fetch_pages(urls: list[str]) -> dict[str, str]:
    """回傳 {url: markdown}。單一網址失敗就不出現在結果裡，不是例外。"""
    if not _CRAWL4AI_AVAILABLE:
        return {}
    if _is_test_mode():
        urls = [u for u in urls if _is_local_url(u)]
        if not urls:
            return {}
    browser_conf = BrowserConfig(
        headless=True, browser_type="chromium", enable_stealth=False, verbose=False)
    run_conf = CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS, page_timeout=20000,
        wait_until="domcontentloaded", delay_before_return_html=2.0)
    sem = asyncio.Semaphore(settings.web_enrich_concurrency())
    out: dict[str, str] = {}
    async with AsyncWebCrawler(config=browser_conf) as crawler:
        results = await asyncio.gather(
            *(_fetch_one(crawler, url, run_conf, sem) for url in urls))
    for url, text in zip(urls, results):
        if text:
            out[url] = text
    return out


def _summarize_tips(name: str, address: str | None, city_hint: str,
                    pages: dict[str, str], *, llm_json: Callable) -> dict:
    if not pages:
        return {"tips": [], "sources": []}
    urls = list(pages.keys())
    blocks = []
    for i, url in enumerate(urls, start=1):
        excerpt = pages[url][:PAGE_CHARS_PER_SOURCE]
        blocks.append(f"[{i}] {url}\n{excerpt}")
    prompt = (
        f"景點：{name}"
        + (f"（{address}）" if address else "")
        + (f"，在 {city_hint}" if city_hint else "")
        + "\n\n下面是搜尋到的文章片段：\n\n" + "\n\n".join(blocks)
    )
    try:
        parsed = llm_json(_SYSTEM_WEB_SUMMARY, prompt, operation="itinerary.web_summary")
    except Exception:  # noqa: BLE001 - 摘要失敗就當沒有補強，不擋行程
        return {"tips": [], "sources": []}
    tips = []
    for entry in (parsed.get("info") or []):
        if not isinstance(entry, dict):
            continue
        label = str(entry.get("label") or "").strip()
        text = str(entry.get("text") or "").strip()
        # 只認得定義好的四個 label，模型自己編的一律丟掉。**不限制每個 label
        # 幾條**——有幾件必要的事就該讓使用者看到幾件，`_MAX_TIPS_TOTAL` 只是
        # 防失控輸出的保險絲，不是設計上的目標條數。
        if label not in _INFO_LABELS or not text:
            continue
        tips.append({"label": label, "text": text})
        if len(tips) >= _MAX_TIPS_TOTAL:
            break
    used = parsed.get("used_sources") or []
    sources = []
    for idx in used:
        try:
            url = urls[int(idx) - 1]
        except (TypeError, ValueError, IndexError):
            continue
        if url not in sources:
            sources.append(url)
    return {"tips": tips, "sources": sources or (urls if tips else [])}


def _utcnow():
    return datetime.now(timezone.utc)


def _cached(place_id: str) -> dict | None:
    if not place_id:
        return None
    with get_session() as session:
        row = session.get(WebPlaceTip, place_id)
        if row is None:
            return None
        max_age = timedelta(days=settings.web_enrich_cache_days())
        if _utcnow() - row.fetched_at.replace(tzinfo=timezone.utc) > max_age:
            return None
        import json
        try:
            tips = json.loads(row.tips_json) if row.tips_json else []
            sources = json.loads(row.sources_json) if row.sources_json else []
        except (ValueError, TypeError):
            return None
        return {"tips": tips, "sources": sources}


def _store(place_id: str, tips: list, sources: list) -> None:
    import json
    with get_session() as session:
        row = session.get(WebPlaceTip, place_id)
        if row is None:
            row = WebPlaceTip(place_id=place_id)
            session.add(row)
        row.tips_json = json.dumps(tips, ensure_ascii=False)
        row.sources_json = json.dumps(sources, ensure_ascii=False)
        row.fetched_at = _utcnow()
        session.commit()


def enrich_item(place_id: str | None, name: str, address: str | None,
                city_hint: str, *, llm_json: Callable) -> dict | None:
    """一個景點的在地資訊。任何一步失敗都回 `None`，呼叫端當「沒有補強資料」處理。

    `llm_json` 是 `itinerary_agent._llm_json`（由呼叫端傳進來，避免這個模組
    反過來 import itinerary_agent 造成循環 import）。
    """
    if not enabled() or not place_id or not name:
        return None
    cached = _cached(place_id)
    if cached is not None:
        return cached
    try:
        query = f"{name} {city_hint}".strip() + " 景點 心得"
        results = _search_google(query, num=settings.web_enrich_max_pages() + 2)
        urls = [r["link"] for r in results if r.get("link")][:settings.web_enrich_max_pages()]
        if not urls:
            return None
        pages = _run_async(_fetch_pages(urls))
        if not pages:
            return None
        summary = _summarize_tips(name, address, city_hint, pages, llm_json=llm_json)
        if not summary["tips"]:
            return None
        _store(place_id, summary["tips"], summary["sources"])
        return summary
    except Exception:  # noqa: BLE001 - 補強是加分項，任何一層掛掉都不能拖垮行程產生
        return None


# ---------- P0-4: Controlled Live Web Verification (search_travel_web) ----------

_OFFICIAL_DOMAINS = (
    # Official tourism & government
    "jnto.go.jp", "japan.travel", "gotokyo.org", "kyoto.travel", "osaka-info.jp",
    "visitkorea.or.kr", "visitseoul.net", "taiwan.net.tw", "tourismthailand.org",
    "visitsingapore.com", "visitokinawa.jp",
    # JR / Metro / Rail / Transit
    "jreast.co.jp", "jr-central.co.jp", "westjr.co.jp", "jr-odekake.net",
    "jrkyushu.co.jp", "jrhokkaido.co.jp", "jr-shikoku.co.jp",
    "tokyometro.jp", "kotsu.metro.tokyo.jp", "osakametro.co.jp",
    "nankai.co.jp", "keisei.co.jp", "odakyu.jp", "tobu.co.jp", "hankyu.co.jp",
    "hanshin.co.jp", "keihan.co.jp", "kintetsu.co.jp", "meitetsu.co.jp",
    "korail.com", "seoulmetro.co.kr", "thsrc.com.tw", "metro.taipei",
    # Airlines & Airports
    "jal.co.jp", "ana.co.jp", "evaair.com", "china-airlines.com",
    "starlux-airlines.com", "flypeach.com", "tigerairtw.com",
    "koreanair.com", "flyasiana.com", "cathaypacific.com", "singaporeair.com",
    "narita-airport.jp", "tokyo-haneda.com", "kansai-airport.or.jp",
    "taoyuan-airport.com", "airport.kr",
)

_TRUSTED_GUIDE_DOMAINS = (
    "tabelog.com", "guide.michelin.com", "catchtable.net", "app.catchtable.co.kr",
    "japan-guide.com", "jorudan.co.jp", "navitime.co.jp",
    "timeout.com", "klook.com", "kkday.com",
)


def _domain_of(url: str) -> str:
    host = _host_of(url)
    if host.startswith("www."):
        host = host[4:]
    return host


def _matches_domain(host: str, domains: tuple[str, ...]) -> bool:
    for d in domains:
        if host == d or host.endswith("." + d):
            return True
    return False


def _authority_tier_and_score(url: str, published_at: str | None = None) -> tuple[str, int]:
    host = _domain_of(url)
    score = 20
    tier = "general"
    if (
        host.endswith(".go.jp")
        or host.endswith(".gov.tw")
        or host.endswith(".gov")
        or host.endswith(".gov.jp")
        or _matches_domain(host, _OFFICIAL_DOMAINS)
    ):
        tier = "official"
        score = 100
    elif _matches_domain(host, _TRUSTED_GUIDE_DOMAINS):
        tier = "trusted_guide"
        score = 60

    if published_at:
        score += 5
    return tier, score


def _clean_excerpt(text: str, max_len: int = 450) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(s) > max_len:
        return s[: max_len - 1] + "…"
    return s


def _normalize_search_hit(raw: dict, provider: str) -> dict | None:
    url = str(raw.get("url") or raw.get("link") or "").strip()
    if not url or not url.startswith(("http://", "https://")):
        return None
    title = str(raw.get("title") or "").strip() or _domain_of(url)
    snippet = str(
        raw.get("snippet")
        or raw.get("content")
        or raw.get("description")
        or ""
    ).strip()
    published_at = raw.get("published_at") or raw.get("published_date") or raw.get("date") or raw.get("page_age") or raw.get("age")
    published_str = str(published_at).strip() if published_at else None
    domain = _domain_of(url)
    source = str(raw.get("source") or domain or provider).strip()
    tier, score = _authority_tier_and_score(url, published_str)
    return {
        "title": title,
        "url": url,
        "snippet": _clean_excerpt(snippet, 500),
        "published_at": published_str,
        "source": source,
        "domain": domain,
        "authority_tier": tier,
        "authority_score": score,
        "provider": provider,
    }


def _web_search_providers() -> list[str]:
    raw = env_str("FLIGHTCLAW_WEB_SEARCH_PROVIDERS", "tavily,brave,serpapi")
    out = [p.strip().lower() for p in raw.split(",") if p.strip()]
    return out or ["tavily", "brave", "serpapi"]


def search_travel_web(query: str, max_results: int = 5) -> dict:
    """Controlled live web verification for travel facts (P0-4).

    Adapters: Tavily, Brave, SerpApi (each recording via `usage.record()`).
    Ranks authoritative official/rail/airline/Tabelog domains higher, fetches
    top page snippets via `crawl4ai` when available, and returns strict `_refs`
    (`title`, `url`, `published_at`, `source`).
    """
    q = (query or "").strip()
    if not q:
        return {"error": "query 不可為空"}
    limit = max(1, min(int(max_results or 5), 10))

    raw_hits: list[tuple[str, dict]] = []
    errors: list[str] = []
    providers_used: list[str] = []

    adapter_map = {
        "tavily": _search_tavily,
        "brave": _search_brave,
        "serpapi": _search_google,
        "google": _search_google,
    }

    for prov in _web_search_providers():
        fn = adapter_map.get(prov)
        if fn is None:
            continue
        try:
            rows = fn(q, num=max(limit, 5))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{prov}: {exc}")
            continue
        if rows:
            providers_used.append(prov)
            for row in rows:
                if isinstance(row, dict):
                    raw_hits.append((prov, row))
            if len(raw_hits) >= limit * 2:
                break

    deduped: list[dict] = []
    seen_urls: set[str] = set()
    for idx, (prov, row) in enumerate(raw_hits):
        norm = _normalize_search_hit(row, prov)
        if norm is None or norm["url"] in seen_urls:
            continue
        seen_urls.add(norm["url"])
        norm["_orig_idx"] = idx
        deduped.append(norm)

    # Deterministic authoritative domain ranking
    deduped.sort(key=lambda r: (-r["authority_score"], r["_orig_idx"]))
    top_results = deduped[:limit]

    # Enrich top results with crawl4ai snippet fetch when available/stubbed
    if top_results:
        fetch_urls = [r["url"] for r in top_results[: min(2, len(top_results))]]
        try:
            pages = _run_async(_fetch_pages(fetch_urls))
        except Exception:  # noqa: BLE001
            pages = {}
        if isinstance(pages, dict):
            for r in top_results:
                page_md = pages.get(r["url"])
                if page_md:
                    excerpt = _clean_excerpt(page_md, 600)
                    if excerpt:
                        r["excerpt"] = excerpt
                        if not r["snippet"]:
                            r["snippet"] = excerpt

    cleaned_results = []
    refs = []
    for r in top_results:
        r.pop("_orig_idx", None)
        cleaned_results.append(r)
        refs.append({
            "title": r["title"],
            "label": r["title"],
            "url": r["url"],
            "published_at": r["published_at"],
            "source": r["source"],
        })

    out: dict = {
        "ok": True,
        "query": q,
        "count": len(cleaned_results),
        "providers": providers_used,
        "results": cleaned_results,
        "_refs": refs,
    }
    if not cleaned_results:
        if _is_test_mode():
            out["test_mode_blocked"] = True
            out["warning"] = "測試模式（FLIGHTCLAW_TEST_MODE=1）已封鎖未 stub 的外部網頁搜尋"
        elif errors:
            out["warning"] = "；".join(errors)
        else:
            out["warning"] = "目前沒有可用的網頁搜尋來源或查無結果"
    return out


TOOL_SPECS: list[dict] = [
    {
        "schema": {
            "type": "function",
            "function": {
                "name": "search_travel_web",
                "description": (
                    "即時搜尋旅遊最新資訊與官方公告（退稅新規、JR/地鐵票價時刻、航空公告、展覽休館或名店訂位規則）。"
                    "自動優先排序官方觀光局、交通官網與可信指南，回傳摘要與來源網址。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "搜尋關鍵字（建議包含目的地、設施名稱與年份）"},
                        "max_results": {"type": "integer", "description": "最多回傳幾筆結果，預設 5"},
                    },
                    "required": ["query"],
                },
            },
        },
        "impl": search_travel_web,
        "label": lambda a: f"🌐 查證「{str(a.get('query', ''))[:24]}」",
        "mutating": False,
    }
]
