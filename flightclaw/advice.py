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

try:
    from . import airlines
except ImportError:
    import airlines


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def build_price_advice(
    depart_date_str: str,
    target_price: float | None,
    history_entries,
    now: datetime | None = None,
    *,
    airline: str | None = None,
    tiered: bool = False,
    include_bag: bool = True,
    include_seat: bool = True,
    legs: dict | None = None,
) -> dict:
    """Build recommendation payload from flight history rows."""
    now = _as_utc(now or datetime.now(timezone.utc))
    depart_dt = datetime.strptime(depart_date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    days_to_departure = max((depart_dt.date() - now.date()).days, 0)

    points = [
        {
            "timestamp": _as_utc(h.timestamp),
            "price": h.best_price,
            "airline": getattr(h, "airline", None),
        }
        for h in history_entries
        if h.best_price is not None and h.best_price > 0
    ]
    points.sort(key=lambda p: p["timestamp"])

    if not points:
        out = {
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
        if tiered or airline or legs:
            out["tiered"] = None
            out["value"] = None
        return out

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

    result = {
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
    eff_airline = airline or points[-1].get("airline")
    if tiered or airline is not None or legs is not None:
        cutoff = now - timedelta(days=RECENT_WINDOW_DAYS)
        eff_tier = airlines.tier_of(eff_airline)
        prior_points = [p for p in points[:-1] if p["timestamp"] >= cutoff]
        if eff_airline:
            tier_prior = [
                p["price"] for p in prior_points
                if p.get("airline") and airlines.tier_of(p["airline"]) == eff_tier
            ]
        else:
            tier_prior = []
        baseline_pool = tier_prior if tier_prior else [p["price"] for p in prior_points]
        z_stats = modified_z_score(current, baseline_pool)
        thresh = tier_thresholds(eff_tier)
        tier_median = z_stats["median"]
        tier_disc_pct = (
            round((tier_median - current) / tier_median * 100, 1)
            if tier_median and tier_median > 0
            else None
        )
        is_good = bool(
            z_stats["samples"] >= 2
            and tier_disc_pct is not None
            and tier_disc_pct > 0
            and (
                tier_disc_pct >= thresh["min_discount_pct"]
                or (
                    z_stats["mad"] is not None
                    and z_stats["mad"] > 0
                    and z_stats["z_score"] is not None
                    and z_stats["z_score"] <= thresh["z_threshold"]
                )
            )
        )
        all_in = all_in_summary(
            current, eff_airline, include_bag=include_bag, include_seat=include_seat
        )
        result["tiered"] = {
            "tier": eff_tier,
            "tier_samples": z_stats["samples"],
            "tier_fallback_used": not bool(tier_prior),
            "tier_median_twd": tier_median,
            "mad_twd": z_stats["mad"],
            "modified_z": z_stats["z_score"],
            "discount_pct": tier_disc_pct,
            "thresholds": thresh,
            "is_good_deal": is_good,
            "all_in": all_in,
        }
        result["value"] = compute_value_score(
            current,
            eff_airline,
            legs=legs,
            baseline_twd=tier_median or evidence.get("recent_median"),
            include_bag=include_bag,
            include_seat=include_seat,
        )
    return result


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


# ---------- P0-2: Tiered Baselines, Modified Z-score & All-in Fair Price ----------

def modified_z_score(value: float, baseline_prices: list[float]) -> dict:
    """Compute 30-day median, MAD, and Modified Z-score:

    Z = 0.6745 * (x - M) / max(MAD, 1.0)
    """
    clean = [float(p) for p in baseline_prices if p is not None and p > 0]
    if not clean:
        return {"median": None, "mad": None, "z_score": None, "samples": 0}
    med = float(median(clean))
    mad = float(median([abs(p - med) for p in clean]))
    z = 0.6745 * (float(value) - med) / max(mad, 1.0)
    return {
        "median": round(med, 2),
        "mad": round(mad, 2),
        "z_score": round(z, 3),
        "samples": len(clean),
    }


def tier_thresholds(tier: str | None) -> dict:
    """Default discount % and Modified Z-score thresholds per airline tier."""
    norm = (tier or "any").strip()
    if norm == "FSC":
        return {"tier": "FSC", "min_discount_pct": 8.0, "z_threshold": -2.0}
    if norm == "LCC":
        return {"tier": "LCC", "min_discount_pct": 20.0, "z_threshold": -2.5}
    if norm == "hybrid":
        return {"tier": "hybrid", "min_discount_pct": 12.0, "z_threshold": -2.2}
    return {"tier": norm or "any", "min_discount_pct": 15.0, "z_threshold": -2.0}


def all_in_summary(
    base_twd: float,
    airline: str | None,
    *,
    include_bag: bool = True,
    include_seat: bool = True,
) -> dict:
    """All-in Fair Price breakdown: base + bag_fee_twd + seat_fee_twd."""
    addon = airlines.all_in_addon_twd(airline, include_bag=include_bag, include_seat=include_seat)
    base_rounded = round(float(base_twd))
    return {
        "base_twd": base_rounded,
        "bag_fee_twd": addon["bag_fee_twd"],
        "seat_fee_twd": addon["seat_fee_twd"],
        "addon_twd": addon["addon_twd"],
        "all_in_twd": base_rounded + addon["addon_twd"],
        "airline_tier": airlines.tier_of(airline),
        "brand_tier": airlines.brand_tier_of(airline),
    }


def compare_fsc_lcc_moat(
    fsc_base_twd: float,
    fsc_airline: str | None,
    lcc_base_twd: float,
    lcc_airline: str | None,
    *,
    threshold_twd: float = airlines.DEFAULT_FSC_MOAT_TWD,
    include_bag: bool = True,
    include_seat: bool = True,
) -> dict | None:
    """Compare all-in FSC vs LCC and emit moat recommendation if gap <= threshold."""
    fsc = all_in_summary(fsc_base_twd, fsc_airline, include_bag=include_bag, include_seat=include_seat)
    lcc = all_in_summary(lcc_base_twd, lcc_airline, include_bag=include_bag, include_seat=include_seat)
    rec = airlines.fsc_moat_recommendation(
        fsc["all_in_twd"], lcc["all_in_twd"], threshold_twd=threshold_twd
    )
    if not rec:
        return None
    rec["fsc_airline"] = fsc_airline
    rec["lcc_airline"] = lcc_airline
    rec["fsc_base_twd"] = fsc["base_twd"]
    rec["lcc_base_twd"] = lcc["base_twd"]
    return rec


# ---------- P1-3: Schedule Utility, Brand Tier & Composite Value Score ----------

_DAYLIGHT_START_H = 8.0
_DAYLIGHT_END_H = 22.0
_REDEYE_PENALTY_PTS = 15.0


def _parse_hhmm_hours(value: str | None) -> tuple[float | None, bool]:
    """Parse 'HH:MM' or ISO datetime into (fractional_hours, is_redeye_23_to_0559)."""
    if not value:
        return None, False
    text = str(value).strip()
    if "T" in text:
        text = text.split("T", 1)[1][:5]
    elif " " in text and ":" in text:
        text = text.split(" ")[-1][:5]
    parts = text.split(":")
    if len(parts) < 2:
        return None, False
    try:
        hour = int(parts[0])
        minute = int(parts[1][:2])
    except ValueError:
        return None, False
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None, False
    is_redeye = hour >= 23 or hour < 6
    return hour + minute / 60.0, is_redeye


def _extract_leg_times(legs: dict | None) -> dict:
    if not isinstance(legs, dict):
        return {}
    if any(k in legs for k in ("outbound_dep", "outbound_arr", "inbound_dep", "inbound_arr")):
        return {
            "outbound_dep": legs.get("outbound_dep"),
            "outbound_arr": legs.get("outbound_arr"),
            "inbound_dep": legs.get("inbound_dep"),
            "inbound_arr": legs.get("inbound_arr"),
        }
    out_leg = legs.get("outbound") if isinstance(legs.get("outbound"), dict) else {}
    ret_leg = legs.get("return") if isinstance(legs.get("return"), dict) else {}

    def _first_dep(leg):
        if leg.get("departure_time") or leg.get("dep"):
            return leg.get("departure_time") or leg.get("dep")
        segs = leg.get("flights") or []
        if segs and isinstance(segs[0], dict):
            return segs[0].get("departure_time") or segs[0].get("dep")
        return None

    def _last_arr(leg):
        if leg.get("arrival_time") or leg.get("arr"):
            return leg.get("arrival_time") or leg.get("arr")
        segs = leg.get("flights") or []
        if segs and isinstance(segs[-1], dict):
            return segs[-1].get("arrival_time") or segs[-1].get("arr")
        return None

    return {
        "outbound_dep": _first_dep(out_leg),
        "outbound_arr": _last_arr(out_leg),
        "inbound_dep": _first_dep(ret_leg),
        "inbound_arr": _last_arr(ret_leg),
    }


def schedule_utility(
    outbound_dep: str | None = None,
    outbound_arr: str | None = None,
    inbound_dep: str | None = None,
    inbound_arr: str | None = None,
    *,
    legs: dict | None = None,
) -> dict:
    """Compute usable_play_hours (clamped 08:00-22:00) and red-eye penalty (23:00-05:59)."""
    if legs is not None:
        extracted = _extract_leg_times(legs)
        outbound_dep = outbound_dep or extracted.get("outbound_dep")
        outbound_arr = outbound_arr or extracted.get("outbound_arr")
        inbound_dep = inbound_dep or extracted.get("inbound_dep")
        inbound_arr = inbound_arr or extracted.get("inbound_arr")

    out_dep_h, out_dep_re = _parse_hhmm_hours(outbound_dep)
    out_arr_h, out_arr_re = _parse_hhmm_hours(outbound_arr)
    in_dep_h, in_dep_re = _parse_hhmm_hours(inbound_dep)
    in_arr_h, in_arr_re = _parse_hhmm_hours(inbound_arr)

    day1_hours = None
    if out_arr_h is not None:
        clamped = min(max(out_arr_h, _DAYLIGHT_START_H), _DAYLIGHT_END_H)
        day1_hours = max(0.0, _DAYLIGHT_END_H - clamped)

    last_day_hours = None
    if in_dep_h is not None:
        clamped = min(max(in_dep_h, _DAYLIGHT_START_H), _DAYLIGHT_END_H)
        last_day_hours = max(0.0, clamped - _DAYLIGHT_START_H)

    available_parts = [h for h in (day1_hours, last_day_hours) if h is not None]
    if available_parts:
        usable_play_hours = round(sum(available_parts), 2)
        max_possible = 14.0 * len(available_parts)
        usable_norm = min(1.0, max(0.0, usable_play_hours / max_possible))
    else:
        usable_play_hours = None
        usable_norm = 0.5

    redeye_flags = {
        k: flag
        for k, flag in (
            ("outbound_dep", out_dep_re),
            ("outbound_arr", out_arr_re),
            ("inbound_dep", in_dep_re),
            ("inbound_arr", in_arr_re),
        )
        if flag
    }
    is_redeye = bool(redeye_flags)
    redeye_penalty = _REDEYE_PENALTY_PTS if is_redeye else 0.0

    return {
        "usable_play_hours": usable_play_hours,
        "day1_play_hours": round(day1_hours, 2) if day1_hours is not None else None,
        "last_day_play_hours": round(last_day_hours, 2) if last_day_hours is not None else None,
        "usable_play_hours_norm": round(usable_norm, 4),
        "is_redeye": is_redeye,
        "redeye_legs": sorted(redeye_flags),
        "redeye_penalty": redeye_penalty,
    }


def compute_value_score(
    base_twd: float,
    airline: str | None = None,
    *,
    outbound_dep: str | None = None,
    outbound_arr: str | None = None,
    inbound_dep: str | None = None,
    inbound_arr: str | None = None,
    legs: dict | None = None,
    peer_all_in_prices: list[float] | None = None,
    baseline_twd: float | None = None,
    include_bag: bool = True,
    include_seat: bool = True,
) -> dict:
    """Composite CP Value Score (0-100):

    50% all_in_price_rank + 30% usable_play_hours_norm + 20% brand_tier_score - redeye_penalty
    """
    all_in = all_in_summary(base_twd, airline, include_bag=include_bag, include_seat=include_seat)
    sched = schedule_utility(
        outbound_dep=outbound_dep,
        outbound_arr=outbound_arr,
        inbound_dep=inbound_dep,
        inbound_arr=inbound_arr,
        legs=legs,
    )
    brand_tier = all_in["brand_tier"]
    brand_score = airlines.BRAND_TIER_SCORES.get(brand_tier, 0.85)
    all_in_twd = float(all_in["all_in_twd"])

    peers = [float(p) for p in (peer_all_in_prices or []) if p is not None and p > 0]
    if len(peers) >= 2 and max(peers) > min(peers):
        lo, hi = min(peers), max(peers)
        price_rank = max(0.0, min(1.0, (hi - all_in_twd) / (hi - lo)))
    elif baseline_twd and baseline_twd > 0:
        price_rank = max(0.0, min(1.0, 0.5 + (float(baseline_twd) - all_in_twd) / (2.0 * float(baseline_twd))))
    else:
        price_rank = 1.0

    raw = 100.0 * (
        0.50 * price_rank + 0.30 * sched["usable_play_hours_norm"] + 0.20 * brand_score
    ) - sched["redeye_penalty"]
    score = round(max(0.0, min(100.0, raw)), 1)

    return {
        "value_score": score,
        "all_in_twd": all_in["all_in_twd"],
        "base_twd": all_in["base_twd"],
        "bag_fee_twd": all_in["bag_fee_twd"],
        "seat_fee_twd": all_in["seat_fee_twd"],
        "airline_tier": all_in["airline_tier"],
        "brand_tier": brand_tier,
        "brand_tier_score": brand_score,
        "all_in_price_rank": round(price_rank, 4),
        "usable_play_hours": sched["usable_play_hours"],
        "usable_play_hours_norm": sched["usable_play_hours_norm"],
        "is_redeye": sched["is_redeye"],
        "redeye_legs": sched["redeye_legs"],
        "redeye_penalty": sched["redeye_penalty"],
    }


def rank_flight_options(
    options: list[dict],
    *,
    include_bag: bool = True,
    include_seat: bool = True,
) -> list[dict]:
    """Score and sort a list of flight option dicts by composite value_score descending."""
    if not options:
        return []
    all_in_prices = []
    for opt in options:
        base = opt.get("price_twd") if opt.get("price_twd") is not None else opt.get("base_twd", opt.get("price"))
        if base is None:
            continue
        all_in_prices.append(
            airlines.all_in_price_twd(base, opt.get("airline"), include_bag=include_bag, include_seat=include_seat)
        )

    scored = []
    for opt in options:
        item = dict(opt)
        base = item.get("price_twd") if item.get("price_twd") is not None else item.get("base_twd", item.get("price"))
        if base is None:
            scored.append(item)
            continue
        breakdown = compute_value_score(
            base,
            item.get("airline"),
            outbound_dep=item.get("outbound_dep"),
            outbound_arr=item.get("outbound_arr"),
            inbound_dep=item.get("inbound_dep"),
            inbound_arr=item.get("inbound_arr"),
            legs=item.get("legs"),
            peer_all_in_prices=all_in_prices,
            include_bag=include_bag,
            include_seat=include_seat,
        )
        item.update({
            "all_in_twd": breakdown["all_in_twd"],
            "airline_tier": breakdown["airline_tier"],
            "brand_tier": breakdown["brand_tier"],
            "usable_play_hours": breakdown["usable_play_hours"],
            "is_redeye": breakdown["is_redeye"],
            "value_score": breakdown["value_score"],
            "value_breakdown": breakdown,
        })
        scored.append(item)
    scored.sort(key=lambda o: (o.get("value_score") or 0.0, -(o.get("all_in_twd") or 10**9)), reverse=True)
    return scored
