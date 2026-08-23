"""Price analysis and buy/wait recommendation logic for tracked flights."""

from __future__ import annotations

from datetime import datetime, timezone
from statistics import mean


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
    }
