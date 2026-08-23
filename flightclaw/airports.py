"""Airport reference lookups — names, geography, coordinates, groupings.

Before this module the same facts lived in five hand-maintained dicts that had
quietly drifted apart:

    scripts/scan_fullyear.py        REGIONS            98 codes
    scripts/track_lunar_newyear.py  REGIONS            48 codes
    flightclaw/api.py               _VACATION_DEST_LABELS  96 codes
    scripts/daily_check.py          _AIRPORT_NAMES     96 codes
    flightclaw/ui/index.html        MAP_COORDS        132 codes

Union: 157 airports. Only two labels actually disagreed (CTS, OKA — the short
Telegram names lost to the fuller scan labels), but adding one destination meant
editing up to five files, and the map silently dropped any airport nobody
remembered to add coordinates for.

Everything now comes from the `airports` table, seeded from data/airports.csv.
Reads are cached in-process because the scan loops call them per row.
"""

from __future__ import annotations

import json
import threading

try:
    from .database import Airport, AirportGroup, get_session
except ImportError:  # loaded via sys.path by the scripts, not as a package
    from database import Airport, AirportGroup, get_session

# "Everywhere" as accepted by --countries and by watch specs.
ALL = "全球"

_lock = threading.Lock()
_cache: dict | None = None


def _load() -> dict:
    global _cache
    with _lock:
        if _cache is not None:
            return _cache
        with get_session() as session:
            rows = session.query(Airport).all()
            groups = {
                g.name: json.loads(g.codes_json)
                for g in session.query(AirportGroup).all()
            }
            by_code = {
                r.code: {
                    "code": r.code,
                    "name": r.name,
                    "name_en": r.name_en,
                    "country": r.country,
                    "region": r.region,
                    "lat": r.lat,
                    "lon": r.lon,
                    "scan_default": bool(r.scan_default),
                }
                for r in rows
            }
        regions: dict[str, list[str]] = {}
        countries: dict[str, list[str]] = {}
        for code, a in by_code.items():
            if a["region"]:
                regions.setdefault(a["region"], []).append(code)
            if a["country"]:
                countries.setdefault(a["country"], []).append(code)
        _cache = {
            "by_code": by_code,
            "regions": regions,
            "countries": countries,
            "groups": groups,
        }
        return _cache


def refresh() -> None:
    """Drop the cache. Call after writing airports or airport_groups."""
    global _cache
    with _lock:
        _cache = None


# ---------- single airport ----------

def name(code: str) -> str:
    """Display name, falling back to the code itself for unknown airports."""
    a = _load()["by_code"].get((code or "").upper())
    return a["name"] if a else code


def label(code: str, with_code: bool = True) -> str:
    """'東京成田(NRT)' — the form used in Telegram digests and log lines."""
    code = (code or "").upper()
    a = _load()["by_code"].get(code)
    if not a:
        return code
    return f"{a['name']}({code})" if with_code else a["name"]


def region_of(code: str) -> str | None:
    a = _load()["by_code"].get((code or "").upper())
    return a["region"] if a else None


def country_of(code: str) -> str | None:
    a = _load()["by_code"].get((code or "").upper())
    return a["country"] if a else None


def coords_of(code: str) -> tuple[float, float] | None:
    a = _load()["by_code"].get((code or "").upper())
    if not a or a["lat"] is None or a["lon"] is None:
        return None
    return a["lat"], a["lon"]


def exists(code: str) -> bool:
    return (code or "").upper() in _load()["by_code"]


# ---------- sets of airports ----------

def codes(region: str | None = None, country: str | None = None,
          scan_default: bool | None = None) -> list[str]:
    """Airport codes matching every filter given, sorted for stable output."""
    data = _load()
    out = set(data["by_code"])
    if region is not None:
        out &= set(data["regions"].get(region, []))
    if country is not None:
        out &= set(data["countries"].get(country, []))
    if scan_default is not None:
        out &= {c for c, a in data["by_code"].items()
                if a["scan_default"] is scan_default}
    return sorted(out)


def labels(codes_: list[str] | None = None) -> dict[str, str]:
    """{code: name} for the given codes, or for every known airport."""
    by_code = _load()["by_code"]
    if codes_ is None:
        return {c: a["name"] for c, a in by_code.items()}
    return {c: by_code[c]["name"] for c in (x.upper() for x in codes_) if c in by_code}


def coords() -> dict[str, list[float]]:
    """{code: [lat, lon]} for every airport that has coordinates."""
    return {c: [a["lat"], a["lon"]] for c, a in _load()["by_code"].items()
            if a["lat"] is not None and a["lon"] is not None}


def regions() -> dict[str, list[str]]:
    return {r: sorted(cs) for r, cs in _load()["regions"].items()}


def countries() -> dict[str, list[str]]:
    return {c: sorted(cs) for c, cs in _load()["countries"].items()}


def region_names() -> list[str]:
    return sorted(_load()["regions"])


def country_names() -> list[str]:
    return sorted(_load()["countries"])


def group_names() -> list[str]:
    return sorted(_load()["groups"])


def search(query: str, limit: int = 10) -> list[dict]:
    """Substring match against code / 中文名 / 英文名。

    給 chat agent 做「東京 → NRT/HND」這種解析用：resolve() 只認完整的
    區域／國家／群組名稱，城市名（「東京」不是國家也不是代碼）會落到這裡。
    """
    q = (query or "").strip().lower()
    if not q:
        return []
    out = []
    for code, a in _load()["by_code"].items():
        hay = f"{code} {a['name'] or ''} {a['name_en'] or ''}".lower()
        if q in hay:
            out.append({
                "code": code,
                "name": a["name"],
                "name_en": a["name_en"],
                "country": a["country"],
                "region": a["region"],
            })
    out.sort(key=lambda x: x["code"])
    return out[:limit]


# ---------- resolving user input ----------

class UnknownScope(ValueError):
    """A name that is not a region, country, custom group or airport code."""


def resolve(*names: str, scan_default: bool | None = None) -> list[str]:
    """Turn user-supplied scope names into airport codes.

    Accepts, in this order of precedence: '全球', a region ('東北亞'), a country
    ('日本'), a user-defined group, or a bare IATA code. This is what lets a watch
    spec say "日本" instead of listing 30 airports, and what makes --countries and
    --region the same mechanism rather than two parallel ones.

    scan_default=True restricts the result to destinations the full-year scan
    covers, which is how callers keep their existing scope while the underlying
    table holds more airports than they used to know about.
    """
    data = _load()
    out: set[str] = set()
    for raw in names:
        scope = (raw or "").strip()
        if not scope:
            continue
        if scope == ALL:
            out |= set(data["by_code"])
        elif scope in data["regions"]:
            out |= set(data["regions"][scope])
        elif scope in data["countries"]:
            out |= set(data["countries"][scope])
        elif scope in data["groups"]:
            out |= {c.upper() for c in data["groups"][scope]}
        elif scope.upper() in data["by_code"]:
            out.add(scope.upper())
        else:
            raise UnknownScope(scope)
    if scan_default is not None:
        out &= {c for c, a in data["by_code"].items()
                if a["scan_default"] is scan_default}
    return sorted(out)


def scope_help() -> str:
    """One line listing every accepted --countries / --region value."""
    return (f"{ALL}、區域({'、'.join(region_names())})、"
            f"國家({len(country_names())} 個)、自訂群組、或 IATA 代碼")


# ---------- custom groups ----------

def save_group(group: str, codes_: list[str]) -> None:
    """Create or replace a user-defined group."""
    group = group.strip()
    if not group:
        raise ValueError("群組名稱不可為空")
    data = _load()
    if group in data["regions"] or group in data["countries"] or group == ALL:
        raise ValueError(f"「{group}」已經是內建區域／國家名稱")
    clean = sorted({c.upper() for c in codes_ if c})
    unknown = [c for c in clean if c not in data["by_code"]]
    if unknown:
        raise UnknownScope(f"未知機場代碼: {', '.join(unknown)}")
    with get_session() as session:
        existing = session.get(AirportGroup, group)
        if existing:
            existing.codes_json = json.dumps(clean)
        else:
            session.add(AirportGroup(name=group, codes_json=json.dumps(clean)))
        session.commit()
    refresh()


def delete_group(group: str) -> bool:
    with get_session() as session:
        existing = session.get(AirportGroup, group)
        if not existing:
            return False
        session.delete(existing)
        session.commit()
    refresh()
    return True
