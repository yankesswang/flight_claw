"""食べログ：日本人真正在看的那個分數，以及「這家在賣什麼」。

## 為什麼要它

Google 的星等在日本幾乎不分辨得出好壞 —— 一條街上五家拉麵店全部 4.3 到 4.6。
食べログ的分數尺度完全不同：**3.5 分就是前 5%、4.0 以上全國不到 0.3%**，
而且它的評分者是當地人。使用者的原話：「可以優先從 tabelog 高分下手」。

它同時解掉另一半的要求 —— 「要說什麼好吃、特色是啥」。排行頁上每一家都帶著：

    4.52 ／ 583 人 ／ 四条駅 330m ／ 日本料理 ／ ￥30,000～
    「丹波の松茸、間人の蟹、そして京野菜――至高の食材を"匠の技"で仕上げる」

那句話是**食べログ 上寫的**，不是誰生成的。這一點跟 `itinerary_meals` 的原則一致：
畫面上的每一句都要說得出是誰說的。

## 抓法：純 HTTP，不用瀏覽器

實測（2026-08-28）：

| 頁面 | 結果 |
|---|---|
| 關鍵字搜尋 `rstLst/?sk=…` | ❌ React 渲染，HTML 裡只有查詢參數 |
| **地區排行 `/kyoto/A2601/A260201/rstLst/?SrtT=rt`** | ✅ 伺服器直出，20 家全欄位 |
| 縣頁 `/kyoto/`、市頁 `/kyoto/A2601/` | ✅ 伺服器直出，可以問出下一層的區域碼 |
| 店家詳情頁 | ✅ JSON-LD 裡有分數、類別、價位 |

所以流程是**由上往下問區域碼，再抓那一區的排行**，全部是普通 GET。
不需要 Playwright（`stays/booking_scrape.py` 那一套的成本是每次 30–60 秒的真 Chrome，
這裡不必付）。

唯一的例外是**純 HTTP 被擋的那一天**：`_get` 失敗時會用 crawl4ai（開 stealth 的
真 Chrome，跟 `web_enrich.py`／`docs/crawl4ai-scraping-research.md` 同一套）再試
一次。平常那條路一次都不會走到 —— 排行頁是伺服器直出的，普通 GET 就夠。

## 對別人的網站要有禮貌

一次規劃會問到十幾個區域，而這是別人的伺服器：

  * **快取**（`TabelogCache`）。排行榜不會每小時變 —— 預設存 7 天，區域碼存 30 天。
  * **節流**：兩次請求之間至少 `MIN_INTERVAL` 秒，而且序列化（一把鎖）。
  * **抓不到就算了**：任何失敗都回空，呼叫端退回只有 Google 的候選。
    食べログ 是加分項，不是相依 —— 它掛了不該讓「找餐廳」這個功能掛掉。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

try:
    from crawl4ai import AsyncWebCrawler, BrowserConfig, CacheMode, CrawlerRunConfig
    _CRAWL4AI_AVAILABLE = True
except ImportError:  # 沒裝 crawl4ai 就沒有瀏覽器後備 —— 純 HTTP 那條路照常走
    _CRAWL4AI_AVAILABLE = False

try:
    from .database import get_session
    from .itinerary_models import TabelogCache
except ImportError:  # loaded via sys.path, which is how every entry point runs
    from database import get_session
    from itinerary_models import TabelogCache

BASE = "https://tabelog.com"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
TIMEOUT = 25
MIN_INTERVAL = 1.5          # 秒。別人的伺服器，不是我們的。
AREA_TTL = timedelta(days=30)
LIST_TTL = timedelta(days=7)
DETAIL_TTL = timedelta(days=30)   # 予約可否／付款方式／定休日不會每週變
MENU_CAP = 12                     # 詳情面板列幾道菜。防的是居酒屋那種二百項的單

# 我們的城市名 → 食べログ的縣 slug。查不到就沒有食べログ（例如日本以外的行程），
# 而那不是錯誤 —— `enrich` 會靜靜地不做事，候選仍然是完整的。
PREFECTURE = {
    "京都": "kyoto", "大阪": "osaka", "奈良": "nara", "神戸": "hyogo", "神戶": "hyogo",
    "姫路": "hyogo", "姬路": "hyogo", "東京": "tokyo", "横浜": "kanagawa",
    "橫濱": "kanagawa", "名古屋": "aichi", "札幌": "hokkaido", "福岡": "fukuoka",
    "広島": "hiroshima", "廣島": "hiroshima", "金沢": "ishikawa", "金澤": "ishikawa",
    "仙台": "miyagi", "沖縄": "okinawa", "沖繩": "okinawa", "宇治": "kyoto",
    "福知山": "kyoto", "天橋立": "kyoto",
}

_lock = threading.Lock()
_last_fetch = 0.0
_ORIG_URLOPEN = urllib.request.urlopen


def _is_test_mode() -> bool:
    return (os.environ.get("FLIGHTCLAW_TEST_MODE") or "").strip() == "1"


def _is_local_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    return parsed.hostname in ("127.0.0.1", "localhost", "::1")


def _now():
    return datetime.now(timezone.utc)


def prefecture_of(name: str | None) -> str | None:
    """城市名 → 縣 slug。「京都」「京都市」「Kyoto」都要認得。

    **代碼也要認得**（`KIX`／`OSA`）。呼叫端傳的是 `trip.destination`，而那一欄
    有時候是城市名（「京都」）、有時候是機場代碼（「KIX」）—— 兩種都是既有資料，
    沒有哪一種是錯的。實測踩到：大阪那趟存的是 KIX，於是 `prefecture_of` 回 None、
    整個食べログ 區塊被靜靜跳過，而畫面上看起來只是「這一區食べログ 都沒收」——
    一個回 None 的查表看起來跟「這裡真的沒有」一模一樣，這是它拖了這麼久才被發現
    的原因。
    """
    text = (name or "").strip()
    if not text:
        return None
    slug = _match_prefecture(text)
    if slug:
        return slug
    # 還對不上就把它當代碼解：機場 → 城市 → 中文名，每一步都可能不是代碼而回原值。
    # cities／airports 不 import 這個模組（確認過），但仍然放在函式裡 import ——
    # 這一條路只有代碼才走得到，不必讓每一次 import tabelog 都拖著兩張表。
    try:
        from . import airports, cities
    except ImportError:
        try:
            import airports
            import cities
        except ImportError:
            return None
    try:
        code = text.upper()
        for candidate in (cities.name(cities.for_airport(code) or code),
                          airports.name(code)):
            slug = _match_prefecture(candidate or "")
            if slug:
                return slug
    except Exception:  # noqa: BLE001 - 查不到城市不是錯誤，只是沒有食べログ
        return None
    return None


def _match_prefecture(text: str) -> str | None:
    for key, slug in PREFECTURE.items():
        if key in text:
            return slug
    lowered = text.lower()
    for slug in set(PREFECTURE.values()):
        if slug in lowered:
            return slug
    return None


def _cached(key: str, ttl: timedelta):
    with get_session() as session:
        row = session.get(TabelogCache, key)
        if row is None or not row.payload_json:
            return None
        fetched = row.fetched_at
        if fetched is not None and fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=timezone.utc)
        if fetched is None or _now() - fetched > ttl:
            return None
        try:
            return json.loads(row.payload_json)
        except (ValueError, TypeError):
            return None


def _store(key: str, payload) -> None:
    with get_session() as session:
        row = session.get(TabelogCache, key)
        if row is None:
            row = TabelogCache(key=key)
            session.add(row)
        row.payload_json = json.dumps(payload, ensure_ascii=False)
        row.fetched_at = _now()
        session.commit()


def _fetch_browser(url: str) -> str | None:
    """crawl4ai 真瀏覽器後備：**純 HTTP 被擋了才付這個成本**。

    排行頁是伺服器直出的（見模組 docstring 的實測），平常一次普通 GET 就夠；
    這裡只處理「哪天食べログ 對純 HTTP 開始回 403／驗證頁」的情況 —— 開 stealth
    的真 Chrome 再試一次（研究文件 §2.3：stealth 過得了 Google Flights 那一級的
    偵測）。跟 `web_enrich._fetch_pages` 是同一套 crawl4ai，差別是這裡要的是
    **原始 HTML** —— `_parse_list` 的錨點是 class 名，不是 markdown。
    沒裝 crawl4ai、或它也抓不到，就回 None —— 食べログ 仍然是加分項。
    """
    if _is_test_mode() and not _is_local_url(url):
        return None
    if not _CRAWL4AI_AVAILABLE:
        return None

    async def _run():
        browser_conf = BrowserConfig(
            headless=True, browser_type="chromium", enable_stealth=True, verbose=False)
        run_conf = CrawlerRunConfig(
            cache_mode=CacheMode.BYPASS, page_timeout=30000,
            wait_until="domcontentloaded", delay_before_return_html=2.0)
        async with AsyncWebCrawler(config=browser_conf) as crawler:
            result = await crawler.arun(url=url, config=run_conf)
        if not getattr(result, "success", True):
            return None
        return getattr(result, "html", None) or None

    try:
        return asyncio.run(_run())
    except Exception:
        return None


def _get(path: str) -> str | None:
    """一次 GET，節流過。**失敗回 None，不往外丟** —— 食べログ 是加分項。

    純 HTTP 失敗（403／逾時／驗證頁）就換 `_fetch_browser` 再試一次；後備也
    失敗才回 None。後備跑在鎖裡面，所以對食べログ 仍然是序列化的一次存取。
    """
    global _last_fetch
    url = path if path.startswith("http") else f"{BASE}{path}"
    # 測試隔離：FLIGHTCLAW_TEST_MODE=1 下禁止打真實外部 tabelog.com，除非測試有明確 stub
    # `urllib.request.urlopen` 或指向 127.0.0.1/localhost 的本機測試伺服器。
    if _is_test_mode() and urllib.request.urlopen is _ORIG_URLOPEN and not _is_local_url(url):
        return None
    with _lock:
        wait = MIN_INTERVAL - (time.monotonic() - _last_fetch)
        if wait > 0:
            time.sleep(wait)
        try:
            request = urllib.request.Request(
                url, headers={"User-Agent": UA, "Accept-Language": "ja,en;q=0.8"})
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                return response.read().decode("utf-8", "replace")
        except Exception:
            return _fetch_browser(url)
        finally:
            _last_fetch = time.monotonic()


def _clean(text: str) -> str:
    text = re.sub(r"<.*?>", "", text)
    text = (text.replace("&quot;", "”").replace("&amp;", "&")
                .replace("&lt;", "<").replace("&gt;", ">").replace("&#39;", "'")
                .replace("&nbsp;", " "))
    return re.sub(r"\s+", " ", text).strip()


def areas(pref: str) -> list[dict]:
    """一個縣底下的區域（兩層都要）。

    食べログ的區域碼沒有公開的對照表，但**頁面自己會連到下一層** ——
    所以由上往下問一次，存 30 天。
    """
    key = f"areas:{pref}"
    hit = _cached(key, AREA_TTL)
    if hit is not None:
        return hit

    out: list[dict] = []
    top = _get(f"/{pref}/")
    if not top:
        return []
    seen = set()
    for code, name in re.findall(
            rf'href="[^"]*?/{pref}/(A\d+)/"[^>]*>\s*([^<]{{2,24}}?)\s*<', top):
        if code in seen:
            continue
        seen.add(code)
        out.append({"code": code, "name": _clean(name), "level": 1})

    # 第二層：每一個大區底下的小區（祇園、嵐山、伏見稻荷…）。
    # 只問前幾個大區 —— 觀光客會去的都在那裡，而每多問一個就是別人多一次請求。
    for area in out[:4]:
        page = _get(f"/{pref}/{area['code']}/")
        if not page:
            continue
        for code, name in re.findall(
                rf'href="[^"]*?/{pref}/({area["code"]}/A\d+)/rstLst/[^"]*"[^>]*>\s*'
                rf'([^<]{{2,24}}?)\s*<', page):
            if code in seen:
                continue
            seen.add(code)
            out.append({"code": code, "name": _clean(name), "level": 2,
                        "parent": area["name"]})
    _store(key, out)
    return out


def find_area(pref: str, name: str | None) -> dict | None:
    """我們的區域名（東山／嵐山／伏見）對到食べログ的哪一區。

    比對是**包含關係**，兩個方向都試：食べログ 的「伏見稲荷・伏見桃山」對得上我們的
    「伏見」，而我們的「金閣寺・西陣」對得上它的「西陣」。對不上就回 None，
    呼叫端退回大區（整個京都市）—— 不硬湊一個區，湊錯了會給出一份完全在別地方的名單。
    """
    listing = areas(pref)
    if not listing:
        return None

    def bare(text: str) -> str:
        # 食べログ 的小區名有「ランチ」這種後綴（祇園ランチ）—— 那是它的分頁，
        # 不是地名的一部分。比對之前拿掉。
        return re.sub(r"(ランチ|ディナー)$", "", text or "").strip()

    target = re.split(r"[・･/]", name or "")[0].strip()
    best = None
    for area in listing:
        if area["level"] != 2:
            continue
        area_name = bare(area["name"])
        if target and area_name and (target in area_name or area_name in (name or "")):
            score = (len(area_name), area_name)
            if best is None or score < best[0]:
                best = (score, {**area, "name": area_name})
    if best:
        return best[1]

    # 對不上小區的時候**退到大區**（例如整個京都市），而不是硬湊一個 ——
    # 湊錯了會給出一份完全在別的地方的名單，而它看起來跟對的一樣。
    # 退回去的時候 level=1 會被帶出去，畫面上要說清楚範圍是整個市不是這一區。
    for area in listing:
        if area["level"] == 1:
            return area
    return None


def _budget_min(text: str | None) -> int | None:
    if not text or "-" in text:
        return None
    digits = re.findall(r"[\d,]+", text)
    if not digits:
        return None
    try:
        return int(digits[0].replace(",", ""))
    except ValueError:
        return None


def top_rated(pref: str, area_code: str, *, limit: int = 20) -> list[dict]:
    """一個區域裡評分最高的那些店。伺服器直出的排行頁，一次 GET。"""
    key = f"list:{pref}:{area_code}"
    hit = _cached(key, LIST_TTL)
    if hit is None:
        page = _get(f"/{pref}/{area_code}/rstLst/?SrtT=rt")
        hit = _parse_list(page) if page else []
        if hit:
            _store(key, hit)
    return hit[:limit]


def _parse_list(page: str) -> list[dict]:
    """排行頁 → 一串店。

    用店名連結當錨點往前後取一段，而不是切 `<li>`：食べログ 的 li 上掛了一堆
    浮動的 class（得獎徽章、百名店、訂位載入器），切它會在不同的店身上得到
    不同的結果 —— 實測就是這樣切出 0 筆的。
    """
    out = []
    for match in re.finditer(r'class="list-rst__rst-name-target[^"]*"[^>]*'
                             r'href="([^"]+)"[^>]*>(.*?)</a>', page, re.S):
        url, name = match.group(1), _clean(match.group(2))
        block = page[max(0, match.start() - 1800): match.start() + 2400]

        def field(pattern, default=None):
            found = re.search(pattern, block, re.S)
            return _clean(found.group(1)) if found else default

        score = field(r'list-rst__rating-val[^>]*>(.*?)</span>')
        try:
            score = float(score) if score and score != "-" else None
        except ValueError:
            score = None
        reviews = field(r'cpy-review-count[^>]*>(.*?)</em>')
        area_genre = field(r'list-rst__area-genre[^>]*>(.*?)</div>') or ""
        station, _, genre = area_genre.partition("/")
        budgets = [b for b in re.findall(
            r'c-rating-v3__val[^>]*>\s*([^<]+?)\s*</span>', block)][:2]
        awards = [_clean(a) for a in re.findall(
            r'<i>([^<]*(?:百名店|受賞店)[^<]*)</i>', block)][:2]
        photo_m = re.search(
            r'(?:data-original|src)="(https://tblg\.k-img\.com/restaurant/images/Rvw/[^"]+)"',
            block,
        )
        photo = photo_m.group(1) if photo_m else None
        out.append({
            "name": name,
            "url": url,
            "photo": photo,
            "score": score,
            "review_count": int(reviews.replace(",", "")) if reviews and
                            reviews.replace(",", "").isdigit() else None,
            "station": station.strip() or None,
            "genre": genre.strip() or None,
            # 食べログ 自己寫的一句話：這家在賣什麼、什麼好吃。
            "pr": field(r'list-rst__pr-title[^>]*>(.*?)</p>'),
            "budget_dinner": budgets[0] if len(budgets) > 0 and budgets[0] != "-" else None,
            "budget_lunch": budgets[1] if len(budgets) > 1 and budgets[1] != "-" else None,
            "budget_min": _budget_min(budgets[1] if len(budgets) > 1 else None)
                          or _budget_min(budgets[0] if budgets else None),
            "awards": awards,
        })
    return out


# 店舗情報表裡值得帶走的列 → 我們的欄位名。順序就是畫面上的顯示順序。
# 沒列在這裡的（住所、交通手段、初投稿者…）候選卡上已經有，或跟吃飯無關。
_DETAIL_FIELDS = {
    "予約可否": "reserve",
    "営業時間": "hours",
    "定休日": "closed",
    "支払い方法": "payment",
    "席数": "seats",
    "個室": "private_room",
    "禁煙・喫煙": "smoking",
    "駐車場": "parking",
    "お子様連れ": "kids",
    "備考": "remark",
}

# 食べログ 頁尾自己加的免責句，跟在營業時間後面。它不是這家店的資訊。
_DISCLAIMER = re.compile(r"営業時間・定休日は変更となる場合.*$")


def detail(url: str) -> dict | None:
    """一家店的詳情頁：**什麼好吃（口コミ）與注意事項（予約／付款／定休日）**。

    詳情頁是伺服器直出的（模組 docstring 的實測），一次 GET 就有：

      * 店舗情報表 —— 予約可否、支払い方法、営業時間、席数、備考…
        「予約不可＋只收現金＋週二公休」就是使用者說的「注意事項」。
      * ピックアップ！口コミ —— 食べログ 自己挑的幾則評論，標題就點名招牌菜
        （「野菜天盛りセット」「大河盛 すだちおろししょうゆ」）。這回答「什麼好吃」，
        而且**每一句都是食べログ 上的人寫的**，不是誰生成的。

    一次規劃的榜單有幾十家，全抓一輪是幾十次請求 —— 所以這裡**只在使用者點開
    那一家的時候**才被呼叫（on-demand），抓過存 30 天。失敗回 None，照舊不往外丟。
    """
    parsed = urllib.parse.urlparse(url or "")
    if parsed.scheme != "https" or parsed.netloc not in ("tabelog.com", "www.tabelog.com"):
        return None          # 只肯抓食べログ —— 這不是一個通用的抓網頁代理

    key = f"detail:{url}"
    hit = _cached(key, DETAIL_TTL)
    if hit is not None:
        return hit

    page = _get(url)
    if not page:
        return None
    out = _parse_detail(page, url)
    if out:
        menu = _fetch_menu(url, page)
        if menu:
            out["menu"] = menu
        _store(key, out)
    return out or None


def _fetch_menu(url: str, top_page: str) -> list[dict]:
    """餐點與價錢。**首頁的選單導覽寫著每個分頁有幾筆**（コース(0) 料理(1)…），
    所以只抓有東西的分頁 —— 對別人的伺服器一次 404 也是一次請求。
    最多再抓兩頁：料理優先（單點的價錢最像「今天吃這家要花多少」的答案），
    然後コース（高級店只有套餐），最後ランチ。"""
    counts = {genre: int(n) for genre, n in re.findall(
        r'(コース|料理|ドリンク|ランチ)<span[^>]*>\(<em>(\d+)</em>', top_page)}
    plans = (("料理", "dtlmenu/", _parse_menu_page),
             ("コース", "dtlmenu/course/", _parse_course_page),
             ("ランチ", "dtlmenu/lunch/", _parse_menu_page))
    items: list[dict] = []
    fetched = 0
    base = url.rstrip("/") + "/"
    for genre, path, parser in plans:
        if fetched >= 2 or len(items) >= MENU_CAP:
            break
        if not counts.get(genre):
            continue
        page = _get(base + path)
        fetched += 1
        if not page:
            continue
        for item in parser(page):
            item["kind"] = genre
            items.append(item)
    return items[:MENU_CAP]


def _parse_menu_page(page: str) -> list[dict]:
    """料理／ランチ頁：品名與價錢成對出現。"""
    return [{"name": _clean(name), "price": _clean(price)}
            for name, price in re.findall(
                r'rstdtl-menu-lst__menu-title">([^<]+)</p>\s*'
                r'<p class="rstdtl-menu-lst__price">([^<]+)</p>', page)]


def _parse_course_page(page: str) -> list[dict]:
    """コース頁：標題（價錢常直接寫在裡面，全形數字）＋一句說明。
    跟 `_parse_list` 同一招 —— 用標題當錨點往後取一段，不切浮動的外層。"""
    out = []
    for match in re.finditer(
            r'rstdtl-course-list__course-title-text">([^<]+)</span>', page):
        block = page[match.end(): match.end() + 1500]
        desc = re.search(r'rstdtl-course-list__desc[^>]*>(.*?)</p>', block, re.S)
        price = re.search(r'rstdtl-course-list__price[^>]*>\s*([^<]*?)\s*<', block)
        price_text = _clean(price.group(1)) if price else ""
        out.append({
            "name": _clean(match.group(1)),
            # 標題裡已經有「８０００円」的就不重複；price 元素常常只是「(税込)」。
            "price": price_text if re.search(r"[\d０-９]", price_text) else None,
            "desc": _clean(re.sub(r"<br\s*/?>", " ", desc.group(1)))[:90] if desc else None,
        })
    return out


def _parse_detail(page: str, url: str) -> dict:
    def soften(text: str) -> str:
        # <br> 與段落界線換成「 / 」再清 —— 直接剝標籤會把兩行黏成一個假詞。
        return _clean(re.sub(r"<br\s*/?>|</p>", " / ", text))

    out: dict = {"url": url}

    # ── 店舗情報表。th 對不上 _DETAIL_FIELDS 的列（頁首的訂位月曆、編輯履歷）
    #    直接跳過；同一個欄位出現兩次（頁首摘要＋詳細表）取第一個非空的。
    for match in re.finditer(r"<th[^>]*>(.*?)</th>\s*<td[^>]*>(.*?)</td>", page, re.S):
        label = _clean(match.group(1))
        field = _DETAIL_FIELDS.get(label)
        if field is None or out.get(field):
            continue
        value = _DISCLAIMER.sub("", soften(match.group(2))).strip(" /")
        if value:
            out[field] = value[:300]

    # 定休日常常不是自己一列，而是縮在營業時間裡（「火 定休日」——
    # soften 之後可能變成「火 / 定休日」，所以分隔符也要吃得下）。
    if not out.get("closed") and out.get("hours"):
        found = re.search(r"([月火水木金土日祝・、]+)[\s/]*(?:曜日?)?[\s/]*定休", out["hours"])
        if found:
            out["closed"] = found.group(1) + "曜日" if len(found.group(1)) == 1 else found.group(1)

    # ── 受賞・選出歴：百名店徽章。詳細表裡同一個獎會寫兩次（短名＋全名），去重。
    awards: list[str] = []
    for award in re.findall(r"食べログ\s*([^<>]{2,40}?選出店)", page):
        cleaned = _clean(award)
        if cleaned and cleaned not in awards:
            awards.append(cleaned)
        if len(awards) >= 3:
            break
    if awards:
        out["awards"] = awards

    # ── ピックアップ！口コミ：標題 ＋ 摘錄。跟 `_parse_list` 同一招 ——
    #    用標題連結當錨點往後取一段，不去切它浮動的外層 div。
    reviews = []
    for match in re.finditer(
            r'rstdtl-rvw__title-target[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page, re.S):
        href, title = match.group(1), _clean(match.group(2))
        if not title:
            continue
        block = page[match.end(): match.end() + 3000]
        comment = re.search(r'rstdtl-rvw__comment[^>]*>(.*?)(?:<a\b|</p>)', block, re.S)
        visited = re.search(r'rstdtl-rvw__dtl-date[^>]*>(.*?)<', block, re.S)
        reviews.append({
            "title": title[:120],
            "excerpt": soften(comment.group(1))[:200] if comment else None,
            "visited": _clean(visited.group(1)).replace("訪問", "").strip() if visited else None,
            "url": href if href.startswith("http") else f"{BASE}{href}",
        })
        if len(reviews) >= 3:
            break
    if reviews:
        out["reviews"] = reviews

    # ── 注意事項：**逐條對得回上面的欄位**，不是我們的評語。
    cautions = []
    reserve = out.get("reserve") or ""
    if "予約不可" in reserve:
        cautions.append("予約不可")
    elif "完全予約制" in reserve:
        cautions.append("完全予約制")
    payment = out.get("payment") or ""
    if "カード不可" in payment:
        # 三種都不可 = 現金のみ。這是把它自己的三句話合成一句，不是我們的猜測。
        all_no = all(x in payment for x in ("カード不可", "電子マネー不可"))
        cautions.append("現金のみ" if all_no and ("QRコード決済不可" in payment
                                                  or "QR" not in payment) else "カード不可")
    if out.get("closed"):
        cautions.append(f"定休日：{out['closed']}")
    if cautions:
        out["cautions"] = cautions

    # 只有 url 一個 key 代表整頁都沒解出來 —— 當作失敗，不要存一筆空的進快取。
    return out if len(out) > 1 else {}


def _normalise(name: str) -> str:
    """比對用的名字：拿掉分店、空白、標點。跨語言的比對本來就不可靠，
    所以這裡只用來**加分**，配不上不會讓任何候選消失。"""
    text = re.sub(r"[\s　・･'’\"”「」（）()【】]", "", name or "")
    text = re.sub(r"(本店|支店|店|総本店|本館)$", "", text)
    return text.lower()


def enrich(candidates: list[dict], pref: str | None, area_name: str | None) -> dict:
    """把食べログ的分數與特色掛到 Google 找到的候選上。

    **配不上就沒有**，不猜。名字跨語言配對是不可靠的（Google 常給羅馬拼音，
    食べログ 是日文），所以這裡的角色只有加分：配上了就多一組真實的數字與一句
    介紹，配不上的候選一樣留著、一樣可以選。

    回傳這一區的排行榜本身，因為它同時是另一種答案：「這一區食べログ 高分的是
    這幾家」——就算它們不在 Google 那份名單裡。
    """
    if not pref:
        return {"matched": 0, "area": None, "top": []}
    area = find_area(pref, area_name)
    if area is None:
        return {"matched": 0, "area": None, "top": []}
    listing = top_rated(pref, area["code"])
    if not listing:
        return {"matched": 0, "area": area["name"], "top": []}

    index = {_normalise(row["name"]): row for row in listing if row.get("name")}
    matched = 0
    for candidate in candidates:
        key = _normalise(candidate.get("name") or "")
        row = index.get(key)
        if row is None:
            for other_key, other in index.items():
                if key and other_key and (key in other_key or other_key in key):
                    row = other
                    break
        if row is not None:
            candidate["tabelog"] = row
            matched += 1
    return {"matched": matched, "area": area["name"], "top": listing}
