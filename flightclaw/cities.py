"""City reference lookups — the layer accommodation needs and flights never did.

Flights are keyed on airports. Hotels are not, and the gap between the two is
not cosmetic:

    NRT / HND  →  東京    two airports, one hotel market
    KIX / ITM  →  大阪    searching both is the same search, run twice
    CTS        →  札幌    the airport is in Chitose; nobody sleeps in Chitose
    KMQ        →  金澤    小松機場 exists to get you to Kanazawa

Without this module a stay search either duplicates work or centres its radius
on a runway. The city's `lat`/`lon` are therefore the **city centre**, not the
airport's — using KIX's coordinates to look for a hotel in Osaka puts the
search box in Osaka Bay.

`code` is the IATA metropolitan-area code where one exists (TYO, OSA, SEL,
SPK, PAR, LON, NYC, MIL, ROM, STO, SAO, RIO, BUE, JKT, YTO), otherwise the
airport's own code. That is an existing standard rather than a taxonomy
invented here, which matters the first time someone adds an airport.

Reads are cached in-process, same as airports.py — the scan loops call them
once per row.
"""

from __future__ import annotations

import math
import threading

try:
    from .database import Airport, City, StayArea, get_session
except ImportError:  # loaded via sys.path by the scripts, not as a package
    from database import Airport, City, StayArea, get_session

_lock = threading.Lock()
_cache: dict | None = None

# Metres per minute at a normal walking pace, and the detour factor that turns
# straight-line distance into something resembling streets. 80 m/min ≈ 4.8 km/h;
# the 1.35 multiplier is the usual planning figure for grid-ish city blocks.
# It is an estimate and the UI says so — 「約 4 分」, never 「4 分」.
WALK_M_PER_MIN = 80.0
WALK_DETOUR = 1.35


def _load() -> dict:
    global _cache
    with _lock:
        if _cache is not None:
            return _cache
        with get_session() as session:
            cities = {
                row.code: {
                    "code": row.code,
                    "name": row.name,
                    "name_en": row.name_en,
                    "country": row.country,
                    "region": row.region,
                    "lat": row.lat,
                    "lon": row.lon,
                    "tz": row.tz,
                }
                for row in session.query(City).all()
            }
            airport_city = {
                code: city
                for code, city in session.query(Airport.code, Airport.city_code).all()
                if city
            }
            areas: dict[str, list[dict]] = {}
            for row in session.query(StayArea).order_by(StayArea.sort_order).all():
                areas.setdefault(row.city_code, []).append({
                    "id": row.id,
                    "city_code": row.city_code,
                    "name": row.name,
                    "name_en": row.name_en,
                    "lat": row.lat,
                    "lon": row.lon,
                    "radius_m": row.radius_m,
                    "hub_station": row.hub_station,
                    "sort_order": row.sort_order,
                })
        city_airports: dict[str, list[str]] = {}
        for airport, city in airport_city.items():
            city_airports.setdefault(city, []).append(airport)
        for codes in city_airports.values():
            codes.sort()
        _cache = {
            "cities": cities,
            "airport_city": airport_city,
            "city_airports": city_airports,
            "areas": areas,
        }
        return _cache


def refresh() -> None:
    """Drop the cache. Call after writing cities, airports or stay_areas."""
    global _cache
    with _lock:
        _cache = None


# ---------- one city ----------

def get(code: str) -> dict | None:
    return _load()["cities"].get((code or "").upper())


def exists(code: str) -> bool:
    return (code or "").upper() in _load()["cities"]


def name(code: str) -> str:
    city = get(code)
    return city["name"] if city else (code or "")


def label(code: str) -> str:
    """'大阪(OSA)' — the form Telegram digests and log lines use."""
    city = get(code)
    return f"{city['name']}({code.upper()})" if city else (code or "")


def coords_of(code: str) -> tuple[float, float] | None:
    city = get(code)
    if not city or city["lat"] is None or city["lon"] is None:
        return None
    return city["lat"], city["lon"]


def tz_of(code: str) -> str | None:
    city = get(code)
    return city["tz"] if city else None


def all_cities() -> list[dict]:
    return sorted(_load()["cities"].values(), key=lambda c: (c["region"] or "", c["name"]))


# ---------- airport ⇄ city ----------

def for_airport(airport_code: str) -> str | None:
    """City code you would book a hotel in when flying into this airport."""
    return _load()["airport_city"].get((airport_code or "").upper())


def airports_of(city_code: str) -> list[str]:
    return list(_load()["city_airports"].get((city_code or "").upper(), []))


def resolve(*names: str) -> list[str]:
    """City codes for any mix of city codes, airport codes, names or countries.

    Accepts what a person would type — 「東京」, 「NRT」, 「TYO」, 「日本」 — so
    the chat agent and the API can share one entry point instead of each
    growing its own guesswork.
    """
    data = _load()
    out: list[str] = []
    for raw in names:
        token = (raw or "").strip()
        if not token:
            continue
        upper = token.upper()
        if upper in data["cities"]:
            out.append(upper)
            continue
        mapped = data["airport_city"].get(upper)
        if mapped:
            out.append(mapped)
            continue
        matches = [
            c["code"] for c in data["cities"].values()
            if token == c["name"] or (c["name_en"] and token.lower() == c["name_en"].lower())
        ]
        if not matches:
            matches = [
                c["code"] for c in data["cities"].values()
                if c["country"] == token or c["region"] == token
            ]
        if not matches:
            matches = [
                c["code"] for c in data["cities"].values()
                if token in c["name"] or (c["name_en"] and token.lower() in c["name_en"].lower())
            ]
        out.extend(matches)
    seen: set[str] = set()
    return [c for c in out if not (c in seen or seen.add(c))]


def search(query: str, limit: int = 10) -> list[dict]:
    """Fuzzy city lookup for the agent's resolve tool and the UI's pickers."""
    token = (query or "").strip()
    if not token:
        return []
    lowered = token.lower()
    scored = []
    for city in _load()["cities"].values():
        name_en = (city["name_en"] or "").lower()
        if token == city["code"] or lowered == city["code"].lower():
            score = 0
        elif token == city["name"] or lowered == name_en:
            score = 1
        elif city["name"].startswith(token) or name_en.startswith(lowered):
            score = 2
        elif token in city["name"] or lowered in name_en:
            score = 3
        elif token in (city["country"] or "") or token in (city["region"] or ""):
            score = 4
        else:
            continue
        scored.append((score, city["name"], city))
    scored.sort(key=lambda item: (item[0], item[1]))
    return [city for _, _, city in scored[:limit]]


# ---------- stay areas ----------

def areas_of(city_code: str) -> list[dict]:
    return list(_load()["areas"].get((city_code or "").upper(), []))


def area(area_id: str) -> dict | None:
    for entries in _load()["areas"].values():
        for entry in entries:
            if entry["id"] == area_id:
                return entry
    return None


def has_areas(city_code: str) -> bool:
    return bool(_load()["areas"].get((city_code or "").upper()))


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle metres. Haversine, because city-scale flat-earth error is
    small but the same function is used for 4 km resort areas in Okinawa."""
    radius = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))


def walk_minutes(lat: float | None, lon: float | None, area_id: str) -> int | None:
    """Rough walking minutes from a property to that area's hub.

    Straight-line × a detour factor, not a routed path: this is here to
    separate 「4 分」 from 「20 分」, which is the decision it feeds. Anything
    finer would be false precision from coordinates alone.
    """
    if lat is None or lon is None:
        return None
    target = area(area_id)
    if not target:
        return None
    metres = distance_m(lat, lon, target["lat"], target["lon"]) * WALK_DETOUR
    return max(1, round(metres / WALK_M_PER_MIN))


def nearest_area(city_code: str, lat: float | None, lon: float | None) -> dict | None:
    """Which curated area a property falls in, or None when it is outside them all.

    Outside is a real answer, not a failure: a hotel 6 km from every area a
    person would choose should not be quietly filed under the closest one.
    """
    if lat is None or lon is None:
        return None
    best = None
    best_distance = None
    for entry in areas_of(city_code):
        metres = distance_m(lat, lon, entry["lat"], entry["lon"])
        if metres <= entry["radius_m"] and (best_distance is None or metres < best_distance):
            best, best_distance = entry, metres
    return best
