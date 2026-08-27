"""Price analysis and buy/wait recommendation logic for tracked flights.

A bare "BUY NOW · 72" is unactionable: you cannot tell whether it rests on
three observations or three hundred, whether the fare is genuinely low or just
lower than yesterday, or how much room is left below. So alongside the score
this module returns the evidence — how many observations, over what window,
where today sits in the ranking, the recent median, the all-time low — and a
one-sentence summary in the same terms a person would use:

    現價 NT$8,420，低於近 30 日中位數 14%，是 21 次觀測中的第 2 低價；
    距出發還有 38 天。

The score itself is unchanged, so existing thresholds and alerts behave exactly
as before.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from statistics import mean, median


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def build_price_advice(
    depart_date_str: str,
    target_price: float | None,
    history_entries,
    now: datetime | None = None,
) -> dict:
    """Build recommendation payload from flight history rows."""
    now = _as_utc(now or datetime.now(timezone.utc))
    depart_dt = datetime.strptime(depart_date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    days_to_departure = max((depart_dt.date() - now.date()).days, 0)

    points = [
        {"timestamp": _as_utc(h.timestamp), "price": h.best_price}
        for h in history_entries
        if h.best_price is not None and h.best_price > 0
    ]
    points.sort(key=lambda p: p["timestamp"])

    if not points:
        return {
            "action": "WAIT",
            "score": 0,
            "confidence": "LOW",
            "days_to_departure": days_to_departure,
            "stats": {
                "samples": 0,
                "current": None,
                "min": None,
                "max": None,
                "avg": None,
                "near_low_pct": None,
            },
            "reasons": ["尚無有效價格記錄。"],
            "evidence": _empty_evidence(days_to_departure),
            "summary": "尚無價格記錄，需要至少一次成功掃描才能判斷。",
            "caveat": _CAVEAT,
        }

    prices = [p["price"] for p in points]
    current = prices[-1]
    low = min(prices)
    high = max(prices)
    avg = round(mean(prices), 2)
    near_low_pct = round(((current - low) / low) * 100, 2) if low > 0 else None

    score = 0
    reasons = []

    if near_low_pct is not None:
        if near_low_pct <= 2:
            score += 30
            reasons.append("目前價格距離歷史低點 2% 內。")
        elif near_low_pct <= 5:
            score += 20
            reasons.append("目前價格距離歷史低點 5% 內。")
        elif near_low_pct <= 10:
            score += 10
            reasons.append("目前價格接近歷史低點。")

    if len(prices) >= 6:
        recent_avg = mean(prices[-3:])
        prior_avg = mean(prices[-6:-3])
        if prior_avg > 0:
            trend_pct = ((recent_avg - prior_avg) / prior_avg) * 100
            if trend_pct <= -3:
                score += 20
                reasons.append("近期價格呈現明顯下行（超過 3%）。")
            elif trend_pct >= 3:
                score -= 10
                reasons.append("近期價格呈現明顯上行（超過 3%）。")
    elif len(prices) >= 2 and prices[-1] < prices[-2]:
        score += 8
        reasons.append("最新一次價格低於前一次。")

    if target_price is not None and target_price > 0:
        if current <= target_price:
            score += 25
            reasons.append("已達到你的目標價格。")
        else:
            gap_pct = ((current - target_price) / target_price) * 100
            if gap_pct <= 5:
                score += 10
                reasons.append("目前價格距離目標價僅高約 5% 內。")

    if days_to_departure <= 14:
        if near_low_pct is not None and near_low_pct <= 8:
            score += 15
            reasons.append("出發日 14 天內，且價格接近低點。")
        else:
            score += 5
            reasons.append("出發日 14 天內，建議避免再拖延。")
    elif days_to_departure <= 30 and near_low_pct is not None and near_low_pct <= 5:
        score += 10
        reasons.append("出發日 30 天內，且價格接近低點。")

    score = max(0, min(100, int(round(score))))

    if score >= 65:
        action = "BUY_NOW"
    elif score >= 45:
        action = "WATCH"
    else:
        action = "WAIT"

    sample_count = len(prices)
    if sample_count >= 10:
        confidence = "HIGH"
    elif sample_count >= 4:
        confidence = "MEDIUM"
    else:
        confidence = "LOW"

    evidence = _build_evidence(points, prices, current, low, high, now, days_to_departure)

    return {
        "action": action,
        "score": score,
        "confidence": confidence,
        "days_to_departure": days_to_departure,
        "stats": {
            "samples": sample_count,
            "current": round(current, 2),
            "min": round(low, 2),
            "max": round(high, 2),
            "avg": avg,
            "near_low_pct": near_low_pct,
        },
        "reasons": reasons[:4],
        "evidence": evidence,
        "summary": _summarize(evidence, confidence),
        "caveat": _CAVEAT,
    }


# ---------- evidence ----------

# Recent-window comparisons use 30 days: long enough to cover a couple of fare
# reload cycles, short enough that a price from before a schedule change does
# not drag the median around.
RECENT_WINDOW_DAYS = 30

_CAVEAT = "票價隨時可能變動，此判斷只根據已觀測到的價格，不保證未來走勢。"


def _empty_evidence(days_to_departure: int) -> dict:
    return {
        "samples": 0,
        "observed_days": 0,
        "first_observed_at": None,
        "last_observed_at": None,
        "current": None,
        "all_time_low": None,
        "recent_median": None,
        "vs_recent_median_pct": None,
        "rank": None,
        "rank_total": 0,
        "percentile": None,
        "days_to_departure": days_to_departure,
        "is_new_low": False,
    }


def _build_evidence(points, prices, current, low, high, now, days_to_departure) -> dict:
    """The numbers behind the verdict, so the verdict can be checked."""
    first_ts = points[0]["timestamp"]
    last_ts = points[-1]["timestamp"]
    observed_days = max((last_ts.date() - first_ts.date()).days, 0)

    cutoff = now - timedelta(days=RECENT_WINDOW_DAYS)
    recent = [p["price"] for p in points if p["timestamp"] >= cutoff]
    recent_median = round(median(recent), 2) if recent else None
    vs_median = None
    if recent_median and recent_median > 0:
        vs_median = round(((current - recent_median) / recent_median) * 100, 1)

    # Rank counts strictly-cheaper observations, so ties share a rank and the
    # current price is never reported as beaten by an identical one.
    cheaper = sum(1 for price in prices if price < current)
    rank = cheaper + 1
    total = len(prices)
    percentile = round(cheaper / total * 100, 1) if total else None

    return {
        "samples": total,
        "observed_days": observed_days,
        "first_observed_at": first_ts.isoformat(),
        "last_observed_at": last_ts.isoformat(),
        "current": round(current, 2),
        "all_time_low": round(low, 2),
        "all_time_high": round(high, 2),
        "recent_median": recent_median,
        "recent_samples": len(recent),
        "vs_recent_median_pct": vs_median,
        "rank": rank,
        "rank_total": total,
        "percentile": percentile,
        "days_to_departure": days_to_departure,
        "is_new_low": current <= low,
    }


_CONFIDENCE_LABELS = {
    "HIGH": "資料充足",
    "MEDIUM": "資料尚可",
    "LOW": "資料偏少，僅供參考",
}


def confidence_label(confidence: str) -> str:
    return _CONFIDENCE_LABELS.get(confidence, confidence)


def _summarize(evidence: dict, confidence: str) -> str:
    """One sentence a person can act on, built only from observed numbers."""
    current = evidence.get("current")
    if current is None:
        return "尚無價格記錄。"

    parts = [f"現價 NT${current:,.0f}"]

    vs_median = evidence.get("vs_recent_median_pct")
    if vs_median is not None:
        window = evidence.get("recent_samples", 0)
        if vs_median <= -1:
            parts.append(f"低於近 {RECENT_WINDOW_DAYS} 日中位數 {abs(vs_median):.0f}%（{window} 筆）")
        elif vs_median >= 1:
            parts.append(f"高於近 {RECENT_WINDOW_DAYS} 日中位數 {vs_median:.0f}%（{window} 筆）")
        else:
            parts.append(f"與近 {RECENT_WINDOW_DAYS} 日中位數持平")

    total = evidence.get("rank_total") or 0
    if total:
        if evidence.get("is_new_low"):
            parts.append(f"是 {total} 次觀測以來的最低價")
        else:
            parts.append(f"是 {total} 次觀測中的第 {evidence['rank']} 低價")

    days = evidence.get("days_to_departure")
    if days is not None:
        parts.append(f"距出發還有 {days} 天" if days > 0 else "今天就是出發日")

    sentence = "，".join(parts) + "。"
    if confidence == "LOW":
        sentence += f"（{confidence_label(confidence)}）"
    return sentence
