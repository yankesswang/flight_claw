"""What the weather is actually like there, from observations rather than vibes.

A price is only half of 「值不值得現在訂」. 「這週票價是全年低點，但當地正值雨季，
歷史降雨日約占 60%」 is the other half, and the second clause is the one that
turns a cheap fare into a bad trip.

Two very different kinds of statement live here, and they are kept apart:

  * **Normals** are computed. `climate_normals` rows come from Open-Meteo's
    archive (ERA5 reanalysis) over the last ten full years, aggregated per
    month. `sample_years` is a real count, and a city that has never been
    fetched returns nothing at all — the same refusal-to-guess that holidays.py
    applies to unpublished calendars. A plausible invented average is worse
    than a blank, because a blank makes you go and look.

  * **Risks** are curated. 「颱風季」「霾害季」「極夜」 are named phenomena with
    published seasons, not something derivable from a temperature series, so
    they live in data/climate_risks.csv with a source per row.

Sunset is neither: it is arithmetic. Computed from latitude, longitude and the
date, because 「17:20 天就黑了」 changes an itinerary and needs no data source.

Network use is opt-in per city and permanent once cached: normals do not
change. Nothing here fails a request — an unreachable archive means
`available: false`, never a fabricated season.
"""

from __future__ import annotations

import json
import math
import os
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

try:
    from . import cities
    from .database import get_session
    from .trip_models import ClimateNormal
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import cities
    from database import get_session
    from trip_models import ClimateNormal

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
SOURCE = "open-meteo-era5"
FORECAST_SOURCE = "open-meteo-forecast"
HEAVY_RAIN_MM = 15.0
HEAVY_RAIN_PROB_MM = 8.0
HEAVY_RAIN_CODES = {65, 67, 82, 95, 96, 99}

# Ten years is the shortest window that averages out one freak season without
# reaching back into a meaningfully different climate. WMO normals use 30, but
# a 30-year mean understates how warm recent Augusts have actually been, and
# this table exists to help someone pack.
NORMAL_YEARS = 10

# A day with at least this much precipitation is a "rain day". 0.1mm is a damp
# morning; 1mm is the threshold most national services use for 降水日.
RAIN_DAY_MM = 1.0

_lock = threading.Lock()
_risk_cache: list[dict] | None = None

RISK_LABELS = {
    "typhoon": "颱風季",
    "cyclone": "熱帶氣旋季",
    "hurricane": "颶風季",
    "rainy": "雨季",
    "monsoon": "季風雨季",
    "snow": "降雪季",
    "cold": "嚴寒",
    "heat": "酷熱",
    "haze": "空污／霾害季",
    "storm": "冬季風暴",
    "polar_night": "極夜",
}

SEVERITY_RANK = {"high": 3, "medium": 2, "low": 1}


# ---------- curated seasonal risks ----------

def _load_risks() -> list[dict]:
    global _risk_cache
    with _lock:
        if _risk_cache is not None:
            return _risk_cache
        import csv
        import os

        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "data", "climate_risks.csv")
        rows: list[dict] = []
        try:
            with open(path, newline="", encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    months = {int(m) for m in (row.get("months") or "").split("|") if m.strip()}
                    rows.append({
                        "scope": row.get("scope"),
                        "scope_value": row.get("scope_value"),
                        "risk": row.get("risk"),
                        "label": RISK_LABELS.get(row.get("risk"), row.get("risk")),
                        "months": months,
                        "severity": row.get("severity") or "medium",
                        "note": row.get("note"),
                        "source": row.get("source"),
                    })
        except OSError:
            rows = []
        _risk_cache = rows
        return rows


def risks_for(city_code: str, months: set[int]) -> list[dict]:
    """Curated risks that overlap the months this trip touches.

    City rows win over country rows for the same risk: 沖繩的颱風季 is a
    stronger statement than 日本的颱風季 and should not be listed twice.
    """
    city = cities.get(city_code) if city_code else None
    country = (city or {}).get("country")
    hits: dict[str, dict] = {}
    for row in _load_risks():
        if not (row["months"] & months):
            continue
        if row["scope"] == "city" and row["scope_value"] != city_code:
            continue
        if row["scope"] == "country" and row["scope_value"] != country:
            continue
        if row["scope"] == "region" and row["scope_value"] != (city or {}).get("region"):
            continue
        existing = hits.get(row["risk"])
        if existing and existing["scope"] == "city":
            continue
        hits[row["risk"]] = row
    ordered = sorted(hits.values(),
                     key=lambda r: SEVERITY_RANK.get(r["severity"], 1), reverse=True)
    return [{k: v for k, v in row.items() if k != "months"} for row in ordered]


# ---------- observed normals ----------

def _is_test_mode() -> bool:
    return (os.environ.get("FLIGHTCLAW_TEST_MODE") or "").strip() == "1"


def _fetch_daily(lat: float, lon: float) -> dict | None:
    if _is_test_mode():
        return None
    end = date.today().replace(month=12, day=31) - timedelta(days=365)
    end = date(end.year, 12, 31)
    start = date(end.year - NORMAL_YEARS + 1, 1, 1)
    query = urllib.parse.urlencode({
        "latitude": f"{lat:.4f}",
        "longitude": f"{lon:.4f}",
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum",
        "timezone": "auto",
        # Pinned rather than left on the default. Open-Meteo's automatic
        # pick prefers ERA5-Land, whose 9 km land-only grid runs cold in
        # big coastal cities — it gave Tokyo a January mean low of 0.0°C
        # against the JMA's 1.2°C, which is the difference between "chilly"
        # and "it freezes". Plain ERA5 came within 0.3°C on the same check.
        "models": "era5",
    })
    try:
        with urllib.request.urlopen(f"{ARCHIVE_URL}?{query}", timeout=45) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None


def _aggregate(payload: dict) -> list[dict]:
    daily = payload.get("daily") or {}
    dates = daily.get("time") or []
    highs = daily.get("temperature_2m_max") or []
    lows = daily.get("temperature_2m_min") or []
    rain = daily.get("precipitation_sum") or []

    buckets: dict[int, dict] = {m: {"high": [], "low": [], "mm": [], "rain": 0,
                                    "freeze": 0, "days": 0, "years": set()}
                                for m in range(1, 13)}
    for index, day in enumerate(dates):
        try:
            month = int(day[5:7])
            year = int(day[:4])
        except (TypeError, ValueError, IndexError):
            continue
        bucket = buckets[month]
        bucket["days"] += 1
        bucket["years"].add(year)
        high = highs[index] if index < len(highs) else None
        low = lows[index] if index < len(lows) else None
        mm = rain[index] if index < len(rain) else None
        if high is not None:
            bucket["high"].append(high)
        if low is not None:
            bucket["low"].append(low)
            if low <= 0:
                bucket["freeze"] += 1
        if mm is not None:
            bucket["mm"].append(mm)
            if mm >= RAIN_DAY_MM:
                bucket["rain"] += 1

    out = []
    for month, bucket in buckets.items():
        years = max(len(bucket["years"]), 1)
        if not bucket["days"]:
            continue
        out.append({
            "month": month,
            "temp_max": round(sum(bucket["high"]) / len(bucket["high"]), 1) if bucket["high"] else None,
            "temp_min": round(sum(bucket["low"]) / len(bucket["low"]), 1) if bucket["low"] else None,
            "temp_mean": round(
                (sum(bucket["high"]) / len(bucket["high"]) + sum(bucket["low"]) / len(bucket["low"])) / 2, 1
            ) if bucket["high"] and bucket["low"] else None,
            # Per month, not per decade — the number people expect to read.
            "precip_mm": round(sum(bucket["mm"]) / years, 1) if bucket["mm"] else None,
            "rain_days": round(bucket["rain"] / years, 1),
            "freeze_days": round(bucket["freeze"] / years, 1),
            "sample_years": years,
        })
    return out


def normals(city_code: str) -> list[dict]:
    """The 12 cached monthly rows for this city; empty list when never fetched."""
    code = (city_code or "").upper()
    with get_session() as session:
        rows = (
            session.query(ClimateNormal)
            .filter(ClimateNormal.city_code == code)
            .order_by(ClimateNormal.month)
            .all()
        )
        return [
            {
                "month": row.month, "temp_max": row.temp_max, "temp_min": row.temp_min,
                "temp_mean": row.temp_mean, "precip_mm": row.precip_mm,
                "rain_days": row.rain_days, "freeze_days": row.freeze_days,
                "sample_years": row.sample_years, "source": row.source,
                "fetched_at": row.fetched_at.isoformat() if row.fetched_at else None,
            }
            for row in rows
        ]


def ensure(city_code: str, force: bool = False) -> dict:
    """Fetch and cache this city's normals if they are missing.

    Returns a status dict rather than raising: a trip page must still render
    when the archive is unreachable, with the climate section honestly blank.
    """
    code = (city_code or "").upper()
    if not force and normals(code):
        return {"ok": True, "cached": True, "city_code": code}
    coords = cities.coords_of(code)
    if not coords:
        return {"ok": False, "cached": False, "city_code": code,
                "error": "這個城市沒有座標，無法查歷史氣候"}
    payload = _fetch_daily(coords[0], coords[1])
    if not payload:
        return {"ok": False, "cached": False, "city_code": code,
                "error": "氣候資料來源目前連不上，稍後再試"}
    rows = _aggregate(payload)
    if not rows:
        return {"ok": False, "cached": False, "city_code": code,
                "error": "來源回了空資料"}
    now = datetime.now(timezone.utc)
    with get_session() as session:
        session.query(ClimateNormal).filter(ClimateNormal.city_code == code).delete()
        for row in rows:
            session.add(ClimateNormal(city_code=code, source=SOURCE, fetched_at=now, **row))
        session.commit()
    return {"ok": True, "cached": False, "city_code": code, "months": len(rows)}


# ---------- sunset ----------

def sunset_local(lat: float, lon: float, day: date, tz_offset_hours: float) -> str | None:
    """Local wall-clock sunset, NOAA's algorithm, to the minute.

    Approximate by construction (it ignores refraction beyond the standard
    -0.833° and elevation), which is fine for the question being asked:
    「幾點天黑」 does not need seconds. Returns None inside the polar day/night,
    where the sun genuinely does not set — a real answer, not a failure.
    """
    day_of_year = day.timetuple().tm_yday
    gamma = 2 * math.pi / 365 * (day_of_year - 1 + 0.5)
    eqtime = 229.18 * (
        0.000075 + 0.001868 * math.cos(gamma) - 0.032077 * math.sin(gamma)
        - 0.014615 * math.cos(2 * gamma) - 0.040849 * math.sin(2 * gamma)
    )
    decl = (
        0.006918 - 0.399912 * math.cos(gamma) + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2 * gamma) + 0.000907 * math.sin(2 * gamma)
        - 0.002697 * math.cos(3 * gamma) + 0.00148 * math.sin(3 * gamma)
    )
    lat_rad = math.radians(lat)
    cos_ha = (
        math.cos(math.radians(90.833)) / (math.cos(lat_rad) * math.cos(decl))
        - math.tan(lat_rad) * math.tan(decl)
    )
    if cos_ha < -1 or cos_ha > 1:
        return None
    ha = math.degrees(math.acos(cos_ha))
    minutes_utc = 720 + 4 * (ha - lon) - eqtime
    minutes_local = minutes_utc + tz_offset_hours * 60
    minutes_local %= 1440
    return f"{int(minutes_local // 60):02d}:{int(minutes_local % 60):02d}"


def _tz_offset_hours(tz_name: str | None, when: date) -> float:
    if not tz_name:
        return 0.0
    try:
        from zoneinfo import ZoneInfo

        stamp = datetime(when.year, when.month, when.day, 12, tzinfo=ZoneInfo(tz_name))
        return stamp.utcoffset().total_seconds() / 3600
    except Exception:
        return 0.0


# ---------- the thing callers actually want ----------

def _months_between(start: str, end: str) -> tuple[set[int], int]:
    try:
        first = date.fromisoformat(start)
        last = date.fromisoformat(end)
    except (TypeError, ValueError):
        return set(), 0
    if last < first:
        first, last = last, first
    months, cursor, nights = set(), first, (last - first).days
    while cursor <= last:
        months.add(cursor.month)
        cursor += timedelta(days=1)
    return months, max(nights, 1)


def outlook(city_code: str, start: str, end: str, fetch: bool = False) -> dict:
    """One trip's climate picture: temperature, rain, daylight, named risks.

    `fetch=False` by default so rendering a page never blocks on the network.
    The trip drawer asks for it without fetching and shows 「尚無氣候資料」 with
    a button; the button calls again with fetch=True.
    """
    code = (city_code or "").upper()
    months, nights = _months_between(start, end)
    if not months:
        return {"available": False, "reason": "日期無效"}

    if fetch:
        ensure(code)
    rows = {row["month"]: row for row in normals(code)}
    relevant = [rows[m] for m in sorted(months) if m in rows]

    city = cities.get(code) or {}
    result = {
        "city_code": code,
        "city_name": city.get("name"),
        "start": start,
        "end": end,
        "nights": nights,
        "months": sorted(months),
        "risks": risks_for(code, months),
        "available": bool(relevant),
    }

    if relevant:
        highs = [r["temp_max"] for r in relevant if r["temp_max"] is not None]
        lows = [r["temp_min"] for r in relevant if r["temp_min"] is not None]
        rain_ratio = [
            r["rain_days"] / _days_in_month(r["month"])
            for r in relevant if r["rain_days"] is not None
        ]
        result.update({
            "temp_max": round(sum(highs) / len(highs), 1) if highs else None,
            "temp_min": round(sum(lows) / len(lows), 1) if lows else None,
            "rain_day_pct": round(sum(rain_ratio) / len(rain_ratio) * 100) if rain_ratio else None,
            # Expected rainy days *on this trip*, which is the form the number
            # is actually used in: 「五天裡大概三天有雨」.
            "expected_rain_days": round(sum(rain_ratio) / len(rain_ratio) * nights, 1)
            if rain_ratio else None,
            "freeze_days_pct": round(
                sum(r["freeze_days"] / _days_in_month(r["month"]) for r in relevant)
                / len(relevant) * 100
            ) if relevant else None,
            "sample_years": min(r["sample_years"] for r in relevant),
            "source": relevant[0].get("source") or SOURCE,
            # Reanalysis is a ~25 km grid average, so a dense city centre runs
            # warmer than its cell — Tokyo's own station reads about 1°C above
            # this. Said out loud rather than silently corrected, because the
            # size of that gap depends on the city and this module cannot know it.
            "caveat": "格點重分析資料，市中心實際體感通常再暖 1–2°C。",
            "monthly": relevant,
        })
    else:
        result["reason"] = "尚未抓過這個城市的歷史氣候"

    coords = cities.coords_of(code)
    if coords:
        try:
            midpoint = date.fromisoformat(start) + timedelta(
                days=(date.fromisoformat(end) - date.fromisoformat(start)).days // 2
            )
        except (TypeError, ValueError):
            midpoint = None
        if midpoint:
            offset = _tz_offset_hours(cities.tz_of(code), midpoint)
            result["sunset"] = sunset_local(coords[0], coords[1], midpoint, offset)
            result["sunset_date"] = midpoint.isoformat()
    result["summary"] = _summarize(result)
    return result


def _days_in_month(month: int) -> int:
    return [31, 28.25, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1]


def _summarize(data: dict) -> str:
    """One sentence, built only from what was actually measured."""
    if not data.get("available"):
        risks = data.get("risks") or []
        if risks:
            return "、".join(r["label"] for r in risks[:2]) + "（尚無氣溫與降雨統計）"
        return "尚無氣候資料。"
    parts = []
    if data.get("temp_max") is not None and data.get("temp_min") is not None:
        parts.append(f"平均 {data['temp_min']:.0f}–{data['temp_max']:.0f}°C")
    pct = data.get("rain_day_pct")
    if pct is not None:
        expected = data.get("expected_rain_days")
        if expected is not None and data.get("nights"):
            parts.append(f"歷史降雨日約 {pct}%（{data['nights']} 天裡約 {expected:.0f} 天）")
        else:
            parts.append(f"歷史降雨日約 {pct}%")
    if data.get("sunset"):
        parts.append(f"日落約 {data['sunset']}")
    risks = data.get("risks") or []
    if risks:
        parts.append("、".join(r["label"] for r in risks[:2]))
    return "，".join(parts) + f"（{data.get('sample_years', 0)} 年統計）。"


# ---------- 16-day forecast (Open-Meteo Forecast API) ----------

def _fetch_forecast(lat: float, lon: float, forecast_days: int = 16) -> dict | None:
    if _is_test_mode():
        return None
    days = min(max(int(forecast_days or 16), 1), 16)
    query = urllib.parse.urlencode({
        "latitude": f"{float(lat):.4f}",
        "longitude": f"{float(lon):.4f}",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,precipitation_probability_max,weathercode",
        "forecast_days": str(days),
        "timezone": "auto",
    })
    try:
        with urllib.request.urlopen(f"{FORECAST_URL}?{query}", timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None


def _is_heavy_rain_day(precip_mm: float | None, precip_prob: float | None,
                       weathercode: int | None) -> bool:
    if precip_mm is not None and precip_mm >= HEAVY_RAIN_MM:
        return True
    if precip_mm is not None and precip_mm >= HEAVY_RAIN_PROB_MM and (precip_prob or 0) >= 70:
        return True
    if weathercode is not None and int(weathercode) in HEAVY_RAIN_CODES and (precip_mm is None or precip_mm >= 5.0):
        return True
    return False


def forecast_16d(lat: float | str, lon: float | None = None, *,
                 start_date: str | None = None, end_date: str | None = None,
                 forecast_days: int = 16) -> dict:
    """Open-Meteo 16-day daily forecast for a coordinate (or city code).

    Fail-closed under FLIGHTCLAW_TEST_MODE=1 unless `_fetch_forecast` is mocked.
    """
    if isinstance(lat, str) and lon is None:
        coords = cities.coords_of(lat.upper())
        if not coords:
            return {
                "available": False, "source": FORECAST_SOURCE,
                "reason": "找不到城市座標", "days": [],
                "rainy_days": [], "heavy_rain_days": [],
            }
        lat_val, lon_val = coords
    else:
        if lat is None or lon is None:
            return {
                "available": False, "source": FORECAST_SOURCE,
                "reason": "缺少座標", "days": [],
                "rainy_days": [], "heavy_rain_days": [],
            }
        lat_val, lon_val = float(lat), float(lon)

    payload = _fetch_forecast(lat_val, lon_val, forecast_days=forecast_days)
    if not payload or not isinstance(payload, dict):
        return {
            "available": False, "source": FORECAST_SOURCE,
            "lat": lat_val, "lon": lon_val,
            "reason": "預報資料無法取得（離線或測試模式停用外部連線）",
            "days": [], "rainy_days": [], "heavy_rain_days": [],
        }

    daily = payload.get("daily") or {}
    dates = daily.get("time") or []
    highs = daily.get("temperature_2m_max") or []
    lows = daily.get("temperature_2m_min") or []
    precips = daily.get("precipitation_sum") or []
    probs = daily.get("precipitation_probability_max") or []
    codes = daily.get("weathercode") or []

    days_out: list[dict] = []
    for idx, day_str in enumerate(dates):
        if not isinstance(day_str, str):
            continue
        if start_date and day_str < start_date:
            continue
        if end_date and day_str > end_date:
            continue
        t_max = highs[idx] if idx < len(highs) else None
        t_min = lows[idx] if idx < len(lows) else None
        p_mm = precips[idx] if idx < len(precips) else None
        p_prob = probs[idx] if idx < len(probs) else None
        wcode = codes[idx] if idx < len(codes) else None
        is_rainy = bool((p_mm is not None and p_mm >= RAIN_DAY_MM)
                        or (p_prob is not None and p_prob >= 60))
        is_heavy = _is_heavy_rain_day(p_mm, p_prob, wcode)
        days_out.append({
            "date": day_str,
            "temp_max": float(t_max) if t_max is not None else None,
            "temp_min": float(t_min) if t_min is not None else None,
            "precip_mm": float(p_mm) if p_mm is not None else None,
            "precip_prob": float(p_prob) if p_prob is not None else None,
            "weathercode": int(wcode) if wcode is not None else None,
            "is_rainy": is_rainy,
            "is_heavy_rain": is_heavy,
        })

    rainy = [d for d in days_out if d["is_rainy"]]
    heavy = [d for d in days_out if d["is_heavy_rain"]]
    max_precip = max((d["precip_mm"] for d in days_out if d["precip_mm"] is not None), default=0.0)
    t_mins = [d["temp_min"] for d in days_out if d["temp_min"] is not None]
    t_maxs = [d["temp_max"] for d in days_out if d["temp_max"] is not None]

    if not days_out:
        summary = "預報區間內尚無逐日資料。"
    elif heavy:
        summary = f"未來預報 {len(days_out)} 天內有 {len(heavy)} 天豪雨／強降雨（最高約 {max_precip:.0f} mm）。"
    elif rainy:
        summary = f"未來預報 {len(days_out)} 天內有 {len(rainy)} 天可能降雨。"
    else:
        summary = f"未來預報 {len(days_out)} 天大致穩定，無明顯強降雨。"

    return {
        "available": bool(days_out),
        "source": FORECAST_SOURCE,
        "lat": lat_val,
        "lon": lon_val,
        "start_date": start_date,
        "end_date": end_date,
        "days": days_out,
        "rainy_days": rainy,
        "heavy_rain_days": heavy,
        "temp_min": min(t_mins) if t_mins else None,
        "temp_max": max(t_maxs) if t_maxs else None,
        "max_precip_mm": round(max_precip, 1) if days_out else None,
        "summary": summary,
    }
