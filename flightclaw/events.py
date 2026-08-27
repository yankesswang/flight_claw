"""What is happening at the destination on those dates, and what it does to prices.

This module exists to answer a question the price data poses but cannot answer:
**why is that week cheap, and why is that other week's hotel three times normal?**
A fare graph shows the shape; it never shows that the trough is Ramadan or that
the spike is Oktoberfest. Without the reason, a low price is indistinguishable
from a trap, and a high one from bad luck.

Three kinds of row, deliberately not merged:

  holiday   目的地自己的假日。Moves hotel prices and closes shops. 12/25 in
            London stops the Underground; that is not trivia, it is a reason
            not to land that day.
  festival  祭典、賽事、大型展覽。Same price effect, opposite sign for the
            traveller: it may be the reason to go.
  season    櫻花、紅葉、極光、雨季旺季。A window rather than an event.

`precision` is the honest half. Lunar and Islamic dates move every year and a
static table cannot pin them, so those rows carry `approx` and a range wide
enough to actually contain the event, and every renderer prefixes them with 約.
The alternative — printing a made-up exact date for 春節 — is the kind of error
someone books a flight on.

Data: data/city_events.csv. `scope` is city or country, so 日本的黃金週 is
stated once instead of on all 30 Japanese cities.
"""

from __future__ import annotations

import csv
import os
import threading
from datetime import date, timedelta

try:
    from . import cities
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import cities

DATA_CSV = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "data", "city_events.csv")

_lock = threading.Lock()
_cache: list[dict] | None = None

# What each impact does to the decision, in the order the UI should worry.
IMPACT = {
    "closed":     {"rank": 5, "label": "當地停擺", "tone": "warn",
                   "effect": "航班或市區服務可能中斷"},
    "stay_spike": {"rank": 4, "label": "住宿大漲", "tone": "warn",
                   "effect": "住宿常見 1.5–3 倍，且一房難求"},
    "avoid":      {"rank": 4, "label": "不建議此時", "tone": "warn",
                   "effect": "票價便宜是有原因的"},
    "stay_up":    {"rank": 3, "label": "住宿偏貴", "tone": "caution",
                   "effect": "住宿明顯高於平時"},
    "cost":       {"rank": 2, "label": "額外費用", "tone": "caution",
                   "effect": "當地另外收費"},
    "crowd":      {"rank": 2, "label": "人潮與管制", "tone": "caution",
                   "effect": "景點排隊與交通管制"},
    "draw":       {"rank": 1, "label": "值得為此去", "tone": "good",
                   "effect": "這是這段時間的理由"},
    "quiet":      {"rank": 1, "label": "當地淡季", "tone": "good",
                   "effect": "人少、住宿便宜，但部分店家休息"},
}

KIND_LABEL = {"holiday": "假日", "festival": "祭典／活動",
              "season": "季節", "sports": "賽事"}


def _load() -> list[dict]:
    global _cache
    with _lock:
        if _cache is not None:
            return _cache
        rows: list[dict] = []
        try:
            with open(DATA_CSV, newline="", encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    impact = IMPACT.get(row.get("impact") or "", IMPACT["crowd"])
                    rows.append({
                        "scope": row.get("scope"),
                        "scope_value": row.get("scope_value"),
                        "name": row.get("name"),
                        "kind": row.get("kind") or "festival",
                        "kind_label": KIND_LABEL.get(row.get("kind"), "活動"),
                        "start": row.get("start"),
                        "end": row.get("end"),
                        "precision": row.get("precision") or "approx",
                        "impact": row.get("impact"),
                        "impact_label": impact["label"],
                        "impact_effect": impact["effect"],
                        "tone": impact["tone"],
                        "rank": impact["rank"],
                        "note": row.get("note"),
                        "source": row.get("source"),
                    })
        except OSError:
            rows = []
        _cache = rows
        return rows


def refresh() -> None:
    global _cache
    with _lock:
        _cache = None


def _spans_for_year(row: dict, year: int) -> list[tuple[date, date]]:
    """Concrete (start, end) dates for one row in one year.

    An `MM-DD` pair recurs annually; a wrap across new year (12-28 → 01-04) is
    two spans, one at each end of the year, which is the only way a range like
    年末年始 can be tested against a January date at all.
    """
    start_raw, end_raw = row.get("start") or "", row.get("end") or ""
    try:
        if len(start_raw) == 10:  # explicit YYYY-MM-DD, a one-off
            return [(date.fromisoformat(start_raw), date.fromisoformat(end_raw or start_raw))]
        smonth, sday = int(start_raw[:2]), int(start_raw[3:5])
        emonth, eday = int(end_raw[:2]), int(end_raw[3:5])
    except (ValueError, IndexError):
        return []

    def _safe(y, m, d):
        try:
            return date(y, m, d)
        except ValueError:  # 02-29 in a common year
            return date(y, m, d - 1)

    if (emonth, eday) >= (smonth, sday):
        return [(_safe(year, smonth, sday), _safe(year, emonth, eday))]
    return [
        (_safe(year, smonth, sday), _safe(year + 1, emonth, eday)),
        (_safe(year - 1, smonth, sday), _safe(year, emonth, eday)),
    ]


def during(city_code: str, start: str, end: str) -> list[dict]:
    """Events overlapping [start, end] at this city, most consequential first."""
    try:
        first = date.fromisoformat(start)
        last = date.fromisoformat(end or start)
    except (TypeError, ValueError):
        return []
    if last < first:
        first, last = last, first

    code = (city_code or "").upper()
    city = cities.get(code) or {}
    country = city.get("country")
    years = {first.year, last.year}

    out = []
    for row in _load():
        if row["scope"] == "city" and row["scope_value"] != code:
            continue
        if row["scope"] == "country" and row["scope_value"] != country:
            continue
        for year in sorted(years):
            for span_start, span_end in _spans_for_year(row, year):
                if span_end < first or span_start > last:
                    continue
                overlap_start = max(span_start, first)
                overlap_end = min(span_end, last)
                out.append({
                    **{k: v for k, v in row.items() if k not in ("start", "end")},
                    "date_start": span_start.isoformat(),
                    "date_end": span_end.isoformat(),
                    "overlap_start": overlap_start.isoformat(),
                    "overlap_end": overlap_end.isoformat(),
                    "overlap_days": (overlap_end - overlap_start).days + 1,
                    "display": _display(row, span_start, span_end),
                })
                break  # one hit per row per year is enough
    seen, deduped = set(), []
    for item in sorted(out, key=lambda e: (-e["rank"], e["date_start"])):
        key = (item["name"], item["date_start"])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped


def _display(row: dict, span_start: date, span_end: date) -> str:
    prefix = "約 " if row["precision"] == "approx" else ""
    if span_start == span_end:
        return f"{prefix}{span_start.month}/{span_start.day}"
    return f"{prefix}{span_start.month}/{span_start.day}–{span_end.month}/{span_end.day}"


def pressure(city_code: str, start: str, end: str) -> dict:
    """How much these dates argue for or against themselves, as one verdict.

    Used by the calendar and the destination finder to explain an outlier
    before the user asks: a cheap week during Nyepi is not a bargain, and an
    expensive one during 紅葉 may still be the right week to buy.
    """
    items = during(city_code, start, end)
    if not items:
        return {"level": "none", "label": "沒有特別的當地活動", "events": [], "tone": "neutral"}
    top = items[0]
    warn = [e for e in items if e["tone"] == "warn"]
    good = [e for e in items if e["tone"] == "good"]
    if warn:
        names = "、".join(e["name"] for e in warn[:2])
        return {"level": top["impact"], "label": f"{names}（{top['impact_effect']}）",
                "tone": "warn", "events": items}
    if good and len(good) == len(items):
        names = "、".join(e["name"] for e in good[:2])
        return {"level": "draw", "label": f"{names}", "tone": "good", "events": items}
    names = "、".join(e["name"] for e in items[:2])
    return {"level": top["impact"], "label": names, "tone": "caution", "events": items}


def upcoming(city_code: str, days: int = 365, today: date | None = None) -> list[dict]:
    """The next year of events at one city — the destination page's calendar."""
    today = today or date.today()
    return during(city_code, today.isoformat(), (today + timedelta(days=days)).isoformat())


def cities_with_events() -> list[str]:
    return sorted({r["scope_value"] for r in _load() if r["scope"] == "city"})
