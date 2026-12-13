"""旅遊爬文做功課引擎：同時爬取網路攻略文章與 YouTube 旅遊影片，彙整多人推薦清單。

模擬旅人平常出發前「做功課」的完整流程：
  1. 依目的地、分區、主題（餐廳美食／好玩景點／咖啡甜點／逛街／全部）組合搜尋關鍵字。
  2. 平行搜尋並爬取：
     - 網路文章／部落格／論壇（支援 Tavily / Brave / SerpApi，無金鑰時自動走免費 DuckDuckGo + Bing）
     - YouTube 旅遊影片（免 API Key 解析搜尋結果、完整影片資訊欄、章節時間軸與字幕）
  3. 交給 LLM 跨來源彙整去重（同一家店被 3 個來源推薦會合併並標記共識熱度），
     萃取出「推薦理由、必吃／必看亮點、實用提醒（排隊／預約／價位／公休）、原始出處與 YT 時間軸連結」；
     無 LLM 時自動退回規則式擷取，確保永遠有結果。
  4. 結果寫入 SQLite `travel_research_cache`（7 天內重複查詢秒回，也保留各旅程的功課紀錄），
     使用者可一鍵將推薦地點驗證座標後加入某一天或候選池，並把功課筆記與來源連結直接帶到行程卡片上。
"""

from __future__ import annotations

import base64
import concurrent.futures
import hashlib
import html
import json
import os
import re
import threading
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from bs4 import BeautifulSoup

try:
    from . import agent, itinerary, itinerary_versions, trips, usage, web_enrich
    from .database import get_session
    from .itinerary_models import TravelResearchCache
    from .maps import client as maps_client
    from .maps import places as maps_places
    from .scripts.env_config import env_str
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import agent
    import itinerary
    import itinerary_versions
    import trips
    import usage
    import web_enrich
    from database import get_session
    from itinerary_models import TravelResearchCache
    from maps import client as maps_client
    from maps import places as maps_places
    try:
        from scripts.env_config import env_str
    except ImportError:
        from env_config import env_str


BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
DEFAULT_HEADERS = {
    "User-Agent": BROWSER_UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7,ja;q=0.6",
}

CACHE_TTL_DAYS = 7
DEFAULT_MAX_WEB = 5
DEFAULT_MAX_YOUTUBE = 4
MAX_ARTICLE_CHARS = 5000
MAX_YT_DESC_CHARS = 3200
MAX_YT_CAPTION_CHARS = 2800
MAX_SPOTS_RETURNED = 24
HOST_MIN_INTERVAL = 1.2

CATEGORIES: dict[str, dict[str, str]] = {
    "all": {
        "label": "美食＋好玩景點",
        "web_suffix": "必吃 美食 景點 好玩 推薦 攻略",
        "yt_suffix": "自由行 必吃 必去 美食 景點 推薦",
    },
    "food": {
        "label": "餐廳美食",
        "web_suffix": "必吃 餐廳 美食 推薦 攻略 實吃",
        "yt_suffix": "美食 必吃 餐廳 推薦 實吃 vlog",
    },
    "sight": {
        "label": "景點與好玩",
        "web_suffix": "必去 景點 好玩 隱藏版 推薦 攻略",
        "yt_suffix": "自由行 景點 好玩 必去 推薦 攻略",
    },
    "cafe": {
        "label": "咖啡與甜點",
        "web_suffix": "咖啡廳 甜點 下午茶 必吃 推薦",
        "yt_suffix": "咖啡廳 甜點 下午茶 推薦 vlog",
    },
    "shop": {
        "label": "逛街與伴手禮",
        "web_suffix": "逛街 商圈 商店街 必買 推薦",
        "yt_suffix": "逛街 購物 必買 推薦",
    },
    "activity": {
        "label": "體驗與玩法",
        "web_suffix": "特色體驗 行程 夜市 夜景 好玩 推薦",
        "yt_suffix": "體驗 隱藏玩法 夜市 夜景 推薦",
    },
}

_EXCLUDED_WEB_DOMAINS = (
    "youtube.com", "youtu.be", "m.youtube.com",
    "facebook.com", "m.facebook.com", "instagram.com", "threads.net", "tiktok.com",
    "x.com", "twitter.com",
    "google.com", "maps.google.com", "goo.gl",
    "booking.com", "agoda.com", "hotels.com", "expedia.com", "trivago.com",
    "airbnb.com", "skyscanner.com", "trip.com",
    "zh.wikipedia.org", "en.wikipedia.org",
    "amazon.com", "shopee.tw", "momo.com.tw",
)

_PREFERRED_TRAVEL_DOMAINS = (
    "letsgojp.com", "funtime.com.tw", "funliday.com", "mimigo.tw", "bobbytravel.tw",
    "bring-you.info", "gltjp.com", "matcha-jp.com", "bobowin.blog", "aniseblog.tw",
    "ptt.cc", "dcard.tw", "pixnet.net", "vocus.cc", "mobile01.com", "tabelog.com",
    "kkday.com", "klook.com", "welcometw.com", "travel.yam.com", "girlstyle.com",
    "walkerland.com.tw", "popdaily.com.tw", "juksy.com", "bella.tw", "elle.com",
    "gowithmarkhazyl.com", "choyce.tw", "linshibi.com", "kenji.life",
)

_host_lock = threading.Lock()
_host_last_hit: dict[str, float] = {}

_progress_lock = threading.Lock()
_progress_state: dict[str, dict[str, Any]] = {}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _is_test_mode() -> bool:
    return (os.environ.get("FLIGHTCLAW_TEST_MODE") or env_str("FLIGHTCLAW_TEST_MODE", "")).strip() == "1"


def _set_progress(trip_id: str | None, *, status: str, phase: str, message: str,
                  web_count: int = 0, youtube_count: int = 0) -> None:
    if not trip_id:
        return
    with _progress_lock:
        _progress_state[trip_id] = {
            "trip_id": trip_id,
            "status": status,
            "phase": phase,
            "message": message,
            "web_count": web_count,
            "youtube_count": youtube_count,
            "updated_at": _utcnow().isoformat(),
        }


def get_progress(trip_id: str) -> dict[str, Any]:
    with _progress_lock:
        state = _progress_state.get(trip_id)
        if state:
            return dict(state)
    return {"trip_id": trip_id, "status": "idle", "phase": "idle", "message": ""}


def _domain_of(url: str) -> str:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except ValueError:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


def _matches_any(host: str, domains: tuple[str, ...]) -> bool:
    for d in domains:
        if host == d or host.endswith("." + d):
            return True
    return False


def _polite_wait(url: str) -> None:
    host = _domain_of(url)
    if not host:
        return
    while True:
        with _host_lock:
            now = time.monotonic()
            last = _host_last_hit.get(host, 0.0)
            wait = HOST_MIN_INTERVAL - (now - last)
            if wait <= 0:
                _host_last_hit[host] = now
                return
        time.sleep(min(wait, HOST_MIN_INTERVAL))


def _extract_balanced_json(text: str, marker: str) -> dict | None:
    """從 HTML 腳本中抽出 `marker` 後面的第一個完整 JSON 物件（比 regex 穩得多）。"""
    idx = text.find(marker)
    if idx < 0:
        return None
    start = text.find("{", idx + len(marker))
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    n = len(text)
    for pos in range(start, n):
        ch = text[pos]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[start : pos + 1])
                except ValueError:
                    return None
    return None


def parse_timestamp_seconds(ts: str | None) -> int | None:
    """把 `03:25` 或 `1:02:10` 轉成秒數，用來組 YouTube 直跳連結。"""
    if not ts:
        return None
    s = str(ts).strip()
    m = re.match(r"^(?:(\d{1,2}):)?(\d{1,2}):(\d{2})$", s)
    if not m:
        return None
    hours = int(m.group(1) or 0)
    mins = int(m.group(2))
    secs = int(m.group(3))
    return hours * 3600 + mins * 60 + secs


def youtube_timestamp_url(video_url: str, timestamp: str | None) -> str:
    sec = parse_timestamp_seconds(timestamp)
    if not video_url or sec is None or sec <= 0:
        return video_url
    sep = "&" if "?" in video_url else "?"
    if "t=" in video_url:
        return video_url
    return f"{video_url}{sep}t={sec}s"


def _build_queries(
    destination: str,
    query: str = "",
    *,
    area: str = "",
    category: str = "all",
) -> tuple[str, str, str]:
    """回傳 `(display_topic, web_query, youtube_query)`。"""
    cat_key = category if category in CATEGORIES else "all"
    cat = CATEGORIES[cat_key]

    dest = (destination or "").strip()
    area_clean = (area or "").strip()
    q_clean = (query or "").strip()

    parts: list[str] = []
    if dest and dest.lower() not in q_clean.lower():
        parts.append(dest)
    if area_clean and area_clean.lower() not in q_clean.lower() and area_clean.lower() != dest.lower():
        parts.append(area_clean)
    if q_clean:
        parts.append(q_clean)

    base = " ".join(p for p in parts if p).strip()
    if not base:
        base = "日本 自由行"

    display_topic = base if q_clean else f"{base} · {cat['label']}"

    # 若使用者自己已經打了「推薦/攻略/必吃/必去/拉麵」等細節，補精簡詞避免把搜尋綁死
    if q_clean and any(tok in q_clean for tok in ("推薦", "必吃", "必去", "攻略", "景點", "餐廳", "美食")):
        web_q = f"{base} 推薦 心得"
        yt_q = f"{base} 推薦 vlog"
    else:
        web_q = f"{base} {cat['web_suffix']}"
        yt_q = f"{base} {cat['yt_suffix']}"

    return display_topic, web_q.strip(), yt_q.strip()


# ---------- 網路文章搜尋與爬取 ----------

def _decode_bing_redirect(href: str) -> str:
    if not href or "bing.com/ck/a" not in href:
        return href
    try:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
        u_vals = qs.get("u") or []
        if not u_vals:
            return href
        raw = u_vals[0]
        if raw.startswith("a1"):
            b64 = raw[2:]
            pad = "=" * ((4 - len(b64) % 4) % 4)
            decoded = base64.urlsafe_b64decode(b64 + pad).decode("utf-8", errors="ignore")
            if decoded.startswith(("http://", "https://")):
                return decoded
    except Exception:
        pass
    return href


def _search_ddg_html(query: str, limit: int = 8) -> list[dict[str, str]]:
    if _is_test_mode():
        return []
    url = f"https://html.duckduckgo.com/html/?q={urllib.parse.quote(query)}"
    try:
        resp = httpx.get(url, headers=DEFAULT_HEADERS, timeout=12, follow_redirects=True)
        if resp.status_code != 200:
            return []
    except Exception:
        return []

    soup = BeautifulSoup(resp.text, "lxml")
    hits: list[dict[str, str]] = []
    for node in soup.select(".result"):
        a = node.select_one(".result__a")
        if not a:
            continue
        href = str(a.get("href") or "")
        m = re.search(r"uddg=([^&]+)", href)
        real_url = urllib.parse.unquote(m.group(1)) if m else href
        if not real_url.startswith(("http://", "https://")):
            continue
        title = a.get_text(" ", strip=True)
        snip_el = node.select_one(".result__snippet")
        snippet = snip_el.get_text(" ", strip=True) if snip_el else ""
        hits.append({
            "title": title,
            "url": real_url,
            "snippet": snippet,
            "provider": "duckduckgo",
        })
        if len(hits) >= limit:
            break
    return hits


def _search_bing_web(query: str, limit: int = 8) -> list[dict[str, str]]:
    if _is_test_mode():
        return []
    url = f"https://www.bing.com/search?q={urllib.parse.quote(query)}&setlang=zh-Hant&cc=tw"
    try:
        resp = httpx.get(url, headers=DEFAULT_HEADERS, timeout=12, follow_redirects=True)
        if resp.status_code != 200:
            return []
    except Exception:
        return []

    soup = BeautifulSoup(resp.text, "lxml")
    hits: list[dict[str, str]] = []
    for li in soup.select("li.b_algo"):
        a = li.select_one("h2 a")
        if not a or not a.get("href"):
            continue
        real_url = _decode_bing_redirect(str(a.get("href") or ""))
        if not real_url.startswith(("http://", "https://")):
            continue
        title = a.get_text(" ", strip=True)
        p = li.select_one(".b_caption p") or li.select_one("p")
        snippet = p.get_text(" ", strip=True) if p else ""
        hits.append({
            "title": title,
            "url": real_url,
            "snippet": snippet,
            "provider": "bing",
        })
        if len(hits) >= limit:
            break
    return hits


def _article_rank_score(hit: dict[str, str]) -> int:
    url = hit.get("url") or ""
    domain = _domain_of(url)
    score = 0
    if _matches_any(domain, _PREFERRED_TRAVEL_DOMAINS):
        score += 30
    if any(seg in url.lower() for seg in ("/blog", "/post", "/article", "/food", "/travel", "/guide")):
        score += 10
    title = hit.get("title") or ""
    if any(tok in title for tok in ("必吃", "必去", "推薦", "攻略", "清單", "實吃", "心得", "懶人包")):
        score += 14
    if re.search(r"202[4-7]", title):
        score += 8
    # 純日文まとめ頁通常廣告／目錄較長，繁中搜尋時稍微降權讓繁中攻略優先
    if re.search(r"[\u3040-\u30ff]", title) and not any(t in title for t in ("推薦", "必吃", "必去", "攻略")):
        score -= 18
    return score


def search_web_articles(query: str, max_results: int = DEFAULT_MAX_WEB) -> list[dict[str, str]]:
    """搜尋網路旅遊攻略／食記文章。優先使用已設定的付費搜尋 API，否則自動走免費 DDG + Bing。"""
    if _is_test_mode():
        return []
    raw_hits: list[dict[str, str]] = []

    # 1. 若有設 Tavily / Brave / SerpApi，優先取用
    if any(env_str(k) for k in ("TAVILY_API_KEY", "BRAVE_API_KEY", "SERPAPI_API_KEY")):
        try:
            res = web_enrich.search_travel_web(query, max_results=max_results + 4)
            for row in (res.get("results") or []):
                raw_hits.append({
                    "title": str(row.get("title") or ""),
                    "url": str(row.get("url") or ""),
                    "snippet": str(row.get("snippet") or ""),
                    "provider": str(row.get("provider") or "web_api"),
                })
        except Exception:
            pass

    # 2. 免費內建：DuckDuckGo HTML + Bing（免任何金鑰）
    if len(raw_hits) < max_results + 2:
        ddg_hits = _search_ddg_html(query, limit=max_results + 5)
        raw_hits.extend(ddg_hits)
    if len(raw_hits) < max_results + 2:
        bing_hits = _search_bing_web(query, limit=max_results + 5)
        raw_hits.extend(bing_hits)

    # 3. 過濾非文章網站、去重、依旅遊攻略相關度排序
    seen: set[str] = set()
    filtered: list[dict[str, str]] = []
    for idx, hit in enumerate(raw_hits):
        url = (hit.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        if url.lower().endswith((".pdf", ".jpg", ".jpeg", ".png", ".webp")):
            continue
        domain = _domain_of(url)
        if not domain or _matches_any(domain, _EXCLUDED_WEB_DOMAINS):
            continue
        # 過濾掉單純賣票商品頁（但保留部落格攻略）
        if domain in ("klook.com", "kkday.com") and "/blog" not in url.lower():
            continue
        norm_url = url.split("#", 1)[0].rstrip("/")
        if norm_url in seen:
            continue
        seen.add(norm_url)
        hit_copy = dict(hit)
        hit_copy["domain"] = domain
        hit_copy["_score"] = _article_rank_score(hit_copy)
        hit_copy["_idx"] = idx
        filtered.append(hit_copy)

    filtered.sort(key=lambda r: (-int(r["_score"]), int(r["_idx"])))
    # 網域多樣化：同一網站先只取一篇，讓不同部落客的推薦都能被交叉比對
    out: list[dict[str, str]] = []
    domain_counts: dict[str, int] = {}
    overflow: list[dict[str, str]] = []
    for r in filtered:
        dom = r.get("domain") or ""
        if domain_counts.get(dom, 0) < 1:
            domain_counts[dom] = 1
            out.append(r)
        else:
            overflow.append(r)
        if len(out) >= max_results:
            break
    if len(out) < max_results:
        out.extend(overflow[: max_results - len(out)])
    for r in out:
        r.pop("_score", None)
        r.pop("_idx", None)
    return out


def _extract_article_text_from_html(html_text: str) -> str:
    soup = BeautifulSoup(html_text or "", "lxml")
    for tag in soup.select(
        "script, style, noscript, iframe, svg, form, nav, footer, header, aside, "
        ".sidebar, .comments, #comments, .comment-list, .related-posts, .share-buttons, "
        ".breadcrumb, .breadcrumbs, .advertisement, .ads, .toc"
    ):
        tag.decompose()

    container = (
        soup.select_one("article")
        or soup.select_one("main")
        or soup.select_one(".entry-content")
        or soup.select_one(".post-content")
        or soup.select_one(".article-content")
        or soup.body
        or soup
    )

    lines: list[str] = []
    seen_lines: set[str] = set()
    for el in container.find_all(["h1", "h2", "h3", "h4", "p", "li"]):
        # 避免重複抓父節點已經包含的 li
        if el.name == "p" and el.find_parent("li") is not None:
            continue
        txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
        if len(txt) < 4:
            continue
        if txt in seen_lines:
            continue
        seen_lines.add(txt)
        if el.name in ("h1", "h2", "h3", "h4"):
            lines.append(f"## {txt}")
        else:
            lines.append(txt)

    if not lines:
        raw = re.sub(r"\s+", " ", container.get_text(" ", strip=True)).strip()
        return raw[:MAX_ARTICLE_CHARS]
    return "\n".join(lines)[:MAX_ARTICLE_CHARS]


def _extract_article_images(html_text: str, base_url: str) -> list[dict[str, str]]:
    """從部落格 HTML 抽出正文圖片與鄰近標題／alt，供對應地點配真實照片。"""
    soup = BeautifulSoup(html_text or "", "lxml")
    for tag in soup.select("script, style, nav, footer, header, aside, .sidebar, .related-posts"):
        tag.decompose()
    container = (
        soup.select_one("article")
        or soup.select_one("main")
        or soup.select_one(".entry-content")
        or soup.select_one(".post-content")
        or soup.body
        or soup
    )
    images: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    current_heading = ""
    for el in container.find_all(["h1", "h2", "h3", "h4", "img"]):
        if el.name in ("h1", "h2", "h3", "h4"):
            current_heading = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
            continue
        raw_src = (
            el.get("data-lazy-src")
            or el.get("data-src")
            or el.get("data-original")
            or el.get("src")
            or ""
        )
        src = str(raw_src).strip()
        if not src or src.startswith("data:") or src.endswith((".svg", ".gif", ".ico")):
            continue
        if re.search(r"(?:^|[/_\-.])(logo|avatar|icon|emoji|banner|gravatar|pixel|ads|adserver)(?:[/_\-.]|$)", src.lower()):
            continue
        # 濾掉明顯小圖示
        try:
            w = int(str(el.get("width") or "0").replace("px", ""))
            if 0 < w < 180:
                continue
        except ValueError:
            pass
        full_url = urllib.parse.urljoin(base_url, src)
        if not full_url.startswith(("http://", "https://")) or full_url in seen_urls:
            continue
        seen_urls.add(full_url)
        alt = str(el.get("alt") or el.get("title") or "").strip()
        images.append({
            "url": full_url,
            "heading": current_heading,
            "alt": alt,
        })
        if len(images) >= 40:
            break
    return images


def fetch_article_bundle(url: str) -> tuple[str, list[dict[str, str]]]:
    """一次抓取攻略文章正文與正文圖片清單。"""
    if _is_test_mode() or not url:
        return "", []
    _polite_wait(url)
    text = ""
    images: list[dict[str, str]] = []
    try:
        resp = httpx.get(url, headers=DEFAULT_HEADERS, timeout=12, follow_redirects=True)
        if resp.status_code == 200 and "html" in (resp.headers.get("content-type") or "html").lower():
            text = _extract_article_text_from_html(resp.text)
            images = _extract_article_images(resp.text, str(resp.url))
    except Exception:
        text = ""

    if len(text) < 280 and getattr(web_enrich, "_CRAWL4AI_AVAILABLE", False):
        try:
            pages = web_enrich._run_async(web_enrich._fetch_pages([url]))
            md = (pages or {}).get(url) or ""
            if len(md) > len(text):
                text = md[:MAX_ARTICLE_CHARS]
        except Exception:
            pass
    return text.strip(), images


def fetch_article_content(url: str) -> str:
    """抓單篇攻略文章正文。先用輕量 httpx + BeautifulSoup，內容太少才視情況退回 crawl4ai。"""
    text, _ = fetch_article_bundle(url)
    return text


def build_photo_thumb_url(query: str) -> str:
    """免金鑰的實景／料理縮圖網址（Bing 圖片縮圖 CDN），作為無原文圖片時的穩定後備。"""
    q = re.sub(r"\s+", " ", (query or "").strip())
    if not q:
        return ""
    return f"https://tse2.mm.bing.net/th?q={urllib.parse.quote(q)}&w=380&h=260&c=7&rs=1&p=0"


def google_maps_search_url(query: str) -> str:
    q = (query or "").strip()
    if not q:
        return ""
    return f"https://www.google.com/maps/search/?api=1&query={urllib.parse.quote(q)}"


# ---------- YouTube 搜尋、資訊欄、章節與字幕抓取 ----------

def _yt_text(obj: Any) -> str:
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict):
        if "simpleText" in obj:
            return str(obj["simpleText"])
        if "runs" in obj and isinstance(obj["runs"], list):
            return "".join(str(r.get("text") or "") for r in obj["runs"] if isinstance(r, dict))
    return ""


def search_youtube_videos(query: str, max_results: int = DEFAULT_MAX_YOUTUBE) -> list[dict[str, Any]]:
    """免 API Key 搜尋 YouTube 旅遊／美食推薦影片（解析 ytInitialData）。"""
    if _is_test_mode():
        return []
    url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(query)}&hl=zh-TW&gl=TW"
    try:
        resp = httpx.get(url, headers=DEFAULT_HEADERS, timeout=14, follow_redirects=True)
        if resp.status_code != 200:
            return []
    except Exception:
        return []

    data = _extract_balanced_json(resp.text, "var ytInitialData =")
    if not data:
        data = _extract_balanced_json(resp.text, "ytInitialData =")
    if not data:
        return []

    videos: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    def _walk(node: Any) -> None:
        if len(videos) >= max_results * 2:
            return
        if isinstance(node, dict):
            vr = node.get("videoRenderer")
            if isinstance(vr, dict):
                vid = str(vr.get("videoId") or "").strip()
                title = _yt_text(vr.get("title")).strip()
                if vid and title and vid not in seen_ids:
                    duration = _yt_text(vr.get("lengthText")).strip()
                    # 排除直播或超短 Shorts（一般旅遊整理片至少 1 分鐘以上）
                    dur_sec = parse_timestamp_seconds(duration)
                    if duration and (dur_sec is None or dur_sec >= 60):
                        seen_ids.add(vid)
                        channel = _yt_text(vr.get("ownerText") or vr.get("longBylineText")).strip()
                        views = _yt_text(vr.get("viewCountText") or vr.get("shortViewCountText")).strip()
                        published = _yt_text(vr.get("publishedTimeText")).strip()
                        thumbs = ((vr.get("thumbnail") or {}).get("thumbnails") or [])
                        thumb = str(thumbs[-1].get("url") or "") if thumbs else f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
                        snippet = _yt_text(vr.get("detailedMetadataSnippets", [{}])[0].get("snippetText") if vr.get("detailedMetadataSnippets") else vr.get("descriptionSnippet")).strip()
                        videos.append({
                            "video_id": vid,
                            "title": title,
                            "channel": channel,
                            "views": views,
                            "duration": duration,
                            "published": published,
                            "thumbnail": thumb,
                            "snippet": snippet,
                            "url": f"https://www.youtube.com/watch?v={vid}",
                        })
                return
            for val in node.values():
                _walk(val)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(data)
    return videos[:max_results]


def _extract_yt_chapters(description: str) -> list[dict[str, Any]]:
    chapters: list[dict[str, Any]] = []
    for line in (description or "").splitlines():
        m = re.match(r"^\s*[\[\(]?((?:\d{1,2}:)?\d{1,2}:\d{2})[\]\)]?\s*[-–—|：:📍👉•·]?\s*(.+)$", line)
        if m:
            ts = m.group(1).strip()
            label = m.group(2).strip()
            if label and len(label) <= 120:
                chapters.append({
                    "timestamp": ts,
                    "seconds": parse_timestamp_seconds(ts) or 0,
                    "label": label,
                })
    return chapters


def _fetch_yt_caption_text(caption_tracks: list[dict]) -> str:
    """從 captionTracks 挑最適合的字幕（繁中 > 中文 > 英 > 日）抓一小段精華文字。"""
    if not caption_tracks or _is_test_mode():
        return ""
    preferred_langs = ("zh-TW", "zh-Hant", "zh-HK", "zh-Hans", "zh", "en", "ja")

    def _track_rank(track: dict) -> tuple[int, int]:
        lang = str(track.get("languageCode") or "")
        is_asr = 1 if track.get("kind") == "asr" else 0
        for i, code in enumerate(preferred_langs):
            if lang.lower() == code.lower() or lang.lower().startswith(code.lower() + "-"):
                return (i, is_asr)
        return (len(preferred_langs), is_asr)

    ordered = sorted(
        [t for t in caption_tracks if isinstance(t, dict) and t.get("baseUrl")],
        key=_track_rank,
    )
    if not ordered:
        return ""
    base_url = str(ordered[0]["baseUrl"])
    sep = "&" if "?" in base_url else "?"
    try:
        resp = httpx.get(f"{base_url}{sep}fmt=json3", headers=DEFAULT_HEADERS, timeout=10)
        if resp.status_code == 200 and resp.text.strip().startswith("{"):
            data = resp.json()
            chunks: list[str] = []
            for ev in (data.get("events") or []):
                segs = ev.get("segs") or []
                line = "".join(str(s.get("utf8") or "") for s in segs if isinstance(s, dict)).strip()
                line = re.sub(r"\s+", " ", line)
                if line:
                    chunks.append(line)
            return " ".join(chunks)[:MAX_YT_CAPTION_CHARS]
    except Exception:
        pass

    try:
        resp = httpx.get(base_url, headers=DEFAULT_HEADERS, timeout=10)
        if resp.status_code == 200 and "<text" in resp.text:
            soup = BeautifulSoup(resp.text, "lxml-xml")
            parts = [html.unescape(t.get_text(" ", strip=True)) for t in soup.find_all("text")]
            return re.sub(r"\s+", " ", " ".join(p for p in parts if p))[:MAX_YT_CAPTION_CHARS]
    except Exception:
        pass
    return ""


def fetch_youtube_detail(video: dict[str, Any]) -> dict[str, Any]:
    """抓單部 YouTube 影片的完整資訊欄、章節時間軸，資訊欄偏短時補抓字幕。"""
    out = dict(video)
    out.setdefault("description", "")
    out.setdefault("chapters", [])
    out.setdefault("transcript", "")
    vid = video.get("video_id")
    if _is_test_mode() or not vid:
        return out

    url = f"https://www.youtube.com/watch?v={vid}&hl=zh-TW"
    try:
        resp = httpx.get(url, headers=DEFAULT_HEADERS, timeout=14, follow_redirects=True)
        if resp.status_code != 200:
            return out
    except Exception:
        return out

    player = _extract_balanced_json(resp.text, "var ytInitialPlayerResponse =")
    if not player:
        player = _extract_balanced_json(resp.text, "ytInitialPlayerResponse =")
    if not isinstance(player, dict):
        return out

    details = player.get("videoDetails") or {}
    desc = str(details.get("shortDescription") or "").strip()
    out["description"] = desc[:MAX_YT_DESC_CHARS]
    out["chapters"] = _extract_yt_chapters(desc)
    if not out.get("channel") and details.get("author"):
        out["channel"] = str(details["author"])

    # 資訊欄沒有章節時間軸（常只有贊助連結／設備介紹）或偏短時，自動補抓字幕
    if len(out["chapters"]) < 2 or len(desc) < 400:
        cap_tracks = (
            ((player.get("captions") or {}).get("playerCaptionsTracklistRenderer") or {})
            .get("captionTracks") or []
        )
        if cap_tracks:
            out["transcript"] = _fetch_yt_caption_text(cap_tracks)
    return out


# ---------- LLM 功課彙整與去重 ----------

_SYSTEM_TRAVEL_RESEARCH = """你是幫旅人「出發前爬文做功課」的旅遊研究助理。
你會收到多篇從網路爬取的部落格攻略文章（標記 [W1], [W2]...）與多部 YouTube 旅遊影片的資訊欄／章節／字幕（標記 [Y1], [Y2]...）。

你的工作是像旅人平常做功課一樣，**完整整理出別人實際推薦的餐廳、咖啡甜點、景點、好玩的地方或購物點**，讓使用者不用自己開十幾個分頁與看一小時影片，就能直接挑選加入行程。

核心規則（務必嚴格遵守）：
1. **只能列出下面來源裡真的有提到的具體地點／店名**。嚴禁憑自己印象補充沒出現過的店或景點。
2. **盡量完整列出**：文章或影片裡常會一口氣推薦 8–20 家店或景點，請完整彙整出來（上限 22 個），不要只挑三五個就草草結束！
3. **跨來源合併去重**：如果同一家店或同一個景點在多篇文章／影片都有被推薦（例如 [W1] 和 [Y2] 都推「美津の大阪燒」或「清水寺」），**務必合併成同一筆**，把每個來源的推薦說法分別放進 `mentions` 陣列裡 —— 這樣使用者一眼就知道哪些是「多人一致狂推」的共識名店！
4. **不要把整座城市、行政區或空泛詞當成一個點**（例如「大阪」「道頓堀美食」「京都拉麵」不是具體地點，但「黑門市場」「錦市場」「心齋橋筋商店街」這種具體可去的地方可以）。
5. 每個地點都要寫出**真正有做功課價值的細節**（來自原文）：
   - `name`: 店名或景點名稱（繁體中文慣用名，若有原文店名寫在 `local_name`）
   - `local_name`: 日文／韓文／英文原名（原文有寫才填，沒有就 null）
   - `category`: 只能從 `"food"`（餐廳美食）、`"sight"`（景點好玩）、`"cafe"`（咖啡甜點）、`"shop"`（逛街伴手禮）、`"activity"`（體驗／夜景／樂園）選一個
   - `area`: 所在區域或車站（例如「難波」「梅田」「東山」「銀座」，沒有就 null）
   - `address`: 原文提到的詳細地址（有就填，沒有就 null）
   - `station_hint`: 交通方式或最近車站步行距離（例如「銀座站步行 4 分」「難波站 B14 出口 3 分鐘」，有就填，沒有就 null）
   - `hours_hint`: 營業時間與公休日（例如「11:00–22:00，週三公休」，原文有寫才填，沒有就 null）
   - `summary`: 1–2 句具體說明為什麼大家推薦這裡
   - `recommended_items`: 陣列，列出原文明確推薦的「必點餐點／必買商品／必看體驗」，並盡量帶上原文提到的單品價錢（例如 `[{"name": "濃厚雞白湯拉麵", "price": "¥1,200"}, {"name": "叉燒飯", "price": "¥450"}]`，沒提到價錢 `price` 填 null，最多 4 項）
   - `highlights`: 陣列，列出其他亮點特色（1–4 條，講具體項目，不寫空話）
   - `tips`: 陣列，列出原文提到的「實用提醒」（排隊時間、預約方式、最佳時段、踩雷提醒等，原文有寫才列，沒有給空陣列）
   - `price_hint`: 每人消費區間或門票價錢（例如「約 ¥1,000–1,500」「套餐 ¥3,800 起」「門票 ¥400」「免費入場」，原文沒寫就 null）
   - `tags`: 1–4 個短標籤（例如「必吃」「排隊名店」「在地隱藏」「高CP值」「親子友善」「夜景」「順遊」）
   - `search_query`: 拿去 Google Maps / OSM 定位的精準查詢字串，務必帶城市名（例如「大阪 美津の お好み焼き」）
   - `mentions`: 陣列，列出哪幾個來源推薦了它：
     `{"ref": "W1" 或 "Y2", "quote": "這個來源怎麼評價／推薦它（15–60字具體重點）", "timestamp": "03:25"（僅 YT 資訊欄有明確時間軸時填，否則 null）}`
6. 另外給一段 `overview`（2–3 句話）：總結這輪爬到的文章與 YT 影片整體重點（熱門聚集區域、大家普遍推薦的玩法或共同注意事項）。

只回傳單一合法 JSON 物件：
{
  "overview": "...",
  "spots": [
    {
      "name": "...",
      "local_name": null,
      "category": "food",
      "area": "...",
      "address": null,
      "station_hint": null,
      "hours_hint": null,
      "summary": "...",
      "recommended_items": [{"name": "...", "price": "¥1,200"}],
      "highlights": ["..."],
      "tips": ["..."],
      "price_hint": "約 ¥1,000–1,500",
      "tags": ["..."],
      "search_query": "...",
      "mentions": [
        {"ref": "W1", "quote": "...", "timestamp": null},
        {"ref": "Y1", "quote": "...", "timestamp": "04:12"}
      ]
    }
  ]
}"""


def _build_research_prompt(
    topic: str,
    destination: str,
    category: str,
    web_sources: list[dict[str, Any]],
    yt_sources: list[dict[str, Any]],
) -> str:
    cat_label = (CATEGORIES.get(category) or CATEGORIES["all"])["label"]
    sections: list[str] = [
        f"旅遊目的地：{destination or topic}",
        f"使用者想找的主題：{topic}（類型偏向：{cat_label}）",
        "",
    ]

    if web_sources:
        sections.append("=== 網路攻略文章 ===")
        for src in web_sources:
            ref = src["ref"]
            body = (src.get("content") or src.get("snippet") or "").strip()
            sections.append(
                f"[{ref}] 標題：{src.get('title')}\n"
                f"網站：{src.get('domain')} | 網址：{src.get('url')}\n"
                f"內文節錄：\n{body[:MAX_ARTICLE_CHARS]}\n"
            )

    if yt_sources:
        sections.append("=== YouTube 旅遊影片 ===")
        for src in yt_sources:
            ref = src["ref"]
            parts = [
                f"[{ref}] 影片標題：{src.get('title')}",
                f"頻道：{src.get('channel') or '未知'} | 觀看：{src.get('views') or '未知'} | 片長：{src.get('duration') or '未知'}",
                f"網址：{src.get('url')}",
            ]
            if src.get("description"):
                parts.append(f"資訊欄內容：\n{src['description'][:MAX_YT_DESC_CHARS]}")
            elif src.get("snippet"):
                parts.append(f"簡介：{src['snippet']}")
            if src.get("transcript"):
                parts.append(f"字幕節錄：\n{src['transcript'][:MAX_YT_CAPTION_CHARS]}")
            sections.append("\n".join(parts) + "\n")

    return "\n".join(sections)


def _heuristic_extract_spots(
    destination: str,
    category: str,
    web_sources: list[dict[str, Any]],
    yt_sources: list[dict[str, Any]],
) -> dict[str, Any]:
    """當 LLM 無法使用時的規則式備援：直接從 YT 時間軸章節與文章標題抽出推薦點。"""
    default_cat = category if category in ("food", "sight", "cafe", "shop", "activity") else "sight"
    by_norm: dict[str, dict[str, Any]] = {}

    def _add(name: str, ref: str, quote: str, timestamp: str | None = None, cat: str = default_cat) -> None:
        clean = re.sub(r"^[#\-*•\d\.、\s📍【\[DAYday\d+\s早餐午餐晚餐宵夜]+", "", name).strip(" ：:|｜-–—】]")
        clean = re.split(r"[｜|（(—–]|(?:\s+-\s+)", clean)[0].strip()
        if len(clean) < 2 or len(clean) > 36:
            return
        if any(skip in clean for skip in ("開始", "總結", "結尾", "前言", "目錄", "片頭", "介紹", "推薦", "地圖", "行程總覽")):
            return
        norm = re.sub(r"\s+", "", clean).casefold()
        if norm in by_norm:
            existing = by_norm[norm]
            if not any(m["ref"] == ref for m in existing["mentions"]):
                existing["mentions"].append({"ref": ref, "quote": quote[:80], "timestamp": timestamp})
            return
        if len(by_norm) >= MAX_SPOTS_RETURNED:
            return
        by_norm[norm] = {
            "name": clean,
            "local_name": None,
            "category": cat,
            "area": None,
            "summary": quote[:120] or f"來自旅遊攻略推薦的{clean}。",
            "highlights": [],
            "tips": [],
            "price_hint": None,
            "tags": ["功課推薦"],
            "search_query": f"{destination} {clean}".strip(),
            "mentions": [{"ref": ref, "quote": quote[:80] or clean, "timestamp": timestamp}],
        }

    # 1. YouTube 章節時間軸（通常是旅遊 YouTuber 整理的完整店家清單）
    for src in yt_sources:
        ref = src["ref"]
        for ch in (src.get("chapters") or []):
            label = str(ch.get("label") or "")
            ts = ch.get("timestamp")
            inferred_cat = (
                "cafe" if any(k in label for k in ("咖啡", "甜點", "下午茶", "鬆餅", "布丁"))
                else "food" if any(k in label for k in ("早餐", "午餐", "晚餐", "宵夜", "拉麵", "燒肉", "壽司", "居酒屋", "牛舌", "飯", "麵", "吃"))
                else "shop" if any(k in label for k in ("逛街", "買", "伴手禮", "百貨", "藥妝"))
                else default_cat
            )
            _add(label, ref, f"影片章節介紹：{label}", timestamp=ts, cat=inferred_cat)

    # 2. 文章小標題（## 1. 店名）
    for src in web_sources:
        ref = src["ref"]
        content = src.get("content") or ""
        for line in content.splitlines():
            if not line.startswith("## "):
                continue
            heading = line[3:].strip()
            if re.match(r"^(?:Top\s*\d+|\d+[\.、\)])|【", heading, re.IGNORECASE):
                _add(heading, ref, f"攻略重點介紹：{heading}", cat=default_cat)

    return {
        "overview": f"已從 {len(web_sources)} 篇網路文章與 {len(yt_sources)} 部 YouTube 影片擷取推薦清單（規則式擷取模式）。",
        "spots": list(by_norm.values()),
    }


def _match_article_photo(
    name: str,
    local_name: str | None,
    mentions: list[dict[str, Any]],
    source_map: dict[str, dict[str, Any]],
) -> str | None:
    """優先從推薦該地點的部落格文章裡，挑出對應標題或 alt 的真實圖片。"""
    tokens = []
    for raw in (name, local_name):
        s = re.sub(r"[\s（）()【】「」]", "", str(raw or "")).casefold()
        if len(s) >= 2:
            tokens.append(s)
            if len(s) >= 4:
                tokens.append(s[:4])
    if not tokens:
        return None
    for m in mentions:
        src = source_map.get(m.get("ref") or "")
        if not src or src.get("type") != "web":
            continue
        for img in (src.get("images") or []):
            hay = re.sub(r"[\s（）()【】「」]", "", f"{img.get('heading', '')} {img.get('alt', '')}").casefold()
            if any(tok in hay for tok in tokens):
                return img["url"]
    return None


def _normalize_synthesized(
    raw: dict[str, Any],
    destination: str,
    source_map: dict[str, dict[str, Any]],
) -> tuple[str, list[dict[str, Any]]]:
    overview = str(raw.get("overview") or "").strip()
    valid_cats = {"food", "sight", "cafe", "shop", "activity"}
    spots: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    for idx, entry in enumerate(raw.get("spots") or []):
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        if not name:
            continue
        norm = re.sub(r"\s+", "", name).casefold()
        if norm in seen_names:
            continue
        seen_names.add(norm)

        cat = str(entry.get("category") or "sight").strip().lower()
        if cat not in valid_cats:
            cat = "sight"

        raw_mentions = entry.get("mentions") or []
        mentions: list[dict[str, Any]] = []
        seen_refs: set[str] = set()
        web_cnt = 0
        yt_cnt = 0
        for m in raw_mentions:
            if not isinstance(m, dict):
                continue
            ref = str(m.get("ref") or "").strip().upper()
            src = source_map.get(ref)
            if not src or ref in seen_refs:
                continue
            seen_refs.add(ref)
            ts = str(m.get("timestamp") or "").strip() or None
            if src["type"] == "youtube":
                yt_cnt += 1
                link_url = youtube_timestamp_url(src["url"], ts)
            else:
                web_cnt += 1
                ts = None
                link_url = src["url"]
            mentions.append({
                "ref": ref,
                "source_type": src["type"],
                "title": src.get("title") or "",
                "author": src.get("channel") or src.get("domain") or "",
                "url": link_url,
                "quote": str(m.get("quote") or "").strip()[:160],
                "timestamp": ts,
            })

        # 跳過完全沒有合法來源佐證的點（防止模型憑空編造）
        if not mentions:
            continue

        recommended_items: list[dict[str, str | None]] = []
        for it in (entry.get("recommended_items") or []):
            if isinstance(it, dict):
                iname = str(it.get("name") or "").strip()
                iprice = str(it.get("price") or "").strip() or None
                if iname:
                    recommended_items.append({"name": iname[:60], "price": iprice[:30] if iprice else None})
            elif isinstance(it, str) and it.strip():
                recommended_items.append({"name": it.strip()[:60], "price": None})
            if len(recommended_items) >= 5:
                break

        highlights = [
            str(h).strip() for h in (entry.get("highlights") or [])
            if isinstance(h, str) and str(h).strip()
        ][:5]
        if not recommended_items and highlights:
            recommended_items = [{"name": h[:60], "price": None} for h in highlights[:3]]
        tips = [
            str(t).strip() for t in (entry.get("tips") or [])
            if isinstance(t, str) and str(t).strip()
        ][:5]
        tags = [
            str(t).strip() for t in (entry.get("tags") or [])
            if isinstance(t, str) and str(t).strip()
        ][:5]

        local_name = str(entry.get("local_name") or "").strip() or None
        search_query = str(entry.get("search_query") or "").strip()
        if not search_query:
            search_query = f"{destination} {local_name or name}".strip()

        # 照片：優先用文章內對應餐點／實景圖，否則給穩定的實景縮圖網址
        photo_url = _match_article_photo(name, local_name, mentions, source_map)
        if not photo_url:
            dish_hint = recommended_items[0]["name"] if recommended_items else ""
            thumb_q = f"{destination} {local_name or name} {dish_hint}".strip()
            photo_url = build_photo_thumb_url(thumb_q)

        mention_count = len(mentions)
        spots.append({
            "name": name,
            "local_name": local_name,
            "category": cat,
            "area": str(entry.get("area") or "").strip() or None,
            "address": str(entry.get("address") or "").strip() or None,
            "station_hint": str(entry.get("station_hint") or "").strip() or None,
            "hours_hint": str(entry.get("hours_hint") or "").strip() or None,
            "summary": str(entry.get("summary") or "").strip(),
            "recommended_items": recommended_items,
            "highlights": highlights,
            "tips": tips,
            "price_hint": str(entry.get("price_hint") or "").strip() or None,
            "tags": tags,
            "photo_url": photo_url,
            "google_maps_url": google_maps_search_url(search_query),
            "search_query": search_query,
            "mentions": mentions,
            "mention_count": mention_count,
            "web_mentions": web_cnt,
            "youtube_mentions": yt_cnt,
            "cross_source": web_cnt > 0 and yt_cnt > 0,
            "_idx": idx,
        })

    # 多人推薦共識（尤其是文章＋YT 同時推薦）排最前面
    spots.sort(key=lambda s: (
        -int(s["mention_count"]),
        -int(bool(s["cross_source"])),
        -(len(s["highlights"]) + len(s["tips"])),
        int(s["_idx"]),
    ))
    for s in spots:
        s.pop("_idx", None)
    return overview, spots[:MAX_SPOTS_RETURNED]


# ---------- SQLite 快取與旅程功課紀錄 ----------

def _make_cache_key(
    destination: str,
    query: str,
    area: str,
    category: str,
    sources: list[str],
) -> str:
    norm = "|".join([
        (destination or "").strip().lower(),
        (area or "").strip().lower(),
        (query or "").strip().lower(),
        (category or "all").strip().lower(),
        ",".join(sorted(sources)),
    ])
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:32]


def _load_cache(cache_key: str) -> dict[str, Any] | None:
    try:
        with get_session() as session:
            row = session.get(TravelResearchCache, cache_key)
            if row is None or not row.payload_json:
                return None
            fetched = row.fetched_at
            if fetched.tzinfo is None:
                fetched = fetched.replace(tzinfo=timezone.utc)
            if _utcnow() - fetched > timedelta(days=CACHE_TTL_DAYS):
                return None
            data = json.loads(row.payload_json)
            if isinstance(data, dict):
                data["cached"] = True
                data["fetched_at"] = fetched.isoformat()
                return data
    except Exception:
        return None
    return None


def _save_cache(
    cache_key: str,
    trip_id: str | None,
    topic: str,
    category: str,
    payload: dict[str, Any],
) -> None:
    try:
        with get_session() as session:
            row = session.get(TravelResearchCache, cache_key)
            if row is None:
                row = TravelResearchCache(cache_key=cache_key)
                session.add(row)
            row.trip_id = trip_id
            row.query = topic
            row.category = category
            row.payload_json = json.dumps(payload, ensure_ascii=False)
            row.fetched_at = _utcnow()
            session.commit()
    except Exception:
        pass


def list_history(trip_id: str, limit: int = 8) -> list[dict[str, Any]]:
    """列出這趟旅程最近做過的爬文功課紀錄（讓使用者重開頁面不必重爬）。"""
    out: list[dict[str, Any]] = []
    try:
        with get_session() as session:
            rows = (
                session.query(TravelResearchCache)
                .filter(TravelResearchCache.trip_id == trip_id)
                .order_by(TravelResearchCache.fetched_at.desc())
                .limit(limit)
                .all()
            )
            for row in rows:
                try:
                    data = json.loads(row.payload_json or "{}")
                except ValueError:
                    continue
                if not isinstance(data, dict):
                    continue
                fetched = row.fetched_at
                if fetched.tzinfo is None:
                    fetched = fetched.replace(tzinfo=timezone.utc)
                out.append({
                    "cache_key": row.cache_key,
                    "topic": data.get("topic") or row.query,
                    "category": row.category or data.get("category") or "all",
                    "spot_count": len(data.get("spots") or []),
                    "web_count": len(data.get("web_sources") or []),
                    "youtube_count": len(data.get("youtube_sources") or []),
                    "fetched_at": fetched.isoformat(),
                    "dossier": data,
                })
    except Exception:
        return []
    return out


# ---------- 主入口：爬文做功課 ----------

def research_places(
    destination: str = "",
    *,
    trip_id: str | None = None,
    query: str = "",
    area: str = "",
    day_index: int | None = None,
    category: str = "all",
    sources: list[str] | None = None,
    max_web: int = DEFAULT_MAX_WEB,
    max_youtube: int = DEFAULT_MAX_YOUTUBE,
    refresh: bool = False,
) -> dict[str, Any]:
    """爬網路攻略文章與 YouTube 影片，整理出一份完整的推薦清單。"""
    dest = (destination or "").strip()
    area_name = (area or "").strip()

    if trip_id:
        trip = trips.get(trip_id)
        if trip is None:
            return {"error": "找不到這趟旅程", "status": 404}
        if not dest:
            dest = (
                trip.get("city_name")
                or trip.get("destination_label")
                or trip.get("destination")
                or ""
            ).strip()
        if day_index is not None and not area_name:
            plan = itinerary.plan(trip_id) or {}
            for d in (plan.get("days") or []):
                if d.get("day_index") == day_index:
                    area_name = str((d.get("area") or {}).get("name") or "").strip()
                    break

    cat = category if category in CATEGORIES else "all"
    wanted_sources = [s.strip().lower() for s in (sources or ["web", "youtube"]) if s and s.strip()]
    wanted_sources = [s for s in wanted_sources if s in ("web", "youtube")]
    if not wanted_sources:
        wanted_sources = ["web", "youtube"]

    topic, web_query, yt_query = _build_queries(dest, query, area=area_name, category=cat)
    cache_key = _make_cache_key(dest, query, area_name, cat, wanted_sources)

    if not refresh:
        cached = _load_cache(cache_key)
        if cached is not None:
            _set_progress(
                trip_id, status="done", phase="done",
                message=f"已從功課快取載入 {len(cached.get('spots') or [])} 個推薦點",
                web_count=len(cached.get("web_sources") or []),
                youtube_count=len(cached.get("youtube_sources") or []),
            )
            return cached

    max_w = max(0, min(int(max_web), 8)) if "web" in wanted_sources else 0
    max_y = max(0, min(int(max_youtube), 6)) if "youtube" in wanted_sources else 0

    _set_progress(
        trip_id, status="running", phase="search",
        message=f"正在搜尋「{topic}」的網路攻略與 YouTube 影片…",
    )

    web_hits: list[dict[str, Any]] = []
    yt_hits: list[dict[str, Any]] = []
    warnings: list[str] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f_web = pool.submit(search_web_articles, web_query, max_w) if max_w > 0 else None
        f_yt = pool.submit(search_youtube_videos, yt_query, max_y) if max_y > 0 else None
        if f_web is not None:
            try:
                web_hits = f_web.result() or []
            except Exception as exc:
                warnings.append(f"網路文章搜尋失敗：{exc}")
        if f_yt is not None:
            try:
                yt_hits = f_yt.result() or []
            except Exception as exc:
                warnings.append(f"YouTube 搜尋失敗：{exc}")

    _set_progress(
        trip_id, status="running", phase="crawl",
        message=f"找到 {len(web_hits)} 篇攻略文章與 {len(yt_hits)} 部 YouTube 影片，正在爬取內容…",
        web_count=len(web_hits), youtube_count=len(yt_hits),
    )

    web_sources: list[dict[str, Any]] = []
    yt_sources: list[dict[str, Any]] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        web_futures = {
            pool.submit(fetch_article_bundle, h["url"]): h for h in web_hits
        }
        yt_futures = {
            pool.submit(fetch_youtube_detail, v): v for v in yt_hits
        }

        for idx, h in enumerate(web_hits, start=1):
            fut = next(f for f, orig in web_futures.items() if orig is h)
            try:
                content, images = fut.result()
            except Exception:
                content, images = "", []
            web_sources.append({
                "ref": f"W{idx}",
                "type": "web",
                "title": h.get("title") or h.get("domain") or h.get("url"),
                "url": h["url"],
                "domain": h.get("domain") or _domain_of(h["url"]),
                "snippet": h.get("snippet") or "",
                "provider": h.get("provider") or "web",
                "content": content,
                "content_chars": len(content),
                "images": images,
            })

        for idx, v in enumerate(yt_hits, start=1):
            fut = next(f for f, orig in yt_futures.items() if orig is v)
            try:
                detail = fut.result() or dict(v)
            except Exception:
                detail = dict(v)
            yt_sources.append({
                "ref": f"Y{idx}",
                "type": "youtube",
                "video_id": detail.get("video_id"),
                "title": detail.get("title") or "",
                "channel": detail.get("channel") or "",
                "views": detail.get("views") or "",
                "duration": detail.get("duration") or "",
                "published": detail.get("published") or "",
                "thumbnail": detail.get("thumbnail") or "",
                "url": detail.get("url") or "",
                "snippet": detail.get("snippet") or "",
                "description": detail.get("description") or "",
                "chapters": detail.get("chapters") or [],
                "transcript": detail.get("transcript") or "",
                "has_transcript": bool(detail.get("transcript")),
            })

    if not web_sources and not yt_sources:
        msg = (
            "測試模式（FLIGHTCLAW_TEST_MODE=1）已封鎖未 stub 的外部網路爬取。"
            if _is_test_mode()
            else "目前查不到相關的網路文章或 YouTube 影片，建議換個關鍵字或放寬條件再試。"
        )
        warnings.append(msg)
        _set_progress(trip_id, status="done", phase="done", message=msg)
        return {
            "ok": True,
            "trip_id": trip_id,
            "destination": dest,
            "area": area_name or None,
            "day_index": day_index,
            "topic": topic,
            "category": cat,
            "web_query": web_query if max_w > 0 else None,
            "youtube_query": yt_query if max_y > 0 else None,
            "overview": msg,
            "spots": [],
            "web_sources": [],
            "youtube_sources": [],
            "warnings": warnings,
            "cached": False,
            "synthesis_mode": "empty",
            "fetched_at": _utcnow().isoformat(),
            "_refs": [],
        }

    _set_progress(
        trip_id, status="running", phase="synthesize",
        message=f"已爬取 {len(web_sources)} 篇文章與 {len(yt_sources)} 部 YT 影片，正在彙整推薦清單…",
        web_count=len(web_sources), youtube_count=len(yt_sources),
    )

    source_map: dict[str, dict[str, Any]] = {
        s["ref"]: s for s in (web_sources + yt_sources)
    }

    prompt = _build_research_prompt(topic, dest, cat, web_sources, yt_sources)
    synthesis_mode = "llm"
    try:
        with usage.attribute("itinerary", trip_id or dest):
            raw_parsed = agent.complete_json(
                _SYSTEM_TRAVEL_RESEARCH,
                prompt,
                operation="itinerary.travel_research",
            )
        if not isinstance(raw_parsed, dict) or not (raw_parsed.get("spots") or []):
            raise ValueError("LLM 回傳空的推薦清單")
    except Exception as exc:
        synthesis_mode = "heuristic"
        warnings.append(f"AI 彙整暫時無法使用（{exc}），已改用規則式擷取列出來源中的推薦地點。")
        raw_parsed = _heuristic_extract_spots(dest, cat, web_sources, yt_sources)

    overview, spots = _normalize_synthesized(raw_parsed, dest, source_map)
    if not spots and synthesis_mode == "llm":
        # 萬一 LLM 給的 refs 全部無效，退回規則式再抓一次確保不白跑
        fallback = _heuristic_extract_spots(dest, cat, web_sources, yt_sources)
        fb_overview, fb_spots = _normalize_synthesized(fallback, dest, source_map)
        if fb_spots:
            spots = fb_spots
            overview = overview or fb_overview
            synthesis_mode = "heuristic"

    # 回傳給前端的來源摘要不需要把整篇 3000 字原文塞進去（保持 JSON 輕快）
    public_web_sources = [
        {
            "ref": s["ref"],
            "title": s["title"],
            "url": s["url"],
            "domain": s["domain"],
            "snippet": s["snippet"][:200],
            "provider": s["provider"],
            "crawled": s["content_chars"] > 120,
        }
        for s in web_sources
    ]
    public_yt_sources = [
        {
            "ref": s["ref"],
            "video_id": s["video_id"],
            "title": s["title"],
            "channel": s["channel"],
            "views": s["views"],
            "duration": s["duration"],
            "published": s["published"],
            "thumbnail": s["thumbnail"],
            "url": s["url"],
            "chapter_count": len(s.get("chapters") or []),
            "has_transcript": s.get("has_transcript", False),
        }
        for s in yt_sources
    ]

    refs = [
        {"title": s["title"], "label": s["title"], "url": s["url"], "source": s["domain"]}
        for s in public_web_sources
    ] + [
        {"title": s["title"], "label": s["title"], "url": s["url"], "source": f"YouTube · {s['channel']}"}
        for s in public_yt_sources
    ]

    result: dict[str, Any] = {
        "ok": True,
        "cache_key": cache_key,
        "trip_id": trip_id,
        "destination": dest,
        "area": area_name or None,
        "day_index": day_index,
        "topic": topic,
        "category": cat,
        "web_query": web_query if max_w > 0 else None,
        "youtube_query": yt_query if max_y > 0 else None,
        "overview": overview or f"共整理 {len(public_web_sources)} 篇攻略文章與 {len(public_yt_sources)} 部 YouTube 影片，找到 {len(spots)} 個推薦地點。",
        "spots": spots,
        "web_sources": public_web_sources,
        "youtube_sources": public_yt_sources,
        "warnings": warnings,
        "cached": False,
        "synthesis_mode": synthesis_mode,
        "fetched_at": _utcnow().isoformat(),
        "_refs": refs,
    }

    if spots or public_web_sources or public_yt_sources:
        _save_cache(cache_key, trip_id, topic, cat, result)

    _set_progress(
        trip_id, status="done", phase="done",
        message=f"完成！從 {len(public_web_sources)} 篇文章、{len(public_yt_sources)} 部 YT 影片整理出 {len(spots)} 個推薦地點",
        web_count=len(public_web_sources), youtube_count=len(public_yt_sources),
    )
    return result


# ---------- 一鍵加入行程（帶入座標查證 + 功課筆記與來源連結） ----------

def add_researched_spot(
    trip_id: str,
    spot: dict[str, Any],
    *,
    day_index: int | None = None,
    meal_slot: str | None = None,
    replace_meal: bool = True,
) -> dict[str, Any]:
    """把爬文功課裡的一個推薦地點加入行程或候選清單，自動查座標並保留攻略筆記與出處連結。"""
    trip = trips.get(trip_id)
    if trip is None:
        return {"error": "找不到這趟旅程", "status": 404}

    name = str(spot.get("name") or "").strip()
    if not name:
        return {"error": "地點名稱不可為空", "status": 400}

    cat = str(spot.get("category") or "sight").strip().lower()
    kind_map = {
        "food": "food",
        "cafe": "food",
        "sight": "sight",
        "shop": "shop",
        "activity": "activity",
    }
    kind = kind_map.get(cat, "sight")

    dest = (
        trip.get("city_name")
        or trip.get("destination_label")
        or trip.get("destination")
        or ""
    ).strip()
    search_query = str(spot.get("search_query") or f"{dest} {name}").strip()

    # 嘗試用地圖層（Google / OSM）驗證真實座標、地址與營業時間
    place_hit: dict[str, Any] | None = None
    map_warning: str | None = None
    try:
        if maps_client.configured():
            found = maps_places.search(search_query, limit=1, expected_name=name, trip_id=trip_id)
            cand = (found.get("places") or [None])[0]
            if cand and cand.get("place_like", True):
                place_hit = cand
            else:
                map_warning = f"地圖未找到「{name}」精確位置，已先以文字方式加入，稍後可手動補定位。"
    except Exception as exc:
        map_warning = f"地圖定位暫時失敗（{exc}），已先以文字方式加入。"

    # 組合功課筆記：簡短總結寫進 note，詳細分類寫進 web_tips（行程卡片會自動畫表格！）
    summary = str(spot.get("summary") or "").strip()
    rec_items = [
        it for it in (spot.get("recommended_items") or [])
        if isinstance(it, dict) and str(it.get("name") or "").strip()
    ]
    highlights = [str(h).strip() for h in (spot.get("highlights") or []) if str(h).strip()]
    tips_list = [str(t).strip() for t in (spot.get("tips") or []) if str(t).strip()]
    price_hint = str(spot.get("price_hint") or "").strip()
    hours_hint = str(spot.get("hours_hint") or "").strip()
    station_hint = str(spot.get("station_hint") or "").strip()
    spot_addr = str(spot.get("address") or "").strip() or None
    photo_url = str(spot.get("photo_url") or "").strip() or None
    mentions = [m for m in (spot.get("mentions") or []) if isinstance(m, dict)]

    dish_texts = [
        f"{it['name']}（{it['price']}）" if it.get("price") else str(it["name"])
        for it in rec_items[:4]
    ]
    note_parts = []
    if summary:
        note_parts.append(summary)
    if dish_texts:
        note_parts.append("必推：" + "、".join(dish_texts[:3]))
    elif highlights:
        note_parts.append("必推：" + "、".join(highlights[:3]))
    if price_hint:
        note_parts.append(f"價位：{price_hint}")
    note = "｜".join(note_parts) or None

    web_tips: list[dict[str, str]] = []
    for d in dish_texts[:4]:
        web_tips.append({"label": "推薦餐點／看點", "text": d})
    if not dish_texts:
        for h in highlights[:4]:
            web_tips.append({"label": "必吃／看點", "text": h})
    if price_hint:
        web_tips.append({"label": "價位參考", "text": price_hint})
    if hours_hint:
        web_tips.append({"label": "營業／公休", "text": hours_hint})
    if station_hint:
        web_tips.append({"label": "交通位置", "text": station_hint})
    for t in tips_list[:4]:
        web_tips.append({"label": "注意事項", "text": t})
    for m in mentions[:4]:
        author = str(m.get("author") or m.get("title") or "").strip()
        quote = str(m.get("quote") or "").strip()
        ts = str(m.get("timestamp") or "").strip()
        if quote:
            prefix = f"【{author}{(' ' + ts) if ts else ''}】" if author else ""
            web_tips.append({"label": "網友推薦", "text": f"{prefix}{quote}"})

    web_sources: list[str] = []
    for m in mentions:
        u = str(m.get("url") or "").strip()
        if u.startswith(("http://", "https://")) and u not in web_sources:
            web_sources.append(u)

    itinerary_versions.touch(trip_id, "edit")
    if replace_meal and day_index is not None and meal_slot and kind == "food":
        plan_now = itinerary.plan(trip_id) or {}
        day_now = next((d for d in (plan_now.get("days") or []) if d.get("day_index") == day_index), None)
        for existing in ((day_now or {}).get("items") or []) + ((day_now or {}).get("overflow") or []):
            if existing.get("meal_slot") == meal_slot:
                itinerary.delete_item(existing["id"])

    payload_to_save = dict(place_hit) if place_hit else {}
    if photo_url and not (payload_to_save.get("photo") or {}).get("name"):
        payload_to_save["photo"] = {"name": photo_url, "attribution": "網路實景縮圖"}

    with usage.attribute("itinerary", trip_id):
        if place_hit:
            created = itinerary.add_item(
                trip_id,
                place_hit.get("name") or name,
                day_index=day_index,
                kind=kind,
                lat=place_hit.get("lat"),
                lon=place_hit.get("lon"),
                address=place_hit.get("address") or spot_addr,
                place_id=place_hit.get("place_id"),
                hours_json=place_hit.get("hours_json"),
                note=note,
                source="research",
                meal_slot=meal_slot if kind == "food" else None,
                place_payload=payload_to_save or place_hit,
            )
        else:
            created = itinerary.add_item(
                trip_id,
                name,
                day_index=day_index,
                kind=kind,
                address=spot_addr,
                note=note,
                source="research",
                meal_slot=meal_slot if kind == "food" else None,
                place_payload=payload_to_save or None,
            )

    if created is None:
        return {"error": "加入行程失敗", "status": 500}
    if created.get("error"):
        return {"error": created["error"], "status": 400}

    if web_tips or web_sources:
        itinerary.set_web_tips(created["id"], web_tips, web_sources)

    if day_index is not None:
        if meal_slot and kind == "food":
            try:
                from . import itinerary_meals
            except ImportError:
                import itinerary_meals
            itinerary_meals._slot_into_place(trip_id, day_index, created["id"], meal_slot)
        itinerary.schedule_day(trip_id, day_index, optimise=False)

    return {
        "added": True,
        "item": created,
        "verified_on_map": place_hit is not None,
        "warning": map_warning,
    }


# ---------- Chat Agent 工具（讓右下角 AI 助理也能直接爬文＋爬 YT 做功課） ----------

def _tool_research_travel_spots(
    destination: str = "",
    query: str = "",
    category: str = "all",
    trip_id: str | None = None,
    day_index: int | None = None,
    sources: list[str] | None = None,
) -> dict[str, Any]:
    res = research_places(
        destination=destination,
        trip_id=trip_id,
        query=query,
        day_index=day_index,
        category=category,
        sources=sources,
    )
    if res.get("error"):
        return res
    # 給聊天助理的回傳保持精簡但完整（含所有推薦點、亮點、提醒與原始連結）
    return {
        "ok": True,
        "topic": res.get("topic"),
        "overview": res.get("overview"),
        "web_source_count": len(res.get("web_sources") or []),
        "youtube_source_count": len(res.get("youtube_sources") or []),
        "spots": res.get("spots") or [],
        "web_sources": res.get("web_sources") or [],
        "youtube_sources": res.get("youtube_sources") or [],
        "warnings": res.get("warnings") or [],
        "_refs": res.get("_refs") or [],
    }


TOOL_SPECS: list[dict[str, Any]] = [
    {
        "schema": {
            "type": "function",
            "function": {
                "name": "research_travel_spots",
                "description": (
                    "像旅人出發前做功課一樣，實際爬取網路旅遊攻略文章與 YouTube 旅遊影片（含資訊欄、時間軸與字幕），"
                    "跨來源彙整多人推薦的餐廳美食、咖啡甜點、好玩景點、逛街與體驗清單，附必吃／看點、排隊預約提醒與原始文章／YT 時間軸連結。"
                    "適合使用者問「幫我找大阪必吃餐廳」「爬文看京都嵐山好玩的地方」「YT 推薦的首爾美食」時呼叫。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "destination": {"type": "string", "description": "目的地城市或區域，例如：大阪、京都 嵐山、首爾 聖水洞"},
                        "query": {"type": "string", "description": "更具體的需求或關鍵字，例如：拉麵、親子景點、隱藏咖啡廳、宵夜"},
                        "category": {
                            "type": "string",
                            "enum": ["all", "food", "sight", "cafe", "shop", "activity"],
                            "description": "類別：all（美食+景點）、food（餐廳美食）、sight（景點好玩）、cafe（咖啡甜點）、shop（逛街伴手禮）、activity（體驗玩法）",
                        },
                        "trip_id": {"type": "string", "description": "若針對某趟已建立的旅程做功課，傳入 trip_id 可自動帶入目的地並存入功課紀錄"},
                        "day_index": {"type": "integer", "description": "可選，指定針對旅程第幾天所在區域做功課"},
                        "sources": {
                            "type": "array",
                            "items": {"type": "string", "enum": ["web", "youtube"]},
                            "description": "要爬取的來源，預設同時爬 web（網路文章）與 youtube（YT 影片）",
                        },
                    },
                },
            },
        },
        "impl": _tool_research_travel_spots,
        "label": lambda a: f"📚 爬文與 YT 做功課「{str(a.get('destination') or a.get('query') or '旅遊')[:20]}」",
        "mutating": False,
    }
]
