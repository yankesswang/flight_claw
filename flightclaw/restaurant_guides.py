"""Curated Michelin Bib Gourmand & CatchTable restaurant guide enrichment.

Provides deterministic offline Michelin Bib Gourmand lookup (backed by
`data/michelin_bib.csv` and synced into `restaurant_guides`), Korean
CatchTable lookup/caching in `restaurant_guides` (with `FLIGHTCLAW_TEST_MODE=1`
offline guard), and city signature dish reference tables for P0-6 meal scoring.
"""

from __future__ import annotations

import csv
import json
import os
import re
import threading
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from . import cities
    from .database import get_session
    from .itinerary_models import RestaurantGuide
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import cities
    from database import get_session
    from itinerary_models import RestaurantGuide

DATA_PATH = Path(__file__).resolve().parent / "data" / "michelin_bib.csv"
CATCHTABLE_TTL = timedelta(days=7)
CATCHTABLE_CITIES = {"SEL", "PUS", "CJU"}
CATCHTABLE_BASE = "https://www.catchtable.net/api/search"
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

_lock = threading.Lock()
_csv_cache: list[dict] | None = None

# Known district / excursion names that belong to a city code even when the trip
# destination was stored as an airport (e.g. KIX -> OSA while day area is 京都/嵐山).
_AREA_CITY_HINTS: dict[str, str] = {
    "京都": "UKY", "kyoto": "UKY", "祇園": "UKY", "東山": "UKY", "嵐山": "UKY",
    "伏見": "UKY", "宇治": "UKY", "錦市場": "UKY", "河原町": "UKY", "烏丸": "UKY",
    "金閣寺": "UKY", "洛中": "UKY", "八坂": "UKY", "清水": "UKY",
    "大阪": "OSA", "osaka": "OSA", "難波": "OSA", "道頓堀": "OSA", "梅田": "OSA",
    "心齋橋": "OSA", "天王寺": "OSA", "新世界": "OSA",
    "東京": "TYO", "tokyo": "TYO", "新宿": "TYO", "澀谷": "TYO", "渋谷": "TYO",
    "銀座": "TYO", "淺草": "TYO", "浅草": "TYO", "上野": "TYO", "池袋": "TYO",
    "築地": "TYO", "秋葉原": "TYO", "六本木": "TYO",
    "福岡": "FUK", "博多": "FUK", "天神": "FUK", "fukuoka": "FUK",
    "札幌": "SPK", "薄野": "SPK", "大通": "SPK", "sapporo": "SPK",
    "首爾": "SEL", "seoul": "SEL", "明洞": "SEL", "弘大": "SEL", "江南": "SEL",
    "東大門": "SEL", "聖水": "SEL", "景福宮": "SEL",
    "釜山": "PUS", "busan": "PUS", "海雲台": "PUS", "西面": "PUS", "南浦": "PUS",
    "台北": "TPE", "臺北": "TPE", "taipei": "TPE", "信義": "TPE", "西門": "TPE",
    "中山": "TPE", "永康": "TPE",
    "曼谷": "BKK", "bangkok": "BKK", "暹羅": "BKK", "素坤逸": "BKK",
    "新加坡": "SIN", "singapore": "SIN", "牛車水": "SIN",
    "香港": "HKG", "hong kong": "HKG", "中環": "HKG", "尖沙咀": "HKG",
    "巴黎": "PAR", "paris": "PAR",
    "倫敦": "LON", "london": "LON",
}

# City signature dishes: city_code -> list of (Display Label, tuple of lowercase keywords)
SIGNATURE_DISHES: dict[str, list[tuple[str, tuple[str, ...]]]] = {
    "UKY": [
        ("京湯豆腐", ("湯豆腐", "豆水楼", "順正", "tofu", "ゆどうふ")),
        ("京懷石／京料理", ("懐石", "会席", "京料理", "懷石", "kaiseki")),
        ("京都烏龍／蕎麥", ("うどん", "そば", "烏龍麵", "蕎麥麵", "麺蔵", "尾張屋")),
        ("宇治抹茶甜點", ("抹茶", "宇治茶", "和菓子", "茶寮", "matcha", "甘味")),
        ("親子丼／鰻魚飯", ("親子丼", "うなぎ", "鰻", "ひつまぶし")),
    ],
    "OSA": [
        ("章魚燒", ("たこ焼き", "たこ焼", "章魚燒", "takoyaki", "わなか")),
        ("大阪燒／廣島燒", ("お好み焼き", "お好み焼", "大阪燒", "okonomiyaki", "美津の")),
        ("大阪串炸", ("串かつ", "串揚げ", "串炸", "kushikatsu", "だるま")),
        ("黑毛和牛燒肉", ("焼肉", "和牛", "燒肉", "yakiniku")),
    ],
    "TYO": [
        ("江戶前壽司", ("寿司", "鮨", "壽司", "sushi")),
        ("東京名店拉麵", ("ラーメン", "らーめん", "つけ麺", "中華そば", "拉麵", "ramen")),
        ("東京天婦羅／炸豬排", ("天ぷら", "とんかつ", "天婦羅", "炸豬排", "tonkatsu", "tempura")),
        ("月島文字燒", ("もんじゃ", "文字燒")),
        ("鰻魚飯／壽喜燒", ("うなぎ", "すき焼き", "鰻魚", "壽喜燒")),
    ],
    "FUK": [
        ("博多豚骨拉麵", ("豚骨", "博多らーめん", "ラーメン", "拉麵", "tonkotsu")),
        ("博多牛腸鍋", ("もつ鍋", "牛腸鍋", "motsunabe")),
        ("博多水炊雞鍋", ("水炊き", "水炊")),
        ("明太子料理", ("明太子", "めんたい")),
    ],
    "SPK": [
        ("札幌湯咖哩", ("スープカレー", "湯咖哩", "soup curry", "garaku")),
        ("札幌味噌拉麵", ("味噌ラーメン", "味噌", "信玄", "ラーメン")),
        ("成吉思汗烤羊肉", ("ジンギスカン", "成吉思汗")),
        ("北海道海鮮／螃蟹", ("海鮮", "カニ", "蟹", "海胆", "うに")),
    ],
    "SEL": [
        ("韓式烤肉／韓牛", ("갈비", "삼겹살", "한우", "烤肉", "韓牛", "bbq", "육회")),
        ("參雞湯／一隻雞", ("삼계탕", "닭한마리", "參雞湯", "人參雞", "一隻雞")),
        ("韓式醬蟹", ("간장게장", "게방식당", "醬蟹", "醬油蟹")),
        ("韓式刀削麵／冷麵", ("칼국수", "냉면", "명동교자", "刀削麵", "冷麵")),
    ],
    "PUS": [
        ("釜山豬肉湯飯", ("돼지국밥", "豬肉湯飯")),
        ("釜山海鮮／鰻魚", ("해물", "장어", "해목", "海鮮", "鰻魚")),
        ("釜山小麥冷麵", ("밀면", "冷麵")),
    ],
    "TPE": [
        ("台北牛肉麵", ("牛肉麵", "beef noodle", "永康")),
        ("台灣小籠包", ("小籠包", "鼎泰豐", "xiaolongbao")),
        ("台式早餐／豆漿", ("豆漿", "燒餅", "阜杭", "滷肉飯", "雞湯")),
    ],
    "BKK": [
        ("泰式炒河粉", ("pad thai", "ผัดไทย", "河粉", "thipsamai")),
        ("曼谷船麵／冬蔭功", ("tom yum", "boat noodle", "冬蔭功", "船麵")),
        ("泰式海南雞飯／蟹肉蛋", ("chicken rice", "ข้าวมันไก่", "jay fai", "海南雞")),
    ],
    "SIN": [
        ("海南雞飯", ("chicken rice", "海南雞飯", "天天")),
        ("肉骨茶", ("bak kut teh", "肉骨茶", "松發")),
        ("辣椒螃蟹／叻沙", ("chili crab", "laksa", "叻沙", "辣椒螃蟹")),
    ],
    "HKG": [
        ("港式雲吞麵／牛腩", ("雲吞麵", "牛腩", "wonton", "麥奀", "九記")),
        ("港式燒鵝／點心", ("燒鵝", "點心", "dim sum", "roast goose", "一樂")),
    ],
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _is_test_mode() -> bool:
    return (os.environ.get("FLIGHTCLAW_TEST_MODE") or "").strip() == "1"


def _normalise(name: str | None) -> str:
    text = re.sub(r"[\s　・･'’\"”「」（）()【】\-_]", "", name or "")
    text = re.sub(r"(本店|支店|総本店|本館|店)$", "", text)
    return text.lower()


def resolve_city_code(city_or_dest: str | None, area_name: str | None = None) -> str | None:
    """Resolve city/area/airport text into a canonical city code."""
    for raw in (area_name, city_or_dest):
        token = (raw or "").strip()
        if not token:
            continue
        lowered = token.lower()
        for hint, code in _AREA_CITY_HINTS.items():
            if hint in token or hint in lowered:
                return code
        upper = token.upper()
        if cities.exists(upper):
            return upper
        mapped = cities.for_airport(upper)
        if mapped:
            return mapped
        try:
            resolved = cities.resolve(token)
            if resolved:
                return resolved[0]
        except Exception:
            pass
    return None


def load_michelin_bib(*, refresh: bool = False) -> list[dict]:
    """Read curated Michelin Bib Gourmand / notable entries from CSV."""
    global _csv_cache
    with _lock:
        if _csv_cache is not None and not refresh:
            return [dict(r) for r in _csv_cache]
        rows: list[dict] = []
        if DATA_PATH.exists():
            with DATA_PATH.open("r", encoding="utf-8", newline="") as fh:
                for raw in csv.DictReader(fh):
                    lat = float(raw["lat"]) if raw.get("lat") else None
                    lon = float(raw["lon"]) if raw.get("lon") else None
                    rows.append({
                        "id": (raw.get("id") or "").strip(),
                        "source": (raw.get("source") or "michelin_bib").strip(),
                        "city_code": (raw.get("city_code") or "").strip().upper(),
                        "name": (raw.get("name") or "").strip(),
                        "name_local": (raw.get("name_local") or "").strip() or None,
                        "cuisine": (raw.get("cuisine") or "").strip() or None,
                        "award": (raw.get("award") or "Bib Gourmand").strip(),
                        "booking_difficulty": (raw.get("booking_difficulty") or "moderate").strip(),
                        "signature_dish": (raw.get("signature_dish") or "").strip() or None,
                        "lat": lat,
                        "lon": lon,
                        "url": (raw.get("url") or "").strip() or None,
                    })
        _csv_cache = rows
        return [dict(r) for r in rows]


def _row_to_dict(row: RestaurantGuide) -> dict:
    payload = {}
    if row.payload_json:
        try:
            payload = json.loads(row.payload_json)
        except (ValueError, TypeError):
            payload = {}
    return {
        "id": row.id,
        "source": row.source,
        "city_code": row.city_code,
        "name": row.name,
        "name_local": row.name_local,
        "cuisine": row.cuisine,
        "award": row.award,
        "booking_difficulty": row.booking_difficulty,
        "signature_dish": payload.get("signature_dish"),
        "lat": row.lat,
        "lon": row.lon,
        "url": row.url,
        "payload": payload,
    }


def sync_michelin_to_db(city_code: str | None = None) -> int:
    """Upsert curated Michelin Bib Gourmand CSV entries into `restaurant_guides`."""
    entries = load_michelin_bib()
    if city_code:
        code = city_code.upper()
        entries = [e for e in entries if e["city_code"] == code]
    if not entries:
        return 0
    now = _utcnow()
    count = 0
    try:
        with get_session() as session:
            for entry in entries:
                if not entry["id"]:
                    continue
                row = session.get(RestaurantGuide, entry["id"])
                if row is None:
                    row = RestaurantGuide(id=entry["id"])
                    session.add(row)
                row.source = entry["source"]
                row.city_code = entry["city_code"]
                row.name = entry["name"]
                row.name_local = entry["name_local"]
                row.cuisine = entry["cuisine"]
                row.award = entry["award"]
                row.booking_difficulty = entry["booking_difficulty"]
                row.url = entry["url"]
                row.lat = entry["lat"]
                row.lon = entry["lon"]
                row.payload_json = json.dumps(
                    {"signature_dish": entry.get("signature_dish")},
                    ensure_ascii=False,
                )
                row.updated_at = now
                count += 1
            session.commit()
    except Exception:
        return 0
    return count


def get_michelin_guides(city_code: str) -> list[dict]:
    """Return Michelin entries for `city_code` (from DB if synced, else CSV)."""
    code = (city_code or "").upper()
    if not code:
        return []
    try:
        sync_michelin_to_db(code)
        with get_session() as session:
            rows = session.query(RestaurantGuide).filter(
                RestaurantGuide.city_code == code,
                RestaurantGuide.source == "michelin_bib",
            ).all()
            if rows:
                return [_row_to_dict(r) for r in rows]
    except Exception:
        pass
    return [r for r in load_michelin_bib() if r["city_code"] == code]


def _fetch_catchtable_web(city_code: str, query: str = "") -> list[dict]:
    """Best-effort CatchTable web lookup for Korean cities. Fail-closed on error."""
    if _is_test_mode():
        return []
    term = urllib.parse.quote((query or city_code).strip())
    url = f"{CATCHTABLE_BASE}?keyword={term}"
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": UA, "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return []
    items = raw.get("shops") or raw.get("data") or raw.get("items") or []
    out: list[dict] = []
    for item in items[:10]:
        if not isinstance(item, dict):
            continue
        name = (item.get("shopName") or item.get("name") or "").strip()
        if not name:
            continue
        slug = str(item.get("shopRef") or item.get("id") or _normalise(name))
        out.append({
            "id": f"ct:{city_code}:{slug}",
            "source": "catchtable",
            "city_code": city_code,
            "name": name,
            "name_local": item.get("nameEn") or item.get("name_local"),
            "cuisine": item.get("foodKind") or item.get("cuisine") or "korean",
            "award": "CatchTable 熱門訂位",
            "booking_difficulty": (
                "hard" if item.get("waitingCount", 0) or item.get("isReservationRequired")
                else "moderate"
            ),
            "url": item.get("url") or f"https://www.catchtable.net/shop/{slug}",
            "lat": item.get("lat"),
            "lon": item.get("lon"),
            "payload": {
                "waiting_count": item.get("waitingCount"),
                "rating": item.get("rating"),
                "signature_dish": item.get("signature"),
            },
        })
    return out


def lookup_catchtable(
    city_code: str,
    query: str = "",
    *,
    fetcher=None,
) -> list[dict]:
    """Look up CatchTable entries for Korean cities with SQLite cache + test guard."""
    code = (city_code or "").upper()
    if code not in CATCHTABLE_CITIES:
        return []

    now = _utcnow()
    cached: list[dict] = []
    try:
        with get_session() as session:
            rows = session.query(RestaurantGuide).filter(
                RestaurantGuide.city_code == code,
                RestaurantGuide.source == "catchtable",
            ).all()
            for row in rows:
                updated = row.updated_at
                if updated is not None and updated.tzinfo is None:
                    updated = updated.replace(tzinfo=timezone.utc)
                if updated and now - updated <= CATCHTABLE_TTL:
                    cached.append(_row_to_dict(row))
    except Exception:
        cached = []

    if cached:
        if not query:
            return cached
        q = _normalise(query)
        filtered = [
            r for r in cached
            if q in _normalise(r.get("name")) or q in _normalise(r.get("name_local"))
        ]
        return filtered or cached

    if _is_test_mode() and fetcher is None:
        return []

    try:
        fetched = fetcher(code, query) if fetcher is not None else _fetch_catchtable_web(code, query)
    except Exception:
        return []

    if not fetched:
        return []

    saved: list[dict] = []
    try:
        with get_session() as session:
            for item in fetched:
                name = (item.get("name") or "").strip()
                if not name:
                    continue
                gid = item.get("id") or f"ct:{code}:{_normalise(name)}"
                row = session.get(RestaurantGuide, gid)
                if row is None:
                    row = RestaurantGuide(id=gid)
                    session.add(row)
                row.source = "catchtable"
                row.city_code = code
                row.name = name
                row.name_local = item.get("name_local")
                row.cuisine = item.get("cuisine")
                row.award = item.get("award") or "CatchTable"
                row.booking_difficulty = item.get("booking_difficulty") or "moderate"
                row.url = item.get("url")
                row.lat = item.get("lat")
                row.lon = item.get("lon")
                row.payload_json = json.dumps(item.get("payload") or {}, ensure_ascii=False)
                row.updated_at = now
                saved.append({
                    **item,
                    "id": gid,
                    "source": "catchtable",
                    "city_code": code,
                })
            session.commit()
    except Exception:
        return fetched
    return saved


def signature_dishes_for(
    city_or_dest: str | None,
    area_name: str | None = None,
) -> list[tuple[str, tuple[str, ...]]]:
    code = resolve_city_code(city_or_dest, area_name)
    return list(SIGNATURE_DISHES.get(code or "", []))


def match_signature_dish(
    place: dict,
    city_or_dest: str | None,
    area_name: str | None = None,
) -> str | None:
    """Return the matched local signature dish label if `place` serves a city specialty."""
    dishes = signature_dishes_for(city_or_dest, area_name)
    if not dishes:
        return None
    tb = place.get("tabelog") or {}
    guide = place.get("guide") or {}
    haystack = " ".join(
        str(v or "") for v in (
            place.get("name"),
            place.get("type"),
            place.get("primary_type"),
            place.get("summary"),
            tb.get("genre"),
            tb.get("pr"),
            guide.get("signature_dish"),
            guide.get("cuisine"),
        )
    ).lower()
    if not haystack.strip():
        return None
    for label, keywords in dishes:
        if any(kw in haystack for kw in keywords):
            return label
    return None


def _match_guide_row(candidate: dict, guides: list[dict]) -> dict | None:
    cand_names = [
        _normalise(candidate.get("name")),
        _normalise(candidate.get("name_local")),
    ]
    cand_names = [n for n in cand_names if n]
    cand_lat = candidate.get("lat")
    cand_lon = candidate.get("lon")
    for g in guides:
        g_names = [_normalise(g.get("name")), _normalise(g.get("name_local"))]
        g_names = [n for n in g_names if n]
        for cn in cand_names:
            for gn in g_names:
                if cn == gn or (len(cn) >= 3 and len(gn) >= 3 and (cn in gn or gn in cn)):
                    return g
        if (
            cand_lat is not None and cand_lon is not None
            and g.get("lat") is not None and g.get("lon") is not None
        ):
            if cities.distance_m(cand_lat, cand_lon, g["lat"], g["lon"]) <= 80.0:
                return g
    return None


def enrich_candidates(
    candidates: list[dict],
    city_or_dest: str | None,
    *,
    area_name: str | None = None,
    catchtable_fetcher=None,
) -> dict:
    """Attach Michelin Bib Gourmand & CatchTable guide metadata onto matching candidates."""
    city_code = resolve_city_code(city_or_dest, area_name)
    if not city_code:
        return {
            "city_code": None,
            "matched": 0,
            "michelin": [],
            "catchtable": [],
            "signature_dishes": [],
        }

    michelin = get_michelin_guides(city_code)
    catchtable = lookup_catchtable(city_code, fetcher=catchtable_fetcher)
    combined = michelin + catchtable

    matched = 0
    for cand in candidates:
        hit = _match_guide_row(cand, combined)
        if hit:
            cand["guide"] = {
                "id": hit.get("id"),
                "source": hit.get("source"),
                "award": hit.get("award"),
                "cuisine": hit.get("cuisine"),
                "booking_difficulty": hit.get("booking_difficulty"),
                "signature_dish": hit.get("signature_dish"),
                "url": hit.get("url"),
            }
            matched += 1

    return {
        "city_code": city_code,
        "matched": matched,
        "michelin": michelin[:6],
        "catchtable": catchtable[:6],
        "signature_dishes": [label for label, _ in SIGNATURE_DISHES.get(city_code, [])],
    }
