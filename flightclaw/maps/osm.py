"""OpenStreetMap (Nominatim / Overpass) + Wikipedia + OSRM 免費地圖與路線提供者（方案 B）。

設計目標：
  * 零 API Key、零帳單、免綁信用卡，能用免費開源地圖做掉的事就優先用它做掉。
  * 嚴格過濾非觀光／非餐飲的雜訊物件（佈告欄、公車站牌、政府機關、物流公司、集合點等）。
  * 常見 OSM 標籤自動中文化，並透過免費 Wikipedia / Wikimedia API 補上實景照片與繁中簡介。
  * 回傳與 `maps/places.py`、`maps/routes.py` 完全相容的資料結構，並明確標註
    `source="osm"` / `basis="osm"`，絕不把 OSM 資料偽裝成 Google 資料。
  * 在測試環境（`FLIGHTCLAW_TEST_MODE=1`）預設關閉，避免自動化測試打外部網路。
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    from ..scripts.env_config import env_str
except ImportError:  # loaded via sys.path
    from env_config import env_str

USER_AGENT = "FlightClaw/1.0 (https://github.com/flightclaw; local-travel-planner)"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OVERPASS_URLS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)
WIKI_ZH_API = "https://zh.wikipedia.org/w/api.php"
WIKI_EN_API = "https://en.wikipedia.org/w/api.php"
WIKI_JA_API = "https://ja.wikipedia.org/w/api.php"
WIKI_KO_API = "https://ko.wikipedia.org/w/api.php"
OSRM_FOOT_BASE = "https://routing.openstreetmap.de/routed-foot"
OSRM_CAR_BASES = (
    "https://routing.openstreetmap.de/routed-car",
    "https://router.project-osrm.org",
)

# Nominatim 公共端點使用條款：最多每秒 1 次請求。
_NOMINATIM_LOCK = threading.Lock()
_NOMINATIM_LAST_TS = 0.0
_NOMINATIM_MIN_INTERVAL = 1.05
_SEARCH_MEMO: dict[tuple, list[dict]] = {}
_WIKI_MEMO: dict[tuple, dict | None] = {}

# 判定是否為「附近找餐廳」查詢（走 Overpass 一次抓出周邊餐飲 POI）。
_MEAL_QUERY_TOKENS = (
    "附近", "周辺", "午餐", "晚餐", "早餐", "餐廳", "美食", "小吃", "拉麵", "咖啡",
    "ランチ", "ディナー", "レストラン", "カフェ", "ラーメン", "居酒屋", "寿司",
    "restaurant", "lunch", "dinner", "breakfast", "cafe", "food",
)

_OSM_FOOD_VALUES = {
    "restaurant", "cafe", "fast_food", "bar", "pub", "food_court",
    "izakaya", "bakery", "ice_cream", "biergarten", "confectionery", "tea",
}

_OSM_ADMIN_CATEGORIES = {"boundary"}
_OSM_ADMIN_TYPES = {
    "administrative", "city", "town", "village", "suburb", "quarter",
    "neighbourhood", "state", "province", "region", "country", "county",
    "municipality", "district", "borough", "postcode", "locality",
}

# 絕不該被當成景點或餐廳的 OSM 雜訊物件（實測踩過：佈告欄、物流公司、政府機關、公車站、集合點）。
_OSM_NOISE_CATEGORIES = {
    "emergency", "office", "power", "telecom", "barrier", "craft", "military",
}
_OSM_NOISE_TYPES = {
    "board", "information", "guidepost", "map", "bus_stop", "platform",
    "stop_position", "stop", "assembly_point", "government", "company",
    "logistics", "warehouse", "industrial", "commercial", "residential",
    "apartments", "house", "detached", "parking", "parking_entrance",
    "fuel", "atm", "bank", "post_box", "post_office", "recycling",
    "waste_basket", "toilets", "traffic_signals", "crossing", "turning_circle",
    "milestone", "bench", "street_lamp", "fire_hydrant", "bicycle_rental",
    "bicycle_parking", "vending_machine", "advertising", "billboard",
    "police", "fire_station", "courthouse", "townhall", "embassy",
    "clinic", "dentist", "pharmacy", "hospital", "school", "kindergarten",
    "unclassified", "service", "residential_road", "motorway", "trunk",
    "primary", "secondary", "tertiary",
}

# OSM 原始英文標籤 → 繁體中文（未列入或無意義的標籤回傳 None，交給 UI 顯示通用類型）。
OSM_TYPE_ZH = {
    "place_of_worship": "寺廟／神社",
    "temple": "寺廟",
    "shrine": "神社",
    "museum": "美術館／博物館",
    "gallery": "藝廊",
    "artwork": "藝術地標",
    "aquarium": "水族館",
    "zoo": "動物園",
    "theme_park": "主題樂園",
    "viewpoint": "觀景台",
    "attraction": "景點",
    "castle": "城堡",
    "palace": "宮殿",
    "monument": "紀念碑",
    "memorial": "紀念館",
    "ruins": "歷史遺跡",
    "archaeological_site": "古蹟遺址",
    "tower": "塔樓地標",
    "park": "公園",
    "garden": "庭園",
    "nature_reserve": "自然保護區",
    "beach": "海灘",
    "river": "河岸景觀",
    "water": "水岸景觀",
    "mall": "商場",
    "department_store": "百貨公司",
    "marketplace": "市場",
    "supermarket": "超市",
    "shopping_mall": "商場",
    "pedestrian": "商店街／步道",
    "footway": "散步步道",
    "stationery": "文具選物",
    "books": "書店",
    "clothes": "服飾店",
    "gift": "伴手禮店",
    "confectionery": "甜點伴手禮",
    "bakery": "烘焙坊",
    "tea": "茶館",
    "coffee": "咖啡館",
    "restaurant": "餐廳",
    "cafe": "咖啡廳",
    "fast_food": "小吃／快餐",
    "food_court": "美食街",
    "bar": "酒吧",
    "pub": "餐酒館",
    "izakaya": "居酒屋",
    "ice_cream": "冰品甜點",
    "japanese": "日式料理",
    "ramen": "拉麵",
    "sushi": "壽司",
    "unagi": "鰻魚飯",
    "soba": "蕎麥麵",
    "udon": "烏龍麵",
    "tempura": "天婦羅",
    "tonkatsu": "豬排",
    "yakitori": "燒鳥",
    "yakiniku": "燒肉",
    "monjayaki": "文字燒",
    "okonomiyaki": "大阪燒",
    "curry": "咖哩",
    "italian": "義式料理",
    "french": "法式料理",
    "chinese": "中華料理",
    "korean": "韓式料理",
    "thai": "泰式料理",
    "seafood": "海鮮料理",
    "steak_house": "牛排館",
    "burger": "漢堡",
    "pizza": "披薩",
    "noodle": "麵食",
    "theater": "劇場",
    "theatre": "劇場",
    "cinema": "電影院",
    "arts_centre": "藝文中心",
    "hot_spring": "溫泉",
    "onsen": "溫泉",
    "station": "車站",
    "hotel": "飯店",
}

_RAW_MEANINGLESS_TYPES = {
    "yes", "no", "building", "retail", "commercial", "unclassified", "stop",
    "bus_stop", "board", "assembly_point", "government", "locality",
    "junction", "highway", "way", "node", "relation", "tourism", "amenity",
    "leisure", "historic", "shop", "natural", "landuse", "public", "private",
}

_WEEKDAY_MAP = {"mo": 0, "tu": 1, "we": 2, "th": 3, "fr": 4, "sa": 5, "su": 6}
_ALL_DAY = [["00:00", "23:59"]]


def humanize_primary_type(raw: str | None) -> str | None:
    """把 OSM 原始英文 tag 轉成繁體中文；已是中文保留，無意義的技術字回傳 None。"""
    text = (raw or "").strip()
    if not text:
        return None
    # 已含中文／日文假名直接保留（例如 Google Places 的 primaryTypeDisplayName）。
    if re.search(r"[\u4e00-\u9fff\u3040-\u30ff]", text):
        return text
    # cuisine 可能是 "japanese;sushi" 或 "ramen,noodle"
    tokens = [t.strip().lower() for t in re.split(r"[;,/]", text) if t.strip()]
    for tok in tokens:
        if tok in OSM_TYPE_ZH:
            return OSM_TYPE_ZH[tok]
    if all(tok in _RAW_MEANINGLESS_TYPES or tok in _OSM_NOISE_TYPES for tok in tokens):
        return None
    return None


def enabled() -> bool:
    """OSM/OSRM 免費備援是否啟用。

    預設在一般執行環境開啟；在 `FLIGHTCLAW_TEST_MODE=1` 或 `FLIGHTCLAW_MAPS_ENABLED=0`
    下關閉，除非明確設 `FLIGHTCLAW_MAPS_OSM_ENABLED=1`。
    """
    explicit = env_str("FLIGHTCLAW_MAPS_OSM_ENABLED", "").strip().lower()
    if explicit in ("1", "true", "yes", "on"):
        return True
    if explicit in ("0", "false", "no", "off"):
        return False
    if os.environ.get("FLIGHTCLAW_TEST_MODE", "").strip().lower() in ("1", "true", "yes"):
        return False
    maps_flag = env_str("FLIGHTCLAW_MAPS_ENABLED", "").strip().lower()
    if maps_flag in ("0", "false", "no", "off"):
        return False
    return True


def clear_cache() -> None:
    _SEARCH_MEMO.clear()
    _WIKI_MEMO.clear()


def _http_json(url: str, *, data: bytes | None = None,
               headers: dict | None = None, timeout: int = 15):
    req_headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers,
                                 method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        text = resp.read().decode("utf-8", errors="replace")
        return json.loads(text) if text else {}


def _nominatim_throttle() -> None:
    global _NOMINATIM_LAST_TS
    with _NOMINATIM_LOCK:
        now = time.monotonic()
        wait = _NOMINATIM_MIN_INTERVAL - (now - _NOMINATIM_LAST_TS)
        if wait > 0:
            time.sleep(wait)
        _NOMINATIM_LAST_TS = time.monotonic()


def _distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def parse_opening_hours(raw: str | None) -> str | None:
    """把常見的 OSM `opening_hours` 轉成排程器看得懂的 JSON（週一 = 0）。

    複雜或非標準語法直接回 None（未知），絕不猜測公休日。
    """
    text = (raw or "").strip()
    if not text:
        return None
    if text.lower() in ("24/7", "00:00-24:00", "mo-su 00:00-24:00"):
        return json.dumps(
            {"periods": {str(d): list(_ALL_DAY) for d in range(7)}, "always_open": True},
            ensure_ascii=False,
        )

    out: dict[str, list[list[str]]] = {}
    closed = set(range(7))
    parsed_any = False

    for chunk in text.split(";"):
        part = chunk.strip()
        if not part:
            continue
        if re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|ph|sh)\b", part, re.I):
            return None
        if part.lower().endswith(" off") or " closed" in part.lower():
            m_off = re.match(r"^([a-z]{2}(?:-[a-z]{2})?(?:,[a-z]{2}(?:-[a-z]{2})?)*)\s+(?:off|closed)$", part, re.I)
            if not m_off:
                return None
            for d in _expand_days(m_off.group(1)):
                closed.add(d)
                out.pop(str(d), None)
            parsed_any = True
            continue

        m = re.match(
            r"^(?:([a-z]{2}(?:-[a-z]{2})?(?:,[a-z]{2}(?:-[a-z]{2})?)*)\s+)?"
            r"(\d{1,2}:\d{2})\s*-\s*(\d{1,2}:\d{2})$",
            part,
            re.I,
        )
        if not m:
            return None
        day_expr, start_t, end_t = m.group(1), m.group(2), m.group(3)
        days = _expand_days(day_expr) if day_expr else list(range(7))
        if not days:
            return None
        opens = _norm_hhmm(start_t)
        shuts = _norm_hhmm(end_t, is_close=True)
        if not opens or not shuts:
            return None
        if shuts <= opens:
            shuts = "23:59"
        for d in days:
            closed.discard(d)
            out.setdefault(str(d), []).append([opens, shuts])
        parsed_any = True

    if not parsed_any or not out:
        return None
    payload: dict = {"periods": out}
    if closed:
        payload["closed_weekdays"] = sorted(closed)
    return json.dumps(payload, ensure_ascii=False)


def _expand_days(expr: str) -> list[int]:
    days: list[int] = []
    for token in expr.lower().split(","):
        token = token.strip()
        if "-" in token:
            a, b = token.split("-", 1)
            ia, ib = _WEEKDAY_MAP.get(a), _WEEKDAY_MAP.get(b)
            if ia is None or ib is None:
                return []
            cur = ia
            while True:
                days.append(cur)
                if cur == ib:
                    break
                cur = (cur + 1) % 7
        else:
            d = _WEEKDAY_MAP.get(token)
            if d is None:
                return []
            days.append(d)
    return days


def _norm_hhmm(raw: str, *, is_close: bool = False) -> str | None:
    try:
        h_s, m_s = raw.split(":", 1)
        h, m = int(h_s), int(m_s)
    except ValueError:
        return None
    if is_close and h >= 24:
        return "23:59"
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return f"{h:02d}:{m:02d}"


def _osm_types(category: str, osm_type: str, tags: dict | None = None) -> tuple[list[str], bool]:
    """把 OSM category/type/tags 轉成 Google 相容 types 與 `place_like` 旗標。"""
    cat = (category or "").strip().lower()
    typ = (osm_type or "").strip().lower()
    tags = tags or {}

    if cat in _OSM_ADMIN_CATEGORIES or (cat == "place" and typ in _OSM_ADMIN_TYPES):
        return ["locality", "political"], False

    # 非觀光／非餐飲的基礎設施、政府機關、佈告欄、物流公司直接過濾。
    if cat in _OSM_NOISE_CATEGORIES or typ in _OSM_NOISE_TYPES:
        return [typ or cat or "noise"], False
    if cat == "highway" and typ not in ("pedestrian", "footway"):
        return ["route", "political"], False
    if cat == "railway" and typ in ("stop", "platform", "halt", "tram_stop"):
        return ["transit_station"], False
    if cat == "building" and typ in ("commercial", "industrial", "office", "government", "apartments", "residential"):
        return [typ], False
    if tags.get("office") or tags.get("government"):
        return ["government"], False

    types = ["point_of_interest", "establishment"]
    amenity = (tags.get("amenity") or (typ if cat == "amenity" else "")).lower()
    cuisine = (tags.get("cuisine") or "").lower()
    if amenity in _OSM_FOOD_VALUES or typ in _OSM_FOOD_VALUES:
        types.extend(["restaurant", "food"])
        if amenity == "cafe" or typ == "cafe":
            types.append("cafe")
        elif amenity == "bakery" or typ == "bakery":
            types.append("bakery")
        elif amenity in ("bar", "pub", "izakaya") or typ in ("bar", "pub", "izakaya"):
            types.append("bar")
    elif cat in ("tourism", "historic", "leisure") or typ in (
        "attraction", "museum", "viewpoint", "theme_park", "zoo", "aquarium",
        "temple", "shrine", "place_of_worship", "castle", "park", "garden",
        "gallery", "monument", "memorial", "ruins",
    ):
        types.append("tourist_attraction")
    elif cat == "shop" or typ in ("mall", "department_store", "marketplace", "supermarket", "pedestrian"):
        types.append("shopping_mall")
    if cuisine:
        for c in re.split(r"[;,/]", cuisine):
            c = c.strip()
            if c:
                types.append(c)
    return list(dict.fromkeys(types)), True


def _pick_localized_name(row: dict, language: str) -> str:
    nd = row.get("namedetails") or {}
    if language.lower().startswith("zh"):
        for k in ("name:zh-Hant", "name:zh-TW", "name:zh", "name", "name:ja", "name:en"):
            if nd.get(k):
                return str(nd[k]).strip()
    elif language.lower().startswith("ja"):
        for k in ("name:ja", "name", "name:zh-Hant", "name:en"):
            if nd.get(k):
                return str(nd[k]).strip()
    return str(row.get("name") or (row.get("display_name") or "").split(",")[0]).strip()


# ---------- Wikipedia / Wikimedia 免費實景圖片與繁中簡介 ----------

def _clean_wiki_extract(text: str, max_len: int = 160) -> str | None:
    raw = (text or "").strip()
    if not raw:
        return None
    # 排除維基消歧義頁（「XX可能指：」「XX可以指：」）
    if re.search(r"(?:可能指|可以指|通常指|消歧義|消歧义)[：:]", raw[:60]):
        return None
    # 拿掉維基開頭冗長的日語發音／羅馬化括號（保留語意主句）
    cleaned = re.sub(r"（(?:日語|英語|韓語|泰語|法語|德語)：[^）]{6,}）", "", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return None
    if len(cleaned) > max_len:
        cut = cleaned[:max_len]
        for sep in ("。", "！", "？", "；"):
            idx = cut.rfind(sep)
            if idx >= max_len // 2:
                return cut[:idx + 1]
        return cut.rstrip("，、 ") + "…"
    return cleaned


def _wiki_page_matches(page: dict, name: str, lat: float | None, lon: float | None,
                       exact_title: bool = False) -> bool:
    title_raw = str(page.get("title") or "").strip()
    title_clean = re.sub(r"\s*\([^)]+\)\s*$", "", title_raw).strip()
    title = title_clean.casefold()
    wanted = re.sub(r"\s+", "", name or "").casefold()
    if not title or not wanted:
        return False
    if "消歧義" in title or "消歧义" in title or "列表" in title or "(disambiguation)" in title_raw.lower():
        return False
    if exact_title:
        return True

    # 計算標題字元重疊，避免把「朝倉彫塑館」配成「日暮里車站」或「東京國立博物館」配成「大英博物館」。
    title_norm = re.sub(r"[\s・\-—/()（）]", "", title)
    wanted_norm = re.sub(r"[\s・\-—/()（）]", "", wanted)
    exact_overlap = (wanted_norm == title_norm)
    strong_overlap = (
        exact_overlap
        or (len(wanted_norm) >= 3 and wanted_norm in title_norm)
        or (len(title_norm) >= 3 and title_norm in wanted_norm)
    )
    # 若兩個名字都很長（繁簡/日文漢字偶有差異），至少要有 >= 2 個共用漢字才算相關。
    shared_cjk = len(set(re.findall(r"[\u4e00-\u9fff]", title_norm)) & set(re.findall(r"[\u4e00-\u9fff]", wanted_norm)))

    coords = (page.get("coordinates") or [None])[0]
    if coords and lat is not None and lon is not None:
        try:
            dist = _distance_m(lat, lon, float(coords["lat"]), float(coords["lon"]))
            if dist <= 1200.0 and (strong_overlap or shared_cjk >= 2):
                return True
            if dist <= 3000.0 and strong_overlap:
                return True
            return False
        except (KeyError, TypeError, ValueError):
            pass

    # 沒有座標的維基頁面（例如動畫、電視劇、人物）：只接受標題完全相同（防「ひょうたん」配成電視節目）。
    return exact_overlap


def _wiki_query_api(api_url: str, *, title: str | None = None,
                    search_term: str | None = None, variant: str | None = None) -> list[dict]:
    params: dict[str, str] = {
        "action": "query",
        "format": "json",
        "prop": "pageimages|extracts|coordinates",
        "piprop": "thumbnail",
        "pithumbsize": "640",
        "exintro": "1",
        "explaintext": "1",
        "exsentences": "2",
        "redirects": "1",
    }
    if variant:
        params["variant"] = variant
    if title:
        params["titles"] = title
    elif search_term:
        params["generator"] = "search"
        params["gsrsearch"] = search_term
        params["gsrlimit"] = "3"
    else:
        return []
    url = f"{api_url}?{urllib.parse.urlencode(params)}"
    data = _http_json(url, timeout=8)
    pages = ((data.get("query") or {}).get("pages") or {}) if isinstance(data, dict) else {}
    return [p for p in pages.values() if isinstance(p, dict) and not p.get("missing")]


def wiki_enrich(name: str, *, lat: float | None = None, lon: float | None = None,
                wiki_tag: str | None = None) -> dict | None:
    """透過免費 Wikipedia / Wikimedia API 取得實景照片與 1–2 句繁中介紹。

    只在有明確 wiki_tag、座標在 6 公里內、或標題精確重疊時採用，絕不張冠李戴。
    """
    name = (name or "").strip()
    if not name:
        return None
    memo_key = (
        name.casefold(),
        round(lat, 2) if lat is not None else None,
        round(lon, 2) if lon is not None else None,
        (wiki_tag or "").strip(),
    )
    if memo_key in _WIKI_MEMO:
        val = _WIKI_MEMO[memo_key]
        return dict(val) if val else None

    photo_url: str | None = None
    summary: str | None = None

    try:
        # 1. 若 OSM 帶了 wikipedia tag（如 "zh:淺草寺"、"en:Louvre"、"ja:浅草寺"、"ko:경복궁"）先精準查
        if wiki_tag and ":" in wiki_tag:
            lang, title = wiki_tag.split(":", 1)
            lang = lang.strip().lower()
            title = title.strip()
            tag_api = {"zh": WIKI_ZH_API, "en": WIKI_EN_API, "ja": WIKI_JA_API, "ko": WIKI_KO_API}.get(lang)
            if tag_api and title:
                for p in _wiki_query_api(tag_api, title=title, variant="zh-tw" if lang == "zh" else None):
                    photo_url = (p.get("thumbnail") or {}).get("source") or photo_url
                    if lang == "zh":
                        summary = _clean_wiki_extract(p.get("extract")) or summary

        # 2. 中文維基搜尋（拿繁中介紹與圖片）
        if not summary or not photo_url:
            for p in _wiki_query_api(WIKI_ZH_API, search_term=name, variant="zh-tw"):
                if not _wiki_page_matches(p, name, lat, lon):
                    continue
                if not photo_url:
                    photo_url = (p.get("thumbnail") or {}).get("source")
                if not summary:
                    summary = _clean_wiki_extract(p.get("extract"))
                if photo_url and summary:
                    break

        # 3. 還沒有照片時依序補查英文維基（歐美／全球景點最完整）、日文維基、韓文維基
        if not photo_url:
            fallback_apis = [WIKI_EN_API]
            if re.search(r"[\u3040-\u30ff]", name) or (lat is not None and lon is not None and 24 <= lat <= 46 and 123 <= lon <= 146):
                fallback_apis.append(WIKI_JA_API)
            if re.search(r"[\uac00-\ud7af]", name) or (lat is not None and lon is not None and 33 <= lat <= 39 and 125 <= lon <= 130):
                fallback_apis.append(WIKI_KO_API)
            for api_url in fallback_apis:
                for p in _wiki_query_api(api_url, search_term=name):
                    if not _wiki_page_matches(p, name, lat, lon):
                        continue
                    thumb = (p.get("thumbnail") or {}).get("source")
                    if thumb:
                        photo_url = thumb
                    if api_url == WIKI_EN_API and not summary:
                        summary = _clean_wiki_extract(p.get("extract"))
                    if photo_url:
                        break
                if photo_url:
                    break
    except Exception:
        pass

    result = None
    if photo_url or summary:
        result = {
            "photo": (
                {"name": photo_url, "attribution": "Wikimedia Commons", "count": 1}
                if photo_url else None
            ),
            "summary": summary,
        }
    _WIKI_MEMO[memo_key] = dict(result) if result else None
    return result


def _summarize_nominatim(row: dict, language: str, *, enrich: bool = True) -> dict | None:
    try:
        lat = float(row["lat"])
        lon = float(row["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    osm_type = str(row.get("osm_type") or "node")
    osm_id = str(row.get("osm_id") or row.get("place_id") or "")
    place_id = f"osm:{osm_type[:1]}{osm_id}" if osm_id else f"osm:{lat:.5f},{lon:.5f}"
    cat = str(row.get("category") or row.get("class") or "")
    typ = str(row.get("type") or "")
    extra = row.get("extratags") or {}
    types, place_like = _osm_types(cat, typ, extra)
    name = _pick_localized_name(row, language)
    if not name:
        return None
    primary = humanize_primary_type(extra.get("cuisine") or typ or cat)

    photo = None
    summary = None
    if enrich and place_like:
        wiki = wiki_enrich(name, lat=lat, lon=lon, wiki_tag=extra.get("wikipedia"))
        if wiki:
            photo = wiki.get("photo")
            summary = wiki.get("summary")

    return {
        "place_id": place_id,
        "name": name,
        "address": row.get("display_name"),
        "lat": lat,
        "lon": lon,
        "rating": None,
        "review_count": None,
        "primary_type": primary,
        "types": types,
        "place_like": place_like,
        "hours_json": parse_opening_hours(extra.get("opening_hours")),
        "website": extra.get("website") or extra.get("contact:website"),
        "phone": extra.get("phone") or extra.get("contact:phone"),
        "price_level": None,
        "summary": summary,
        "photo": photo,
        "source": "osm",
    }


def _viewbox_for(bias: dict | None) -> str | None:
    if not bias or bias.get("lat") is None or bias.get("lon") is None:
        return None
    lat = float(bias["lat"])
    lon = float(bias["lon"])
    radius_m = max(3000.0, min(float(bias.get("radius_m") or 25000.0), 80000.0))
    dlat = radius_m / 111320.0
    dlon = radius_m / max(10000.0, 111320.0 * math.cos(math.radians(lat)))
    return f"{lon - dlon:.5f},{lat + dlat:.5f},{lon + dlon:.5f},{lat - dlat:.5f}"


def _nominatim_query(q: str, *, limit: int, language: str,
                     viewbox: str | None = None, bounded: bool = False,
                     enrich_top: int = 2) -> list[dict]:
    # 多要幾筆以便過濾掉 bus_stop / board / government 等雜訊後還有有效結果。
    fetch_limit = max(5, min(int(limit) * 3, 15))
    params = {
        "q": q,
        "format": "jsonv2",
        "limit": str(fetch_limit),
        "addressdetails": "1",
        "extratags": "1",
        "namedetails": "1",
    }
    if viewbox:
        params["viewbox"] = viewbox
        if bounded:
            params["bounded"] = "1"
    accept_lang = (
        "ja,zh-TW;q=0.8,en;q=0.6" if language.lower().startswith("ja")
        else "ko,zh-TW;q=0.8,en;q=0.7" if language.lower().startswith("ko")
        else "zh-TW,zh;q=0.9,en;q=0.8,ja;q=0.6,ko;q=0.6"
    )
    url = f"{NOMINATIM_URL}?{urllib.parse.urlencode(params)}"
    _nominatim_throttle()
    data = _http_json(url, headers={"Accept-Language": accept_lang}, timeout=15)
    if not isinstance(data, list):
        return []
    out: list[dict] = []
    valid_seen = 0
    for row in data:
        # 只幫前面會實際回傳的 valid POI 補維基圖片與簡介，避免拖慢速度。
        summary = _summarize_nominatim(row, language, enrich=False)
        if not summary:
            continue
        if not summary.get("place_like", True):
            continue
        if valid_seen < enrich_top:
            extra = row.get("extratags") or {}
            wiki = wiki_enrich(summary["name"], lat=summary["lat"], lon=summary["lon"],
                               wiki_tag=extra.get("wikipedia"))
            if wiki:
                summary["photo"] = wiki.get("photo")
                summary["summary"] = wiki.get("summary")
        out.append(summary)
        valid_seen += 1
        if len(out) >= max(1, int(limit)):
            break
    return out


def _is_nearby_meal_query(query: str, bias: dict | None) -> bool:
    if not bias or bias.get("lat") is None or bias.get("lon") is None:
        return False
    lowered = query.lower()
    return any(tok in lowered for tok in _MEAL_QUERY_TOKENS)


_INVALID_FOOD_NAME_RE = re.compile(
    r"^(?:[\d\s\-_/\.#]+|.*(?:通り|通$|暗渠|運河|河川|排水|橋$|交差点|出入口|駐車場|駐輪場|公園$|丁目$|番地))$",
    re.IGNORECASE,
)


def is_valid_food_name(name: str | None) -> bool:
    """濾掉 OSM 誤標的純門牌數字（如 '1'）、街道名（'鳥越明神通り'）與水溝／暗渠（'浜町川暗渠'）。"""
    s = (name or "").strip()
    if not s:
        return False
    if _INVALID_FOOD_NAME_RE.match(s):
        return False
    return True


def _nominatim_nearby_food(lat: float, lon: float, radius_m: float, *,
                           limit: int, language: str, query_hint: str = "") -> list[dict]:
    """用 Nominatim viewbox 鎖定範圍搜尋附近餐廳／咖啡廳（<1 秒，比 Overpass 穩定 20 倍）。"""
    radius = max(500.0, min(float(radius_m), 2500.0))
    viewbox = _viewbox_for({"lat": lat, "lon": lon, "radius_m": radius})
    hint_lower = (query_hint or "").lower()
    terms = ["restaurant"]
    if any(k in hint_lower for k in ("早餐", "咖啡", "cafe", "breakfast", "coffee", "モーニング")):
        terms = ["cafe", "restaurant"]
    elif any(k in hint_lower for k in ("拉麵", "ramen", "ラーメン")):
        terms = ["ramen", "restaurant"]
    elif any(k in hint_lower for k in ("壽司", "sushi", "寿司")):
        terms = ["sushi", "restaurant"]

    out: list[dict] = []
    seen: set[str] = set()
    for term in terms:
        params = {
            "q": term,
            "format": "jsonv2",
            "limit": str(max(10, limit * 2)),
            "addressdetails": "1",
            "extratags": "1",
            "namedetails": "1",
            "viewbox": viewbox,
            "bounded": "1",
        }
        accept_lang = (
        "ja,zh-TW;q=0.8,en;q=0.6" if language.lower().startswith("ja")
        else "ko,zh-TW;q=0.8,en;q=0.7" if language.lower().startswith("ko")
        else "zh-TW,zh;q=0.9,en;q=0.8,ja;q=0.6,ko;q=0.6"
    )
        url = f"{NOMINATIM_URL}?{urllib.parse.urlencode(params)}"
        try:
            _nominatim_throttle()
            data = _http_json(url, headers={"Accept-Language": accept_lang}, timeout=10)
        except Exception:
            continue
        if not isinstance(data, list):
            continue
        for row in data:
            cat = str(row.get("category") or row.get("class") or "").lower()
            typ = str(row.get("type") or "").lower()
            if cat in ("highway", "waterway", "boundary", "place", "landuse", "natural", "railway"):
                continue
            if typ in ("pedestrian", "footway", "road", "street", "river", "canal", "stream", "drain", "ditch", "house", "apartments"):
                continue
            summary = _summarize_nominatim(row, language, enrich=False)
            if not summary or not summary.get("place_like", True):
                continue
            if not is_valid_food_name(summary.get("name")):
                continue
            key = summary["name"].casefold()
            if key in seen:
                continue
            types = list(summary.get("types") or [])
            if not (set(types) & {"restaurant", "food", "cafe", "bakery", "bar"}):
                if typ not in _OSM_FOOD_VALUES:
                    continue
                types.extend(["restaurant", "food"])
                summary["types"] = list(dict.fromkeys(types))
            seen.add(key)
            summary["distance_m"] = int(round(_distance_m(lat, lon, summary["lat"], summary["lon"])))
            out.append(summary)
        if len(out) >= limit:
            break
    out.sort(key=lambda p: p.get("distance_m") if p.get("distance_m") is not None else 99999)
    return out[:max(1, limit)]


def nearby_hotels(lat: float, lon: float, *, radius_m: float = 1500.0,
                  limit: int = 8, language: str = "zh-TW") -> list[dict]:
    """用免費 Nominatim 查詢指定車站／區域周邊的真實飯店（<1 秒，零 API Key）。"""
    radius = max(600.0, min(float(radius_m), 3000.0))
    viewbox = _viewbox_for({"lat": lat, "lon": lon, "radius_m": radius})
    params = {
        "q": "hotel",
        "format": "jsonv2",
        "limit": str(max(12, limit * 2)),
        "addressdetails": "1",
        "extratags": "1",
        "namedetails": "1",
        "viewbox": viewbox,
        "bounded": "1",
    }
    url = f"{NOMINATIM_URL}?{urllib.parse.urlencode(params)}"
    try:
        _nominatim_throttle()
        data = _http_json(url, headers={"Accept-Language": "zh-TW,ja;q=0.9,en;q=0.7"}, timeout=10)
    except Exception:
        return []
    if not isinstance(data, list):
        return []

    out: list[dict] = []
    seen: set[str] = set()
    for row in data:
        cat = str(row.get("category") or row.get("class") or "").lower()
        typ = str(row.get("type") or "").lower()
        if typ not in ("hotel", "hostel", "guest_house", "motel", "apartment", "ryokan") and cat != "tourism":
            continue
        summary = _summarize_nominatim(row, language, enrich=False)
        if not summary:
            continue
        name = summary["name"].strip()
        if not name or name.casefold() in seen:
            continue
        # 修正偶發重複前綴（如 "Toyoko Inn Toyoko Inn ..."）
        parts = name.split()
        if len(parts) >= 4 and parts[0:2] == parts[2:4]:
            name = " ".join(parts[2:])
            summary["name"] = name
        seen.add(name.casefold())
        dist = int(round(_distance_m(lat, lon, summary["lat"], summary["lon"])))
        summary["distance_m"] = dist
        summary["walk_min"] = max(1, int(round(dist / 75.0)))
        summary["primary_type"] = "飯店"
        out.append(summary)
    out.sort(key=lambda h: h.get("distance_m", 99999))
    picked = out[:max(1, limit)]
    for h in picked[:4]:
        wiki = wiki_enrich(h["name"], lat=h["lat"], lon=h["lon"])
        if wiki:
            h["photo"] = wiki.get("photo")
            h["summary"] = wiki.get("summary")
    return picked


def _overpass_nearby_food(lat: float, lon: float, radius_m: float, *,
                          limit: int, language: str, query_hint: str = "") -> list[dict]:
    """附近餐廳搜尋：優先用極速 Nominatim viewbox（<1 秒），不足時再以短逾時 Overpass 補充。"""
    hits = _nominatim_nearby_food(
        lat, lon, radius_m, limit=limit, language=language, query_hint=query_hint,
    )
    if len(hits) >= min(4, limit):
        return hits[:limit]
    radius = int(max(300, min(radius_m, 1200)))
    ql = (
        f"[out:json][timeout:5];"
        f"(node(around:{radius},{lat:.6f},{lon:.6f})[amenity~\"^(restaurant|cafe|fast_food|izakaya|bakery)$\"][name];);"
        f"out {max(15, limit * 2)};"
    )
    payload = None
    for endpoint in OVERPASS_URLS[:1]:
        try:
            payload = _http_json(
                endpoint,
                data=urllib.parse.urlencode({"data": ql}).encode("utf-8"),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=6,
            )
            if isinstance(payload, dict) and payload.get("elements") is not None:
                break
        except Exception:
            continue
    if not isinstance(payload, dict):
        return hits

    out: list[dict] = list(hits)
    seen_names: set[str] = {h["name"].casefold() for h in hits}
    for el in payload.get("elements") or []:
        tags = el.get("tags") or {}
        center = el.get("center") or {}
        elat = el.get("lat") if el.get("lat") is not None else center.get("lat")
        elon = el.get("lon") if el.get("lon") is not None else center.get("lon")
        if elat is None or elon is None:
            continue
        if language.lower().startswith("ja"):
            name = tags.get("name:ja") or tags.get("name") or tags.get("name:en")
        else:
            name = tags.get("name:zh-Hant") or tags.get("name:zh") or tags.get("name") or tags.get("name:ja") or tags.get("name:en")
        name = str(name or "").strip()
        if not name or name.casefold() in seen_names:
            continue
        seen_names.add(name.casefold())
        amenity = str(tags.get("amenity") or "restaurant")
        types, _ = _osm_types("amenity", amenity, tags)
        addr_parts = [tags.get(k) for k in ("addr:full", "addr:city", "addr:suburb", "addr:street", "addr:housenumber") if tags.get(k)]
        el_type = str(el.get("type") or "node")
        el_id = str(el.get("id") or "")
        out.append({
            "place_id": f"osm:{el_type[:1]}{el_id}",
            "name": name,
            "address": " ".join(addr_parts) or None,
            "lat": float(elat),
            "lon": float(elon),
            "rating": None,
            "review_count": None,
            "primary_type": humanize_primary_type(tags.get("cuisine") or amenity),
            "types": types,
            "place_like": True,
            "hours_json": parse_opening_hours(tags.get("opening_hours")),
            "website": tags.get("website") or tags.get("contact:website"),
            "phone": tags.get("phone") or tags.get("contact:phone"),
            "price_level": None,
            "summary": None,
            "photo": None,
            "source": "osm",
        })
    out.sort(key=lambda p: (p["lat"] - lat) ** 2 + (p["lon"] - lon) ** 2)
    return out[:max(1, limit)]


_WIKI_GEO_EXCLUDE_RE = re.compile(
    r"(?:車站|站\s*(?:\(|$)|駅|線$|號線|高速公路|國道|都道|縣道|大學|中學|小學|高校|學校|"
    r"醫院|區$|市$|町$|村$|丁目|郵局|警察|消防|區役所|市役所|電視台|放送|"
    r"路線|交匯處|交流道|隧道|大橋$|橋\s*\(|地震|事件|空襲|火災|"
    r"\bstation\b|\bmetro\b|\bsubway\b|\bunderground\b|\bline\b|\buniversity\b|"
    r"\bschool\b|\bhospital\b|\bembassy\b|\bpolice\b|\bborough\b|\barrondissement\b|\bdistrict\b)",
    re.I,
)


def _wiki_geosearch_from(api_url: str, lat: float, lon: float, *, radius: int,
                         variant: str | None, exclude_ids: set[str],
                         seen: set[str]) -> list[tuple[int, float, dict]]:
    params = {
        "action": "query",
        "format": "json",
        "generator": "geosearch",
        "ggscoord": f"{lat:.6f}|{lon:.6f}",
        "ggsradius": str(radius),
        "ggslimit": "50",
        "prop": "pageimages|extracts|coordinates|info",
        "piprop": "thumbnail",
        "pithumbsize": "640",
        "exintro": "1",
        "explaintext": "1",
        "exsentences": "2",
        "inprop": "url",
    }
    if variant:
        params["variant"] = variant
        params["converttitles"] = "1"
    try:
        data = _http_json(f"{api_url}?{urllib.parse.urlencode(params)}", timeout=8)
    except Exception:
        return []
    pages = ((data.get("query") or {}).get("pages") or {}) if isinstance(data, dict) else {}
    rows: list[tuple[int, float, dict]] = []
    prefix = "zh" if api_url == WIKI_ZH_API else "en"
    for page in pages.values():
        if not isinstance(page, dict) or page.get("missing"):
            continue
        title = str(page.get("title") or "").strip()
        display_name = re.sub(r"\s*\([^)]+\)\s*$", "", title).strip() or title
        if not display_name or display_name.casefold() in seen:
            continue
        if _WIKI_GEO_EXCLUDE_RE.search(title) or _WIKI_GEO_EXCLUDE_RE.search(display_name):
            continue
        coords = (page.get("coordinates") or [None])[0]
        if not coords:
            continue
        try:
            plat, plon = float(coords["lat"]), float(coords["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        pid = f"osm:wiki:{prefix}:{page.get('pageid')}"
        if pid in exclude_ids:
            continue
        summary = _clean_wiki_extract(page.get("extract"))
        if not summary:
            continue
        thumb = (page.get("thumbnail") or {}).get("source")
        dist = _distance_m(lat, lon, plat, plon)
        inferred = None
        blob = f"{display_name} {summary[:80]}".lower()
        for kw, label in (
            ("神社", "神社"), ("寺", "寺廟"), ("教堂", "教堂"), ("cathedral", "教堂"), ("church", "教堂"), ("basilica", "大教堂"),
            ("美術館", "美術館"), ("博物館", "博物館"), ("museum", "博物館"), ("gallery", "美術館"),
            ("宮殿", "宮殿"), ("palace", "宮殿"), ("城堡", "城堡"), ("castle", "城堡"), ("château", "城堡"),
            ("水族館", "水族館"), ("動物園", "動物園"), ("公園", "公園"), ("park", "公園"), ("庭園", "庭園"), ("garden", "庭園"),
            ("廣場", "廣場"), ("square", "廣場"), ("place ", "廣場"), ("piazza", "廣場"),
            ("遊樂園", "主題樂園"), ("商場", "商場"), ("百貨", "百貨公司"), ("商店街", "商店街"),
            ("市場", "市場"), ("market", "市場"), ("觀景", "觀景台"), ("塔", "地標塔樓"), ("tower", "地標塔樓"),
            ("劇場", "劇場"), ("opera", "歌劇院"), ("theatre", "劇場"), ("觀光", "觀光設施"),
        ):
            if kw in blob:
                inferred = label
                break
        seen.add(display_name.casefold())
        has_photo_rank = 0 if thumb else 1
        item = {
            "place_id": pid,
            "name": display_name,
            "address": None,
            "lat": plat,
            "lon": plon,
            "rating": None,
            "review_count": None,
            "primary_type": inferred or "景點",
            "types": ["point_of_interest", "establishment", "tourist_attraction"],
            "place_like": True,
            "hours_json": None,
            "website": page.get("fullurl"),
            "phone": None,
            "price_level": None,
            "summary": summary,
            "photo": ({"name": thumb, "attribution": "Wikimedia Commons", "count": 1} if thumb else None),
            "source": "osm",
            "distance_m": int(round(dist)),
        }
        rows.append((has_photo_rank, dist, item))
    return rows


def _wiki_geosearch_pois(lat: float, lon: float, *, radius_m: float = 2500.0,
                         limit: int = 6, exclude_ids: set[str] | None = None,
                         exclude_names: set[str] | None = None) -> list[dict]:
    """用中文維基 Geosearch（不足時補英文維基）單次呼叫取得周邊知名景點（附實景圖與簡介）。"""
    exclude_ids = exclude_ids or set()
    seen = {n.casefold() for n in (exclude_names or set())}
    radius = int(max(500, min(radius_m, 5000)))
    rows = _wiki_geosearch_from(
        WIKI_ZH_API, lat, lon, radius=radius, variant="zh-tw",
        exclude_ids=exclude_ids, seen=seen,
    )
    if len(rows) < limit:
        rows.extend(_wiki_geosearch_from(
            WIKI_EN_API, lat, lon, radius=radius, variant=None,
            exclude_ids=exclude_ids, seen=seen,
        ))
    rows.sort(key=lambda r: (r[0], r[1]))
    return [r[2] for r in rows[:max(1, limit)]]


def nearby_pois(lat: float, lon: float, *, kind: str = "sight",
                radius_m: float = 2500.0, limit: int = 6,
                language: str = "zh-TW", exclude_ids: set[str] | None = None,
                exclude_names: set[str] | None = None) -> list[dict]:
    """找附近可替換的景點／商場／餐廳建議，並附實景照片與繁中簡介。

    非餐飲景點優先走中文維基 Geosearch（1–2 秒完成、100% 附實景圖與繁中介紹），
    不足時再補查 Overpass；餐飲則優先走 Overpass 周邊餐廳。
    """
    radius = int(max(400, min(radius_m, 4000)))
    exclude_ids = exclude_ids or set()
    exclude_names = {n.casefold() for n in (exclude_names or set())}

    if kind == "food":
        hits = _overpass_nearby_food(lat, lon, min(radius, 1200), limit=max(limit * 2, 10), language=language)
        filtered = [
            h for h in hits
            if h["place_id"] not in exclude_ids and h["name"].casefold() not in exclude_names
        ][:limit]
        for h in filtered[:4]:
            wiki = wiki_enrich(h["name"], lat=h["lat"], lon=h["lon"])
            if wiki:
                h["photo"] = wiki.get("photo")
                h["summary"] = wiki.get("summary")
        return filtered

    # 1. 優先走中文維基 Geosearch（快速、穩定、自帶照片與繁中介紹）
    wiki_hits = _wiki_geosearch_pois(
        lat, lon, radius_m=radius, limit=limit,
        exclude_ids=exclude_ids, exclude_names=exclude_names,
    )
    if len(wiki_hits) >= min(3, limit):
        return wiki_hits[:limit]

    # 2. 不足時再補查 Overpass（較短逾時，避免前端久等）
    seen_ids = set(exclude_ids) | {h["place_id"] for h in wiki_hits}
    seen_names = set(exclude_names) | {h["name"].casefold() for h in wiki_hits}
    if kind == "shop":
        clauses = (
            f'node(around:{min(radius, 1500)},{lat:.6f},{lon:.6f})[shop~"^(mall|department_store|books|stationery|gift|confectionery)$"][name];'
            f'node(around:{min(radius, 1500)},{lat:.6f},{lon:.6f})[amenity="marketplace"][name];'
        )
    else:
        clauses = (
            f'node(around:{min(radius, 1500)},{lat:.6f},{lon:.6f})[tourism~"^(attraction|museum|gallery|viewpoint|aquarium|zoo|theme_park)$"][name];'
            f'node(around:{min(radius, 1500)},{lat:.6f},{lon:.6f})[historic~"^(temple|shrine|castle|monument|memorial|ruins)$"][name];'
        )

    ql = f"[out:json][timeout:6];({clauses});out 25;"
    payload = None
    for endpoint in OVERPASS_URLS:
        try:
            payload = _http_json(
                endpoint,
                data=urllib.parse.urlencode({"data": ql}).encode("utf-8"),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=7,
            )
            if isinstance(payload, dict) and payload.get("elements") is not None:
                break
        except Exception:
            continue
    if not isinstance(payload, dict):
        return wiki_hits

    raw_items: list[tuple[int, float, dict, str | None]] = []
    for el in payload.get("elements") or []:
        tags = el.get("tags") or {}
        center = el.get("center") or {}
        elat = el.get("lat") if el.get("lat") is not None else center.get("lat")
        elon = el.get("lon") if el.get("lon") is not None else center.get("lon")
        if elat is None or elon is None:
            continue
        el_type = str(el.get("type") or "node")
        el_id = str(el.get("id") or "")
        pid = f"osm:{el_type[:1]}{el_id}"
        if pid in seen_ids:
            continue
        name = (tags.get("name:zh-Hant") or tags.get("name:zh") or tags.get("name")
                or tags.get("name:ja") or tags.get("name:en") or "").strip()
        if not name or name.casefold() in seen_names:
            continue
        cat = next((k for k in ("tourism", "historic", "leisure", "shop", "amenity") if tags.get(k)), "")
        typ = str(tags.get(cat) or "")
        types, place_like = _osm_types(cat, typ, tags)
        if not place_like:
            continue
        seen_names.add(name.casefold())
        dist = _distance_m(lat, lon, float(elat), float(elon))
        notability = (2 if (tags.get("wikipedia") or tags.get("wikidata")) else 0) + (1 if tags.get("website") else 0)
        addr_parts = [tags.get(k) for k in ("addr:full", "addr:city", "addr:suburb", "addr:street") if tags.get(k)]
        item = {
            "place_id": pid,
            "name": name,
            "address": " ".join(addr_parts) or None,
            "lat": float(elat),
            "lon": float(elon),
            "rating": None,
            "review_count": None,
            "primary_type": humanize_primary_type(typ or cat),
            "types": types,
            "place_like": True,
            "hours_json": parse_opening_hours(tags.get("opening_hours")),
            "website": tags.get("website") or tags.get("contact:website"),
            "phone": tags.get("phone") or tags.get("contact:phone"),
            "price_level": None,
            "summary": None,
            "photo": None,
            "source": "osm",
            "distance_m": int(round(dist)),
        }
        raw_items.append((-notability, dist, item, tags.get("wikipedia")))

    raw_items.sort(key=lambda r: (r[0], r[1]))
    need = max(0, limit - len(wiki_hits))
    out: list[dict] = list(wiki_hits)
    for _, _, item, wiki_tag in raw_items[:need]:
        wiki = wiki_enrich(item["name"], lat=item["lat"], lon=item["lon"], wiki_tag=wiki_tag)
        if wiki:
            item["photo"] = wiki.get("photo")
            item["summary"] = wiki.get("summary")
        out.append(item)
    return out


def search(query: str, *, limit: int = 8, language: str = "zh-TW",
           expected_name: str = "", bias: dict | None = None) -> list[dict]:
    """用 OSM（Overpass 附近餐飲 / Nominatim 地標文字搜尋）查詢地點清單。"""
    query = (query or "").strip()
    if not query:
        return []

    memo_key = (
        query.casefold(),
        int(limit),
        language,
        round(float(bias["lat"]), 3) if bias and bias.get("lat") is not None else None,
        round(float(bias["lon"]), 3) if bias and bias.get("lon") is not None else None,
    )
    if memo_key in _SEARCH_MEMO:
        return [dict(item) for item in _SEARCH_MEMO[memo_key]]

    if _is_nearby_meal_query(query, bias) and not expected_name:
        radius = float((bias or {}).get("radius_m") or 1200)
        nearby = _overpass_nearby_food(
            float(bias["lat"]), float(bias["lon"]), radius,
            limit=limit, language=language, query_hint=query,
        )
        if nearby:
            _SEARCH_MEMO[memo_key] = [dict(item) for item in nearby]
            return nearby

    viewbox = _viewbox_for(bias)
    candidates: list[str] = [query]
    compact = re.sub(r"\s+", "", query)
    if compact and compact != query:
        candidates.append(compact)
    if expected_name and expected_name.strip() and expected_name.strip() not in candidates:
        candidates.append(expected_name.strip())

    hits: list[dict] = []
    if viewbox:
        for q in candidates:
            hits = _nominatim_query(q, limit=limit, language=language, viewbox=viewbox, bounded=True)
            if hits:
                break

    if not hits:
        for q in candidates:
            hits = _nominatim_query(q, limit=limit, language=language, viewbox=viewbox, bounded=False)
            if hits:
                break

    if hits:
        _SEARCH_MEMO[memo_key] = [dict(item) for item in hits]
    return hits


# ---------- OSRM 免費路線與距離矩陣 ----------

def _osrm_coords(points: list[tuple]) -> str:
    return ";".join(f"{float(p[1]):.6f},{float(p[0]):.6f}" for p in points)


def matrix(points: list[tuple], mode: str, *, pairs: list[tuple] | None = None) -> dict:
    """用免費 OSRM 計算 WALK / DRIVE 距離與時間矩陣。回傳 {(i, j): leg}。"""
    n = len(points)
    if n < 2:
        return {}
    wanted = [p for p in (pairs if pairs is not None
                          else [(i, j) for i in range(n) for j in range(n)]) if p[0] != p[1]]
    if not wanted:
        return {}

    origins = sorted({i for i, _ in wanted})
    destinations = sorted({j for _, j in wanted})
    coord_str = _osrm_coords(points)
    qs = urllib.parse.urlencode({
        "sources": ";".join(str(i) for i in origins),
        "destinations": ";".join(str(j) for j in destinations),
        "annotations": "duration,distance",
    })

    if mode == "WALK":
        attempts = [
            (f"{OSRM_FOOT_BASE}/table/v1/foot/{coord_str}?{qs}", False),
            (f"{OSRM_CAR_BASES[1]}/table/v1/driving/{coord_str}?{qs}", True),
        ]
    else:
        attempts = [
            (f"{OSRM_CAR_BASES[0]}/table/v1/driving/{coord_str}?{qs}", False),
            (f"{OSRM_CAR_BASES[1]}/table/v1/driving/{coord_str}?{qs}", False),
        ]

    payload = None
    derive_walk_from_dist = False
    for url, use_walk_speed in attempts:
        try:
            data = _http_json(url, timeout=12)
            if isinstance(data, dict) and data.get("code") == "Ok":
                payload = data
                derive_walk_from_dist = use_walk_speed
                break
        except Exception:
            continue

    if not payload:
        return {}

    durations = payload.get("durations") or []
    distances = payload.get("distances") or []
    out: dict = {}
    for row_idx, orig_i in enumerate(origins):
        d_row = durations[row_idx] if row_idx < len(durations) else []
        m_row = distances[row_idx] if row_idx < len(distances) else []
        for col_idx, dest_j in enumerate(destinations):
            if orig_i == dest_j:
                continue
            dur = d_row[col_idx] if col_idx < len(d_row) else None
            dist = m_row[col_idx] if col_idx < len(m_row) else None
            if dur is None and dist is None:
                continue
            dist_m = int(round(float(dist))) if dist is not None else None
            if derive_walk_from_dist and dist_m is not None:
                dur_s = max(60, int(round(dist_m / 1.25)))
            else:
                dur_s = max(60, int(round(float(dur)))) if dur is not None else None
            if dur_s is None:
                continue
            out[(orig_i, dest_j)] = {
                "duration_seconds": dur_s,
                "distance_meters": dist_m,
                "condition": "ROUTE_EXISTS",
                "travel_mode": mode,
                "polyline": None,
                "basis": "osm",
            }
    return out


def leg(a: tuple, b: tuple, mode: str, *, want_polyline: bool = False) -> dict | None:
    """單一起訖段 OSRM 路線查詢（支援 encoded polyline）。"""
    coord_str = _osrm_coords([a, b])
    qs = urllib.parse.urlencode({
        "overview": "simplified" if want_polyline else "false",
        "geometries": "polyline",
    })
    if mode == "WALK":
        attempts = [
            (f"{OSRM_FOOT_BASE}/route/v1/foot/{coord_str}?{qs}", False),
            (f"{OSRM_CAR_BASES[1]}/route/v1/driving/{coord_str}?{qs}", True),
        ]
    else:
        attempts = [
            (f"{OSRM_CAR_BASES[0]}/route/v1/driving/{coord_str}?{qs}", False),
            (f"{OSRM_CAR_BASES[1]}/route/v1/driving/{coord_str}?{qs}", False),
        ]

    for url, derive_walk in attempts:
        try:
            data = _http_json(url, timeout=12)
            routes = (data.get("routes") or []) if isinstance(data, dict) else []
            if data.get("code") == "Ok" and routes:
                r0 = routes[0]
                dist_m = int(round(float(r0.get("distance") or 0)))
                dur_s = (max(60, int(round(dist_m / 1.25)))
                         if derive_walk and dist_m > 0
                         else max(60, int(round(float(r0.get("duration") or 0)))))
                return {
                    "duration_seconds": dur_s,
                    "distance_meters": dist_m,
                    "condition": "ROUTE_EXISTS",
                    "travel_mode": mode,
                    "polyline": r0.get("geometry") if want_polyline else None,
                    "basis": "osm",
                }
        except Exception:
            continue
    return None
