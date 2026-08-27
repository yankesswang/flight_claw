"""On-the-ground cost reference: what a day costs, and what the paperwork costs.

The whole point of this module is the word **estimate**, carried as data rather
than as a disclaimer at the bottom of the page. A fare is observed — a real
number a real vendor quoted. 「大阪一天吃三餐大概多少」 is not, and mixing the
two into one confident total is how a budgeting feature quietly becomes a lie.

So every figure that comes out of here is a *range* with a `confidence`, and
`trip_cost.py` keeps that provenance all the way to the UI: the flight line
says NT$8,420, the food line says 約 NT$500–1,400／天（估算）, and the total
says both — a firm floor and an honest spread.

Sources:
  data/city_costs.csv   — built by scripts/build_cost_data.py (edit that, not this)
  data/visa_rules.csv   — 中華民國護照持有人的簽證要求，每列附出處
"""

from __future__ import annotations

import csv
import os
import threading

try:
    from . import cities
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import cities

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
COSTS_CSV = os.path.join(DATA_DIR, "city_costs.csv")
VISA_CSV = os.path.join(DATA_DIR, "visa_rules.csv")

_lock = threading.Lock()
_cache: dict | None = None

# How much wider to draw the band for a city whose numbers were derived from a
# neighbouring country rather than from that city. Not cosmetic: it is the
# difference between 「NT$300–1,000」 and 「NT$220–1,300」, and the second one is
# the one that does not get quoted back at you when the trip costs more.
CONFIDENCE_SPREAD = {"high": 1.0, "medium": 1.15, "low": 1.35}

CONFIDENCE_LABEL = {
    "high": "資料密集，估算較穩",
    "medium": "有公開物價參考",
    "low": "由鄰近國家推得，區間放寬",
}

# What each requirement means in one line, so the pre-booking check can say
# something useful without the caller re-deriving it.
VISA_KIND_LABEL = {
    "home": "本國",
    "visa_free": "免簽",
    "schengen": "申根免簽",
    "voa": "落地簽",
    "evisa": "電子簽（需事先申請）",
    "eta": "電子旅行授權（需事先申請）",
    "esta": "ESTA（需事先申請）",
    "nzeta": "NZeTA（需事先申請）",
    "visa": "須事先辦簽證",
}

# Requirements you cannot fix at the airport. The pre-booking check treats
# these as blocking rather than informational.
ADVANCE_REQUIRED = {"evisa", "eta", "esta", "nzeta", "visa"}


def _num(value, default=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _load() -> dict:
    global _cache
    with _lock:
        if _cache is not None:
            return _cache
        cost_rows: dict[str, dict] = {}
        try:
            with open(COSTS_CSV, newline="", encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    cost_rows[row["city_code"]] = {
                        "city_code": row["city_code"],
                        "country": row.get("country") or None,
                        "food_low": _num(row.get("food_low"), 0),
                        "food_high": _num(row.get("food_high"), 0),
                        "transport": _num(row.get("transport"), 0),
                        "activity": _num(row.get("activity"), 0),
                        "transfer": _num(row.get("transfer"), 0),
                        "transfer_label": row.get("transfer_label") or None,
                        "transfer_min": int(_num(row.get("transfer_min"), 0) or 0),
                        "stay_p25": _num(row.get("stay_p25")),
                        "stay_p50": _num(row.get("stay_p50")),
                        "stay_p75": _num(row.get("stay_p75")),
                        "confidence": row.get("confidence") or "low",
                        "updated_on": row.get("updated_on") or None,
                    }
        except OSError:
            pass

        visas: dict[str, dict] = {}
        try:
            with open(VISA_CSV, newline="", encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    visas[row["country"]] = {
                        "country": row["country"],
                        "requirement": row.get("requirement") or "unknown",
                        "label": VISA_KIND_LABEL.get(row.get("requirement"), "需自行確認"),
                        "cost_twd": _num(row.get("cost_twd"), 0),
                        "max_stay_days": int(_num(row.get("max_stay_days"), 0) or 0),
                        "apply_days_before": int(_num(row.get("apply_days_before"), 0) or 0),
                        "advance_required": row.get("requirement") in ADVANCE_REQUIRED,
                        "note": row.get("note") or None,
                        "source": row.get("source") or None,
                    }
        except OSError:
            pass

        _cache = {"costs": cost_rows, "visas": visas}
        return _cache


def refresh() -> None:
    global _cache
    with _lock:
        _cache = None


def city_profile(city_code: str) -> dict | None:
    """Daily-spend and transfer figures for one city, or None when unknown.

    None is a real answer and callers must render it as 「尚無當地花費資料」.
    Substituting a regional average here would make the gap invisible, and the
    gap is exactly what tells you how much to trust the total.
    """
    return _load()["costs"].get((city_code or "").upper())


def for_airport(airport_code: str) -> dict | None:
    """Same, addressed by the airport a flight actually lands at."""
    city = cities.for_airport((airport_code or "").upper())
    return city_profile(city) if city else None


def daily_band(profile: dict, style: str = "standard") -> tuple[float, float]:
    """Per-person per-day spend as (low, high) TWD, widened by confidence.

    Three styles rather than one number because the same city costs very
    different amounts depending on how you travel, and the app has no business
    deciding that for you:

      saver     便利商店與食堂，走路與大眾運輸
      standard  一天一頓坐下來吃，該搭計程車就搭
      comfort   餐廳為主，門票不手軟
    """
    low, high = profile["food_low"], profile["food_high"]
    if style == "saver":
        food = (low, low + (high - low) * 0.35)
        extras = profile["transport"] * 0.7 + profile["activity"] * 0.6
    elif style == "comfort":
        food = (low + (high - low) * 0.6, high * 1.35)
        extras = profile["transport"] * 1.4 + profile["activity"] * 1.8
    else:
        food = (low + (high - low) * 0.25, high * 0.9)
        extras = profile["transport"] + profile["activity"]
    spread = CONFIDENCE_SPREAD.get(profile.get("confidence"), 1.35)
    centre_low, centre_high = food[0] + extras, food[1] + extras
    mid = (centre_low + centre_high) / 2
    return (
        round(mid - (mid - centre_low) * spread),
        round(mid + (centre_high - mid) * spread),
    )


def visa_for_country(country: str) -> dict | None:
    """Entry requirement for a ROC passport, or None when the country is unlisted."""
    return _load()["visas"].get(country or "")


def visa_for_airport(airport_code: str) -> dict | None:
    try:
        from . import airports
    except ImportError:
        import airports
    return visa_for_country(airports.country_of((airport_code or "").upper()) or "")


def known_cities() -> list[str]:
    return sorted(_load()["costs"])


def stay_estimate(city_code: str) -> dict | None:
    """The estimated nightly band for a 3★+ double, marked as an estimate.

    Deliberately *not* what a stay quote returns. `stay.py` serves observed
    prices with a provider name attached; this is the fallback that lets the
    trip total exist at all before any hotel has been looked up, and every
    caller is expected to label it 估算 rather than blend it in silently.
    """
    profile = city_profile(city_code)
    if not profile or profile.get("stay_p50") is None:
        return None
    spread = CONFIDENCE_SPREAD.get(profile.get("confidence"), 1.35)
    p50 = profile["stay_p50"]
    return {
        "p25": round(p50 - (p50 - profile["stay_p25"]) * spread),
        "p50": round(p50),
        "p75": round(p50 + (profile["stay_p75"] - p50) * spread),
        "basis": "estimated",
        "confidence": profile.get("confidence"),
        "confidence_label": CONFIDENCE_LABEL.get(profile.get("confidence")),
        "updated_on": profile.get("updated_on"),
        "note": "區域行情估算，非實際報價。查到真實房價後會被取代。",
    }
