"""What 「適合」 means, expressed so a person can disagree with it.

The user asked for suitable accommodation, not the cheapest — and suitability
is mostly location, then price *position*, then reputation. Three decisions
shape this module:

**Hard conditions never become score.** Occupancy, budget ceiling, must/avoid
and "must be refundable" are boolean and filter; folding them into a weighted
sum produces a highly-rated result that sleeps three people in a double.

**Absolute price is not a signal, position is.** NT$3,120 means nothing on its
own. NT$3,120 when the same area that week runs NT$3,900 at the median is the
whole message, which is why scoring takes the band as an argument and simply
declines to score price when there is no usable band.

**Unknown is not false.** Providers differ in what they report (see
providers.capabilities). An attribute nobody can verify does not silently
eliminate every candidate — it passes, and the result says it could not be
checked. A filter that returns an empty list without explaining is worse than
no filter, which is the same reasoning that made 今日機會's chips show counts.

The output is never a single number to the user. It is three specific,
arguable lines — 「難波站步行 4 分」, 「同區同級距的 P25」, 「8.6 分（3,412 則）」 —
because a bare 「92 分 非常適合您」 loses all its credibility the first time it
is wrong.
"""

from __future__ import annotations

import math

# Attributes this app can actually evaluate from provider data. Anything else a
# profile asks for is reported as unverifiable rather than silently ignored or
# silently enforced.
KNOWN_ATTRS = {"free_cancel", "breakfast"}

ATTR_LABELS = {
    "free_cancel": "免費取消",
    "breakfast": "含早餐",
}

# Rejections are summarised by condition, not by rendered sentence. Grouping on
# the text meant 「每晚 NT$5,200 超過上限 NT$4,500」 and 「每晚 NT$6,100 超過上限
# NT$4,500」 became two different buckets — or, once the price was stripped, a
# bucket labelled 「每晚」. The user needs to know *which condition* to relax.
CONDITION_LABELS = {
    "budget": "超過每晚預算",
    "stars": "星級不足",
    "rating": "評分不足",
    "missing": "缺少必要條件",
    "excluded": "命中排除條件",
    "area": "不在指定區域",
    "walk": "步行太遠",
}

WEIGHTS = {
    "price": 0.40,
    "location": 0.30,
    "rating": 0.20,
    "amenity": 0.10,
}


def _has(attr: str, prop: dict, quote: dict) -> bool | None:
    """Tri-state: True / False / None-for-unknown."""
    if attr == "free_cancel":
        if quote.get("free_cancel_until"):
            return True
        return quote.get("refundable")
    if attr == "breakfast":
        return quote.get("breakfast")
    return None


def hard_filter(prop: dict, quote: dict, spec: dict) -> dict:
    """Apply the boolean conditions. Returns {passed, reasons, codes, unverifiable}."""
    reasons: list[str] = []
    codes: list[str] = []
    unverifiable: list[str] = []

    def reject(code: str, text: str):
        codes.append(code)
        reasons.append(text)

    budget = (spec.get("budget_nightly") or {}).get("max")
    price = quote.get("price_twd") or quote.get("price")
    if budget and price and price > budget:
        reject("budget", f"每晚 NT${round(price):,} 超過上限 NT${round(budget):,}")

    min_stars = spec.get("min_stars")
    if min_stars and prop.get("stars") is not None and prop["stars"] < min_stars:
        reject("stars", f"{prop['stars']:g}★ 低於 {min_stars:g}★")

    min_rating = spec.get("min_rating")
    if min_rating and prop.get("rating") is not None and prop["rating"] < min_rating:
        reject("rating", f"評分 {prop['rating']} 低於 {min_rating}")

    for attr in spec.get("must") or []:
        if attr not in KNOWN_ATTRS:
            unverifiable.append(attr)
            continue
        value = _has(attr, prop, quote)
        if value is None:
            unverifiable.append(attr)
        elif not value:
            reject("missing", f"沒有{ATTR_LABELS.get(attr, attr)}")

    for attr in spec.get("avoid") or []:
        if attr not in KNOWN_ATTRS:
            unverifiable.append(attr)
            continue
        if _has(attr, prop, quote):
            reject("excluded", f"排除{ATTR_LABELS.get(attr, attr)}")

    location = spec.get("location") or {}
    areas = location.get("areas") or []
    if areas and prop.get("area_id") not in areas:
        reject("area", "不在指定區域")

    max_walk = location.get("max_walk_min")
    if max_walk and prop.get("walk_min") is not None and prop["walk_min"] > max_walk:
        reject("walk", f"步行 {prop['walk_min']} 分超過 {max_walk} 分")

    return {
        "passed": not reasons,
        "reasons": reasons,
        "codes": codes,
        "unverifiable": sorted(set(unverifiable)),
    }


def _price_component(quote: dict, band: dict | None) -> tuple[float | None, str | None]:
    """Where this price sits in the band. None when the band cannot support it."""
    price = quote.get("price_twd") or quote.get("price")
    if not price or not band or not band.get("usable"):
        return None, None
    p25, p50, p75 = band.get("p25"), band.get("p50"), band.get("p75")
    if p50 is None:
        return None, None
    if p25 is not None and price <= p25:
        return 1.0, f"同區同級距的 P25 以下（中位 NT${round(p50):,}）"
    if price <= p50:
        span = max(1.0, p50 - (p25 or p50 * 0.8))
        return 0.75 + 0.25 * (p50 - price) / span, f"低於中位 NT${round(p50):,}"
    if p75 is not None and price <= p75:
        span = max(1.0, p75 - p50)
        return 0.35 * (p75 - price) / span, f"高於中位 NT${round(p50):,}"
    return 0.0, f"落在同區最貴的四分之一（中位 NT${round(p50):,}）"


def _location_component(prop: dict, spec: dict) -> tuple[float | None, str | None]:
    walk = prop.get("walk_min")
    if walk is None:
        return None, None
    target = (spec.get("location") or {}).get("max_walk_min") or 12
    station = prop.get("hub_station") or prop.get("area_name") or "市中心"
    # Linear to twice the tolerance, then zero. Distinguishing 4 min from
    # 20 min is the decision this feeds; anything finer would be false
    # precision from straight-line coordinates.
    score = max(0.0, min(1.0, 1.0 - (walk - 2) / (target * 2)))
    return score, f"{station}步行約 {walk} 分"


def _rating_component(prop: dict) -> tuple[float | None, str | None]:
    rating = prop.get("rating")
    if rating is None:
        return None, None
    reviews = prop.get("review_count") or 0
    # 9.8 from three reviews is not better than 8.9 from two thousand, so the
    # score is discounted by how much evidence there is behind it.
    confidence = min(1.0, math.log10(1 + reviews) / math.log10(2001)) if reviews else 0.35
    detail = f"{rating} 分（{reviews:,} 則）" if reviews else f"{rating} 分（評論數不明）"
    return min(1.0, rating / 10) * (0.55 + 0.45 * confidence), detail


def _amenity_component(prop: dict, quote: dict, spec: dict) -> tuple[float | None, str | None]:
    wanted = [a for a in (spec.get("nice") or []) if a in KNOWN_ATTRS]
    if not wanted:
        return None, None
    hits = [a for a in wanted if _has(a, prop, quote)]
    if not hits:
        return 0.0, None
    return len(hits) / len(wanted), "、".join(ATTR_LABELS.get(a, a) for a in hits)


def score(prop: dict, quote: dict, band: dict | None, spec: dict) -> dict:
    """Rank one candidate and say why, in three arguable lines.

    Components that cannot be computed are dropped and the weights renormalise,
    rather than counting as zero — a provider that does not report ratings
    should not push every one of its hotels to the bottom of the list.
    """
    parts = {
        "price": _price_component(quote, band),
        "location": _location_component(prop, spec),
        "rating": _rating_component(prop),
        "amenity": _amenity_component(prop, quote, spec),
    }
    total_weight = sum(WEIGHTS[k] for k, (value, _) in parts.items() if value is not None)
    if total_weight <= 0:
        total = 0.0
    else:
        total = sum(WEIGHTS[k] * value for k, (value, _) in parts.items()
                    if value is not None) / total_weight

    reasons: list[str] = []
    location_detail = parts["location"][1]
    if location_detail:
        extras = []
        rating_detail = parts["rating"][1]
        if rating_detail:
            extras.append(rating_detail)
        if quote.get("free_cancel_until"):
            extras.append(f"免費取消到 {quote['free_cancel_until']}")
        elif quote.get("refundable"):
            extras.append("可免費取消（未給期限）")
        reasons.append(" ｜ ".join([location_detail, *extras]))
    price_detail = parts["price"][1]
    if price_detail:
        reasons.append(price_detail)
    amenity_detail = parts["amenity"][1]
    if amenity_detail:
        reasons.append(amenity_detail)

    return {
        "score": round(total, 4),
        "components": {k: (round(v, 4) if v is not None else None)
                       for k, (v, _) in parts.items()},
        "reasons": reasons,
        "priced_against_band": parts["price"][0] is not None,
    }


def rank(candidates: list[dict], band: dict | None, spec: dict,
         limit: int | None = None) -> dict:
    """Filter then order. Returns the survivors plus what was excluded and why.

    Rejections are returned rather than dropped so the UI can say 「12 間因為
    超過預算被排除」 — an empty result with no explanation reads as a broken
    search, and the user cannot tell which condition to relax.
    """
    kept: list[dict] = []
    rejected: list[dict] = []
    unverifiable: set[str] = set()

    for entry in candidates:
        prop, quote = entry["property"], entry["quote"]
        verdict = hard_filter(prop, quote, spec)
        unverifiable.update(verdict["unverifiable"])
        if not verdict["passed"]:
            rejected.append({"property": prop, "quote": quote,
                             "reasons": verdict["reasons"],
                             "codes": verdict["codes"]})
            continue
        scored = score(prop, quote, band, spec)
        kept.append({**entry, **scored})

    kept.sort(key=lambda item: (-item["score"],
                                item["quote"].get("price_twd") or item["quote"].get("price") or 0))
    if limit:
        kept = kept[:limit]
    return {
        "results": kept,
        "rejected_count": len(rejected),
        "rejected_reasons": _summarise(rejected),
        "unverifiable": sorted(unverifiable),
        "band_used": bool(band and band.get("usable")),
    }


def _summarise(rejected: list[dict]) -> list[dict]:
    """Count which *condition* excluded things, so the user knows what to relax."""
    counts: dict[str, int] = {}
    for entry in rejected:
        for code in entry.get("codes") or []:
            counts[code] = counts.get(code, 0) + 1
    return [{"code": code, "reason": CONDITION_LABELS.get(code, code), "count": count}
            for code, count in sorted(counts.items(), key=lambda kv: -kv[1])]
