"""User-defined scopes over observed fares; no synthetic quotes or discounts.

The baseline is the last quote on each *previous* UTC observation day for the
same itinerary/cabin/stops, within 30 days. Today's repeated refreshes therefore
cannot manufacture confidence. All comparisons use frozen TWD amounts.
"""
from __future__ import annotations

import json
import math
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from statistics import median
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import and_, func, or_

try:
    from . import advice, airlines, airports, cities, fx, pricebook, scan_ops, settings, source_health
    from .database import Airport, AlertLog, FlightWatch, PriceHistory, StayQuote, TrackedFlight, get_session
    from .flight_links import search_results_url
except ImportError:
    import advice
    import airlines
    import airports
    import cities
    import fx
    import pricebook
    import scan_ops
    import settings
    import source_health
    from database import Airport, AlertLog, FlightWatch, PriceHistory, StayQuote, TrackedFlight, get_session
    from flight_links import search_results_url


class WatchSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    name: str = Field(min_length=1, max_length=80)
    mode: str = "discovery"
    origin: str = Field(default_factory=settings.home_origin)
    countries: list[str] = Field(default_factory=list, max_length=100)
    destinations: list[str] = Field(default_factory=list, max_length=100)
    start: str | None = None
    end: str | None = None
    trip_type: str = "any"
    preferred_destinations: list[str] = Field(default_factory=list, max_length=100)
    budget_twd: float | None = Field(default=None, gt=0)
    min_discount_pct: float = Field(default=15, ge=0, le=100)
    min_saving_twd: float = Field(default=500, ge=0)
    min_samples: int = Field(default=4, ge=4, le=30)
    notifications: bool = False
    max_per_day: int = Field(default=1, ge=1, le=5)
    paused: bool = False
    anchor_date: str | None = None
    anchor_side: Literal["depart", "return"] | None = None
    min_days: int | None = Field(default=None, ge=1, le=60)
    max_days: int | None = Field(default=None, ge=1, le=60)
    airline_tier: Literal["any", "FSC", "LCC", "hybrid"] = "any"
    tiered_stats: bool = False

    @model_validator(mode="after")
    def validate_scope(self):
        self.name = self.name.strip()
        if not self.name:
            raise ValueError("請填寫追蹤名稱")
        if self.mode not in ("targeted", "discovery"):
            raise ValueError("追蹤模式必須是 targeted 或 discovery")
        if self.trip_type not in ("any", "oneway", "roundtrip"):
            raise ValueError("請選擇單程、來回或不限")
        self.origin = self.origin.strip().upper()
        self.countries = list(dict.fromkeys(s.strip() for s in self.countries))
        for country in self.countries:
            if country not in airports.country_names():
                raise ValueError(f"未知國家：{country}")
        self.destinations = sorted({s.strip().upper() for s in self.destinations})
        self.preferred_destinations = sorted({s.strip().upper() for s in self.preferred_destinations})
        for code in [self.origin, *self.destinations, *self.preferred_destinations]:
            if not airports.exists(code):
                raise ValueError(f"未知機場代碼：{code}")
        if self.origin in self.destinations:
            raise ValueError("目的地不可與出發地相同")
        if self.countries and any(airports.country_of(code) not in self.countries for code in self.destinations):
            raise ValueError("指定機場必須位於勾選的國家內")
        if bool(self.start) != bool(self.end):
            raise ValueError("日期區間請同時填寫起訖日，或全部留空")
        for value in (self.start, self.end, self.anchor_date):
            if value:
                parsed = datetime.strptime(value, "%Y-%m-%d")
                if parsed.strftime("%Y-%m-%d") != value:
                    raise ValueError("日期格式須為 YYYY-MM-DD")
        if self.start and self.end < self.start:
            raise ValueError("結束日期不可早於起始日期")
        if self.anchor_date:
            if self.anchor_side not in ("depart", "return"):
                raise ValueError("設定錨定日期時請指定 depart 或 return")
            if self.min_days is None or self.max_days is None:
                raise ValueError("設定錨定日期時請同時填寫最短與最長天數")
            if self.min_days > self.max_days:
                raise ValueError("最長天數不可小於最短天數")
        else:
            if self.anchor_side is not None:
                raise ValueError("請填寫錨定日期 anchor_date")
            if self.min_days is not None and self.max_days is not None and self.min_days > self.max_days:
                raise ValueError("最長天數不可小於最短天數")
        if self.mode == "targeted" and not (self.countries or self.destinations or self.start or self.anchor_date):
            raise ValueError("指定條件追蹤至少需要國家、目的地、日期區間或錨定日期")
        return self


def list_watches():
    with get_session() as session:
        return [
            {
                "id": r.id,
                "countries": [],
                "anchor_date": None,
                "anchor_side": None,
                "min_days": None,
                "max_days": None,
                "airline_tier": "any",
                "tiered_stats": False,
                **json.loads(r.spec_json),
            }
            for r in session.query(FlightWatch).order_by(FlightWatch.created_at, FlightWatch.id).all()
        ]


def save_watch(spec: WatchSpec, watch_id: str | None = None):
    with get_session() as session:
        row = session.get(FlightWatch, watch_id) if watch_id else None
        if watch_id and row is None:
            raise KeyError(watch_id)
        if row is None:
            row = FlightWatch(id=uuid.uuid4().hex, spec_json="{}")
            session.add(row)
        row.spec_json = spec.model_dump_json()
        session.commit()
        return {"id": row.id, **spec.model_dump()}


def delete_watch(watch_id):
    with get_session() as session:
        row = session.get(FlightWatch, watch_id)
        if row is None:
            raise KeyError(watch_id)
        session.delete(row)
        session.commit()


def _aware(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _price(row):
    # Do not revalue legacy foreign-currency quotes with today's FX rate.
    value = row.price_twd if row.price_twd is not None else (
        row.best_price if row.currency == "TWD" else None)
    return float(value) if value is not None and math.isfinite(value) and value > 0 else None


def _scope_filter(watch):
    """Prune scans in SQL before reading their daily history."""
    terms = [TrackedFlight.origin == watch["origin"]]
    if watch.get("countries"):
        codes = {code for country in watch["countries"] for code in airports.codes(country=country)}
        terms.append(TrackedFlight.destination.in_(codes))
    if watch["destinations"]:
        terms.append(TrackedFlight.destination.in_(watch["destinations"]))
    if watch["start"]:
        terms.extend([TrackedFlight.date >= watch["start"], TrackedFlight.date <= watch["end"],
                      or_(TrackedFlight.return_date.is_(None), TrackedFlight.return_date <= watch["end"])])
    if watch.get("anchor_date") and watch.get("anchor_side"):
        if watch["anchor_side"] == "depart":
            terms.append(TrackedFlight.date == watch["anchor_date"])
        else:
            terms.append(TrackedFlight.return_date == watch["anchor_date"])
    if watch["trip_type"] != "any":
        terms.append(TrackedFlight.return_date.isnot(None) if watch["trip_type"] == "roundtrip"
                     else TrackedFlight.return_date.is_(None))
    return and_(*terms)


def _quantile(values, fraction):
    """Linear interpolation, including well-defined one-sample behaviour."""
    ordered = sorted(values)
    index = (len(ordered) - 1) * fraction
    lower = math.floor(index)
    upper = math.ceil(index)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (index - lower)


def candidates(now=None, scopes=None):
    now = now or datetime.now(timezone.utc)
    first = now.astimezone(ZoneInfo("Asia/Taipei")).date().isoformat()
    last = (now.date() + timedelta(days=365)).isoformat()
    cutoff = now - timedelta(days=30)
    with get_session() as session:
        # Rank in SQL before materialising: a busy refresh loop does not load
        # an unbounded history, and zero/failed quotes never replace valid ones.
        eligible = session.query(TrackedFlight.id).filter(
            TrackedFlight.date >= first, TrackedFlight.date <= last)
        if scopes is not None:
            if not scopes:
                return []
            eligible = eligible.filter(or_(*[_scope_filter(w) for w in scopes]))
        ranked = session.query(
            PriceHistory.id.label("id"),
            func.row_number().over(
                partition_by=(PriceHistory.flight_id, func.date(PriceHistory.timestamp)),
                order_by=(PriceHistory.timestamp.desc(), PriceHistory.id.desc()),
            ).label("n"),
        ).filter(PriceHistory.flight_id.in_(eligible), PriceHistory.timestamp >= cutoff,
                 PriceHistory.timestamp <= now, PriceHistory.best_price > 0,
                 or_(PriceHistory.price_twd > 0,
                     (PriceHistory.price_twd.is_(None)) & (PriceHistory.currency == "TWD"))).subquery()
        rows = session.query(PriceHistory.flight_id, PriceHistory.timestamp,
                             PriceHistory.best_price, PriceHistory.price_twd, PriceHistory.currency,
                             PriceHistory.airline, PriceHistory.source,
                             PriceHistory.legs_json).join(ranked, ranked.c.id == PriceHistory.id).filter(
            ranked.c.n == 1).order_by(PriceHistory.timestamp, PriceHistory.id).all()
        by_id = defaultdict(list)
        for row in rows:
            if _price(row) is not None:
                by_id[row.flight_id].append(row)
        flights = session.query(TrackedFlight).filter(TrackedFlight.id.in_(eligible)).all()
        # Pool per-(route, dates, tier) prior observation days so multi-flight
        # same-itinerary observations share a tier baseline without mixing dates.
        route_tier_days: dict[tuple, dict[str, float]] = defaultdict(dict)
        for flight in flights:
            history = by_id.get(flight.id) or []
            for r in history[:-1]:
                p = _price(r)
                if p is None:
                    continue
                t = airlines.tier_of(r.airline)
                obs_day = _aware(r.timestamp).date().isoformat()
                key = (flight.origin, flight.destination, flight.date, flight.return_date, t)
                route_tier_days[key][obs_day] = p

        cards = []
        for flight in flights:
            history = by_id.get(flight.id)
            if not history:
                continue
            latest = history[-1]
            current = _price(latest)
            base = [_price(r) for r in history[:-1]]
            baseline = median(base) if base else None
            saving = baseline - current if baseline else None
            discount = saving / baseline * 100 if baseline else None
            age = max(0, int((now - _aware(latest.timestamp)).total_seconds()))

            card_tier = airlines.tier_of(latest.airline)
            brand_tier = airlines.brand_tier_of(latest.airline)
            all_in = advice.all_in_summary(current, latest.airline)
            z_overall = advice.modified_z_score(current, base)

            same_flight_tier_base = [
                _price(r) for r in history[:-1]
                if r.airline and airlines.tier_of(r.airline) == card_tier
            ]
            pooled_key = (flight.origin, flight.destination, flight.date, flight.return_date, card_tier)
            pooled_tier_base = list(route_tier_days.get(pooled_key, {}).values())
            tier_base = same_flight_tier_base if len(same_flight_tier_base) >= len(pooled_tier_base) else pooled_tier_base
            if not tier_base and latest.airline is None:
                tier_base = base
            z_tier = advice.modified_z_score(current, tier_base)
            tier_baseline = z_tier["median"]
            tier_saving = (tier_baseline - current) if tier_baseline is not None else None
            tier_discount = (tier_saving / tier_baseline * 100) if tier_baseline else None

            parsed_legs = scan_ops.legs_from_row(latest)
            value_info = None
            if parsed_legs:
                value_info = advice.compute_value_score(
                    current,
                    latest.airline,
                    legs=parsed_legs,
                    baseline_twd=tier_baseline or baseline,
                )

            cards.append({
                "flight_id": flight.id, "origin": flight.origin,
                "origin_label": airports.name(flight.origin),
                "country": airports.country_of(flight.destination),
                "destination_label": airports.name(flight.destination),
                "destination": flight.destination, "date": flight.date,
                "return_date": flight.return_date, "cabin": flight.cabin, "stops": flight.stops,
                "price_twd": current, "baseline_twd": baseline,
                "saving_twd": round(saving, 1) if saving is not None else None,
                "discount_pct": round(discount, 1) if discount is not None else None,
                "percentile": round(sum(p <= current for p in base) / len(base) * 100, 1) if base else None,
                "sample_days": len(base), "low_twd": min([current, *base]),
                "distribution": {"min": min(base), "p25": _quantile(base, .25),
                                 "median": baseline, "p75": _quantile(base, .75),
                                 "max": max(base)} if base else None,
                "history": [{"observed_at": _aware(r.timestamp).isoformat(),
                             "price_twd": _price(r)} for r in history],
                "observed_at": _aware(latest.timestamp).isoformat(), "age_seconds": age,
                "stale": age > 26 * 3600, "source": latest.source,
                "airline": latest.airline,
                "airline_tier": card_tier,
                "brand_tier": brand_tier,
                "bag_fee_twd": all_in["bag_fee_twd"],
                "seat_fee_twd": all_in["seat_fee_twd"],
                "all_in_twd": all_in["all_in_twd"],
                "modified_z": z_overall["z_score"],
                "mad_twd": z_overall["mad"],
                "tier_sample_days": z_tier["samples"],
                "tier_baseline_twd": tier_baseline,
                "tier_mad_twd": z_tier["mad"],
                "tier_modified_z": z_tier["z_score"],
                "tier_saving_twd": round(tier_saving, 1) if tier_saving is not None else None,
                "tier_discount_pct": round(tier_discount, 1) if tier_discount is not None else None,
                "legs": parsed_legs,
                "value_score": value_info["value_score"] if value_info else None,
                "usable_play_hours": value_info["usable_play_hours"] if value_info else None,
                "is_redeye": value_info["is_redeye"] if value_info else False,
                "value_breakdown": value_info,
                "booking_url": search_results_url(flight.origin, flight.destination, flight.date,
                                                   flight.return_date, "TWD"),
            })
        return cards


def matches(watch, card):
    if card["origin"] != watch["origin"]:
        return False
    if watch.get("countries") and card["country"] not in watch["countries"]:
        return False
    if watch["destinations"] and card["destination"] not in watch["destinations"]:
        return False
    if watch["start"] and not (
        watch["start"] <= card["date"] <= watch["end"]
        and (card["return_date"] or card["date"]) <= watch["end"]
    ):
        return False
    if watch.get("anchor_date") and watch.get("anchor_side"):
        if watch["anchor_side"] == "depart" and card["date"] != watch["anchor_date"]:
            return False
        if watch["anchor_side"] == "return" and card["return_date"] != watch["anchor_date"]:
            return False
        if card["return_date"] and watch.get("min_days") is not None and watch.get("max_days") is not None:
            try:
                days = (date.fromisoformat(card["return_date"]) - date.fromisoformat(card["date"])).days
                if not (watch["min_days"] <= days <= watch["max_days"]):
                    return False
            except ValueError:
                return False
    if watch["trip_type"] != "any" and bool(card["return_date"]) != (watch["trip_type"] == "roundtrip"):
        return False
    want_tier = watch.get("airline_tier") or "any"
    if want_tier != "any" and card.get("airline_tier") != want_tier:
        return False
    return True


def assess(watch, card):
    c = dict(card)
    c["preferred"] = c["destination"] in watch["preferred_destinations"]
    c["within_budget"] = watch["budget_twd"] is None or c["price_twd"] <= watch["budget_twd"]
    if watch.get("tiered_stats"):
        tier = c.get("airline_tier") or "FSC"
        thresh = advice.tier_thresholds(tier)
        eff_samples = c.get("tier_sample_days") if c.get("tier_sample_days") is not None else c["sample_days"]
        eff_discount = c.get("tier_discount_pct")
        eff_saving = c.get("tier_saving_twd")
        eff_z = c.get("tier_modified_z")
        eff_mad = c.get("tier_mad_twd")
        if eff_discount is None:
            eff_discount = c["discount_pct"]
            eff_saving = c["saving_twd"]
            eff_z = c.get("modified_z")
            eff_mad = c.get("mad_twd")
        disc_ok = (eff_discount or 0) >= thresh["min_discount_pct"]
        z_ok = bool(eff_mad and eff_mad > 0 and eff_z is not None and eff_z <= thresh["z_threshold"])
        c["effective_baseline_twd"] = c.get("tier_baseline_twd") if c.get("tier_baseline_twd") is not None else c["baseline_twd"]
        c["effective_discount_pct"] = eff_discount
        c["effective_saving_twd"] = eff_saving
        c["effective_modified_z"] = eff_z
        c["special_low"] = (
            not c["stale"]
            and eff_samples >= watch["min_samples"]
            and (eff_discount or 0) > 0
            and (eff_saving or 0) >= watch["min_saving_twd"]
            and (disc_ok or z_ok)
        )
        c["notify_eligible"] = c["special_low"] and c["within_budget"] and not watch["paused"]
        z_text = f"Z={eff_z:.2f}" if eff_z is not None else "Z=—"
        c["reason"] = (
            "報價已過期" if c["stale"] else
            f"同級 {tier} 歷史資料不足（{eff_samples}/{watch['min_samples']} 天）" if eff_samples < watch["min_samples"] else
            "超過預算" if not c["within_budget"] else
            f"{tier} 低於近 30 天同級中位價 {eff_discount}%（{z_text}），省 NT${eff_saving:,.0f}" if c["special_low"] else
            f"尚未達到 {tier} 分層優惠門檻"
        )
    else:
        c["special_low"] = (not c["stale"] and c["sample_days"] >= watch["min_samples"]
                             and (c["discount_pct"] or 0) > 0
                             and c["discount_pct"] >= watch["min_discount_pct"]
                             and c["saving_twd"] >= watch["min_saving_twd"])
        c["notify_eligible"] = c["special_low"] and c["within_budget"] and not watch["paused"]
        c["reason"] = ("報價已過期" if c["stale"] else
                       f"歷史資料不足（{c['sample_days']}/{watch['min_samples']} 天）" if c["sample_days"] < watch["min_samples"] else
                       "超過預算" if not c["within_budget"] else
                       f"低於近 30 天每日觀測中位價 {c['discount_pct']}%，省 NT${c['saving_twd']:,.0f}" if c["special_low"] else
                       "尚未達到優惠門檻")
    return c


def attach_fsc_moat(cards: list[dict], threshold_twd: float = airlines.DEFAULT_FSC_MOAT_TWD) -> list[dict]:
    """Attach `fsc_moat` recommendation onto LCC cards when an FSC peer on the same
    route has all_in_fsc - all_in_lcc <= threshold_twd."""
    if not cards:
        return cards
    by_exact: dict[tuple, list[dict]] = defaultdict(list)
    by_route: dict[tuple, list[dict]] = defaultdict(list)
    for c in cards:
        if c.get("airline_tier") == "FSC" and c.get("all_in_twd") is not None:
            by_exact[(c["origin"], c["destination"], c["date"], c.get("return_date"))].append(c)
            by_route[(c["origin"], c["destination"], bool(c.get("return_date")))].append(c)

    for c in cards:
        if c.get("airline_tier") != "LCC" or c.get("all_in_twd") is None:
            continue
        exact_peers = by_exact.get((c["origin"], c["destination"], c["date"], c.get("return_date")))
        peers = exact_peers or by_route.get((c["origin"], c["destination"], bool(c.get("return_date"))))
        if not peers:
            continue
        best_fsc = min(peers, key=lambda p: p["all_in_twd"])
        rec = airlines.fsc_moat_recommendation(
            best_fsc["all_in_twd"], c["all_in_twd"], threshold_twd=threshold_twd
        )
        if rec:
            rec["fsc_flight_id"] = best_fsc["flight_id"]
            rec["fsc_airline"] = best_fsc.get("airline")
            rec["fsc_base_twd"] = best_fsc["price_twd"]
            rec["lcc_base_twd"] = c["price_twd"]
            c["fsc_moat"] = rec
    return cards


def _sort_key(card):
    return (card["notify_eligible"], card["preferred"], not card["stale"],
            card["discount_pct"] or 0, -card["price_twd"])


def dashboard(now=None, country=None, trip_type="any"):
    now = now or datetime.now(timezone.utc)
    saved = list_watches()
    pool = candidates(now, scopes=saved)
    result = []
    for watch in saved:
        with get_session() as session:
            known_query = session.query(Airport.country, func.count(TrackedFlight.id)).join(
                TrackedFlight, TrackedFlight.destination == Airport.code).filter(
                    _scope_filter(watch),
                    TrackedFlight.date >= now.astimezone(ZoneInfo("Asia/Taipei")).date().isoformat(),
                    TrackedFlight.date <= (now.date() + timedelta(days=365)).isoformat())
            known_counts = dict(known_query.group_by(Airport.country).all())
            known_total = sum(known_counts.values())
            if trip_type != "any":
                known_query = known_query.filter(TrackedFlight.return_date.isnot(None) if trip_type == "roundtrip"
                                                 else TrackedFlight.return_date.is_(None))
                known_counts = dict(known_query.group_by(Airport.country).all())
        cards = [assess(watch, c) for c in pool if matches(watch, c)]
        attach_fsc_moat(cards)
        cards.sort(key=_sort_key, reverse=True)
        types = [c for c in cards if trip_type == "any" or bool(c["return_date"]) == (trip_type == "roundtrip")]
        country_names = watch.get("countries") or sorted(name for name in known_counts if name)
        country_summary = []
        for name in country_names:
            entries = [c for c in types if c["country"] == name]
            comparable = [c for c in entries if not c["stale"] and c["sample_days"] >= watch["min_samples"]]
            best = max(comparable, key=lambda c: c["discount_pct"], default=None)
            if best is None:
                fresh = [c for c in entries if not c["stale"]]
                best = min(fresh, key=lambda c: c["price_twd"], default=None)
            if best is None:
                best = max(entries, key=lambda c: c["observed_at"], default=None)
            country_summary.append({"country": name, "count": len(entries),
                                    "tracked_count": known_counts.get(name, 0),
                                    "fresh_count": sum(not c["stale"] for c in entries),
                                    "special_count": sum(c["special_low"] for c in entries),
                                    "comparable": bool(comparable), "best": best})
        filtered = [c for c in types if not country or c["country"] == country]
        monthly = {}
        for c in filtered:
            # Keep one-way and round-trip minima separate: a cheap outbound
            # must not hide a good round trip in an unrestricted watch.
            key = (c["date"][:7], bool(c["return_date"]))
            if not c["stale"] and (key not in monthly or c["price_twd"] < monthly[key]["price_twd"]):
                monthly[key] = c
        flex_scan = None
        if (
            watch.get("anchor_date")
            and watch.get("anchor_side")
            and watch.get("min_days") is not None
            and watch.get("max_days") is not None
            and watch.get("destinations")
        ):
            try:
                flex_scan = anchor_flex_scan(
                    watch["origin"],
                    watch["destinations"][0],
                    watch["anchor_date"],
                    watch["anchor_side"],
                    watch["min_days"],
                    watch["max_days"],
                    include_stay_band=True,
                    verify_top_k=0,
                )
            except Exception:
                flex_scan = None

        result.append({"watch": watch, "count": len(cards), "known_count": known_total,
                       "fresh_count": sum(not c["stale"] for c in cards),
                       "special_count": sum(c["special_low"] for c in cards),
                       "eligible_count": sum(c["notify_eligible"] for c in cards),
                       "destinations": sorted({c["destination"] for c in cards}),
                       "country_summary": country_summary,
                       "filtered_count": len(filtered),
                       "monthly": [{"month": m[0], **monthly[m]} for m in sorted(monthly)],
                       "flex_scan": flex_scan,
                       "cards": filtered[:100]})
    return {"generated_at": now.isoformat(), "watches": result,
            "filters": {"country": country, "trip_type": trip_type},
            "coverage": {"itineraries": len(pool), "destinations": len({c['destination'] for c in pool}),
                         "horizon_days": 365, "baseline_days": 30,
                         "description": "追蹤範圍內、未來 365 天已有觀測的航程；未涵蓋航班不會出現在圖表中。每日掃描後更新。"}}


def pending_alerts(now=None):
    """Read-only evaluation. Only actual digest delivery marks a quote sent."""
    now = now or datetime.now(timezone.utc)
    midnight = now.astimezone(ZoneInfo("Asia/Taipei")).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    out = []
    data = dashboard(now)
    with get_session() as session:
        logs = session.query(AlertLog).filter(AlertLog.kind == "watch", AlertLog.delivered == 1).all()
    for group in data["watches"]:
        w = group["watch"]
        if not w["notifications"] or w["paused"]:
            continue
        prefix = f"watch:{w['id']}:"
        sent = [r for r in logs if r.flight_id.startswith(prefix)]
        room = max(0, w["max_per_day"] - sum(_aware(r.sent_at) >= midnight for r in sent))
        for c in group["cards"]:
            if not room or not c["notify_eligible"]:
                continue
            subject = prefix + c["flight_id"]
            previous = [r.price for r in sent if r.flight_id == subject and r.price is not None]
            # A one-dollar wobble is not new information: require another
            # material improvement over the cheapest successfully sent quote.
            if previous and c["price_twd"] > min(previous) - max(1, w["min_saving_twd"]):
                continue
            out.append({"flight_id": subject, "kind": "watch", "tier": 2,
                        "tag": "特別低價", "route": f"{c['origin']} → {c['destination']}",
                        "dates": c["date"] + (f" → {c['return_date']}" if c["return_date"] else " · 單程"),
                        "price": c["price_twd"], "currency": "TWD", "url": c["booking_url"],
                        "reason": f"{w['name']}：{c['reason']}（{c['sample_days']} 天樣本）"})
            room -= 1
    return out


# ---------- P0-1: Anchor-Date x Flex-Duration Scan ----------

def _stay_p50_for_span(city_code: str, depart_date: str, nights: int) -> dict | None:
    """Query SQLite StayQuote P50 stay bands for a (city_code, depart_date, nights) span.

    Supports either an exact `(checkin=depart_date, nights=nights)` StayQuote row or
    per-night StayQuote rows (preferring `nights=1`) across `[depart_date .. return-1]`.
    Returns {"nightly_twd": int, "total_twd": int, "source": str} or None.
    """
    if not city_code or nights < 1:
        return None
    start_dt = date.fromisoformat(depart_date)
    night_dates = [(start_dt + timedelta(days=i)).isoformat() for i in range(nights)]

    with get_session() as session:
        rows = (
            session.query(StayQuote)
            .filter(
                StayQuote.city_code == city_code,
                StayQuote.checkin.in_(night_dates),
            )
            .order_by(
                # Prefer city-wide bands (area_id IS NULL), then newest fetched_at
                StayQuote.area_id.isnot(None),
                StayQuote.fetched_at.desc(),
                StayQuote.id.desc(),
            )
            .all()
        )

    if not rows:
        return None

    def _band_twd(row: StayQuote) -> float | None:
        if row.p50_twd is not None and row.p50_twd > 0:
            return float(row.p50_twd)
        if row.p50 is not None and row.p50 > 0:
            val = fx.to_twd(row.p50, row.currency or "TWD")
            return float(val) if val else None
        return None

    # 1. Exact span match on checkin == depart_date and nights == nights
    for row in rows:
        if row.checkin == depart_date and row.nights == nights:
            twd = _band_twd(row)
            if twd:
                nightly = round(twd)
                return {
                    "nightly_twd": nightly,
                    "total_twd": nightly * nights,
                    "source": "exact",
                    "tier_key": row.tier_key,
                }

    # 2. Per-night bands across [depart_date .. return-1] (preferring nights == 1)
    by_day: dict[str, float] = {}
    for prefer_one in (True, False):
        for row in rows:
            if row.checkin in by_day:
                continue
            if prefer_one and row.nights != 1:
                continue
            twd = _band_twd(row)
            if twd:
                by_day[row.checkin] = twd

    if by_day:
        if len(by_day) == nights:
            total = round(sum(by_day.values()))
            return {
                "nightly_twd": round(total / nights),
                "total_twd": total,
                "source": "nightly",
                "tier_key": rows[0].tier_key,
            }
        # Partial night coverage (e.g. only checkin date seeded): extrapolate missing nights from observed mean
        avg_night = sum(by_day.values()) / len(by_day)
        total = round(sum(by_day.get(d, avg_night) for d in night_dates))
        return {
            "nightly_twd": round(total / nights),
            "total_twd": total,
            "source": "checkin_band" if depart_date in by_day else "partial_nightly",
            "tier_key": rows[0].tier_key,
        }

    return None


def _verify_flex_pair(
    origin: str,
    destination: str,
    depart_date: str,
    return_date: str,
    leg_cache: dict[tuple[str, str, str], tuple],
) -> dict:
    """Verify outbound + return one-way legs via scan_ops._attempt_leg with per-scan leg caching."""
    def _fetch_leg(orig: str, dest: str, d: str):
        key = (orig, dest, d)
        if key not in leg_cache:
            leg_cache[key] = scan_ops._attempt_leg(orig, dest, d, "ECONOMY", "ANY")
        return leg_cache[key]

    out_cat, out_res, out_cur, out_msg = _fetch_leg(origin, destination, depart_date)
    if out_cat != source_health.OK or out_res is None:
        return {"verified": False, "status": out_cat, "message": out_msg}

    ret_cat, ret_res, ret_cur, ret_msg = _fetch_leg(destination, origin, return_date)
    if ret_cat != source_health.OK or ret_res is None:
        return {"verified": False, "status": ret_cat, "message": ret_msg}

    out_raw = scan_ops.offer_total(out_res)
    ret_raw = scan_ops.offer_total(ret_res)
    out_conv = fx.convert(out_raw, out_cur or "TWD") if out_raw else None
    ret_conv = fx.convert(ret_raw, ret_cur or "TWD") if ret_raw else None
    if not out_conv or out_conv.twd is None or not ret_conv or ret_conv.twd is None:
        return {"verified": False, "status": source_health.INVALID_PRICE, "message": "無法換算台幣票價"}

    out_airline = scan_ops._airline_name(out_res)
    ret_airline = scan_ops._airline_name(ret_res)
    airline = " / ".join(a for a in (out_airline, ret_airline) if a) or None
    total_twd = round(out_conv.twd + ret_conv.twd)
    legs = {
        "outbound": scan_ops.leg_detail(
            origin, destination, depart_date, out_res, out_raw, out_cur, out_conv.twd, out_airline
        ),
        "return": scan_ops.leg_detail(
            destination, origin, return_date, ret_res, ret_raw, ret_cur, ret_conv.twd, ret_airline
        ),
    }
    sched = scan_ops.schedule_value_for_legs(legs, total_twd, airline)
    return {
        "verified": True,
        "status": source_health.OK,
        "flight_twd": total_twd,
        "out_twd": round(out_conv.twd),
        "ret_twd": round(ret_conv.twd),
        "airline": airline,
        "legs": legs,
        "value_score": sched["value_score"] if sched else None,
        "usable_play_hours": sched["usable_play_hours"] if sched else None,
        "is_redeye": sched["is_redeye"] if sched else False,
    }


def anchor_flex_scan(
    origin: str,
    destination: str,
    anchor_date: str,
    anchor_side: str = "depart",
    min_days: int = 3,
    max_days: int = 10,
    include_stay_band: bool = True,
    verify_top_k: int = 3,
    fsc_moat_twd: float = airlines.DEFAULT_FSC_MOAT_TWD,
) -> dict:
    """Scan flex durations (min_days..max_days) anchored on depart or return date.

    Reads pricebook.RoutePrices 365-day OW legs + exact RT rows, optionally overlays
    StayQuote P50 stay bands from SQLite, computes net savings (flight_delta + stay_delta)
    across durations, and verifies top-K cheapest durations via scan_ops._attempt_leg.
    """
    origin = (origin or settings.home_origin()).strip().upper()
    destination = (destination or "").strip().upper()
    if not airports.exists(origin):
        raise ValueError(f"未知出發機場：{origin}")
    if not airports.exists(destination):
        raise ValueError(f"未知目的機場：{destination}")
    if origin == destination:
        raise ValueError("目的地不可與出發地相同")
    if anchor_side not in ("depart", "return"):
        raise ValueError("anchor_side 必須為 depart 或 return")
    try:
        parsed = datetime.strptime(anchor_date, "%Y-%m-%d")
        if parsed.strftime("%Y-%m-%d") != anchor_date:
            raise ValueError
        anchor_dt = parsed.date()
    except (TypeError, ValueError):
        raise ValueError("anchor_date 格式須為 YYYY-MM-DD")

    min_days = int(min_days)
    max_days = int(max_days)
    if min_days < 1 or max_days > 60 or min_days > max_days:
        raise ValueError("天數區間須滿足 1 <= min_days <= max_days <= 60")

    rp = pricebook.RoutePrices(origin, destination)
    city_code = cities.for_airport(destination) or destination

    rows: list[dict] = []
    for days in range(min_days, max_days + 1):
        if anchor_side == "depart":
            depart_date = anchor_date
            return_date = (anchor_dt + timedelta(days=days)).isoformat()
        else:
            return_date = anchor_date
            depart_date = (anchor_dt - timedelta(days=days)).isoformat()

        quote = rp.quote(depart_date, return_date)
        usable_quote = quote if quote and quote.get("basis") != "partial" else None
        flight_twd = round(usable_quote["twd"]) if usable_quote else None
        airline = usable_quote.get("airline") if usable_quote else None
        tier = airlines.tier_of(airline) if airline else None
        all_in = advice.all_in_summary(flight_twd, airline) if flight_twd is not None else None

        stay_band = _stay_p50_for_span(city_code, depart_date, days) if include_stay_band else None
        stay_total_twd = stay_band["total_twd"] if stay_band else None
        stay_nightly_twd = stay_band["nightly_twd"] if stay_band else None

        rows.append({
            "days": days,
            "nights": days,
            "depart_date": depart_date,
            "return_date": return_date,
            "flight_twd": flight_twd,
            "pricebook_flight_twd": flight_twd,
            "verified_flight_twd": None,
            "out_twd": usable_quote.get("out_twd") if usable_quote else None,
            "ret_twd": usable_quote.get("ret_twd") if usable_quote else None,
            "basis": usable_quote["basis"] if usable_quote else (quote["basis"] if quote else "missing"),
            "airline": airline,
            "airline_zh": airlines.zh(airline) if airline else None,
            "airline_tier": tier,
            "all_in_twd": all_in["all_in_twd"] if all_in else None,
            "booking_url": (usable_quote.get("booking_url") if usable_quote else None)
            or search_results_url(origin, destination, depart_date, return_date, "TWD"),
            "stay_nightly_twd": stay_nightly_twd,
            "stay_total_twd": stay_total_twd,
            "stay_source": stay_band["source"] if stay_band else None,
            "total_twd": (
                flight_twd + stay_total_twd
                if (flight_twd is not None and include_stay_band and stay_total_twd is not None)
                else flight_twd
            ),
            "flight_delta_twd": None,
            "stay_delta_twd": None,
            "net_delta_twd": None,
            "net_savings_twd": None,
            "verified": False,
            "verify_status": "not_requested",
            "value_score": None,
            "usable_play_hours": None,
            "is_redeye": False,
        })

    # Verify top-K cheapest durations by pricebook flight_twd
    if verify_top_k and verify_top_k > 0:
        priced_candidates = sorted(
            [r for r in rows if r["flight_twd"] is not None],
            key=lambda r: (r["flight_twd"], r["days"]),
        )[:verify_top_k]
        leg_cache: dict[tuple[str, str, str], tuple] = {}
        for row in priced_candidates:
            ver = _verify_flex_pair(origin, destination, row["depart_date"], row["return_date"], leg_cache)
            row["verify_status"] = ver["status"]
            if ver["verified"]:
                row["verified"] = True
                row["verified_flight_twd"] = ver["flight_twd"]
                row["flight_twd"] = ver["flight_twd"]
                row["out_twd"] = ver["out_twd"]
                row["ret_twd"] = ver["ret_twd"]
                row["airline"] = ver["airline"] or row["airline"]
                row["airline_zh"] = airlines.zh(row["airline"]) if row["airline"] else None
                row["airline_tier"] = airlines.tier_of(row["airline"]) if row["airline"] else row["airline_tier"]
                all_in = advice.all_in_summary(row["flight_twd"], row["airline"])
                row["all_in_twd"] = all_in["all_in_twd"]
                row["value_score"] = ver["value_score"]
                row["usable_play_hours"] = ver["usable_play_hours"]
                row["is_redeye"] = ver["is_redeye"]
                row["total_twd"] = (
                    row["flight_twd"] + row["stay_total_twd"]
                    if (include_stay_band and row["stay_total_twd"] is not None)
                    else row["flight_twd"]
                )

    # Compute flight_delta + stay_delta net savings relative to shortest priced baseline
    priced_rows = [r for r in rows if r["flight_twd"] is not None]
    ref_row = priced_rows[0] if priced_rows else None
    if ref_row is not None:
        for r in priced_rows:
            f_delta = r["flight_twd"] - ref_row["flight_twd"]
            if include_stay_band and r["stay_total_twd"] is not None and ref_row["stay_total_twd"] is not None:
                s_delta = r["stay_total_twd"] - ref_row["stay_total_twd"]
            else:
                s_delta = 0
            net_delta = f_delta + s_delta
            r["flight_delta_twd"] = f_delta
            r["stay_delta_twd"] = s_delta
            r["net_delta_twd"] = net_delta
            r["net_savings_twd"] = -net_delta

    best_flight = min(priced_rows, key=lambda r: (r["flight_twd"], r["days"]), default=None)
    net_candidates = [r for r in priced_rows if r["total_twd"] is not None]
    best_net = min(net_candidates, key=lambda r: (r["total_twd"], -r["days"]), default=best_flight)

    # Attach FSC moat hint if both FSC and LCC options exist across the flex window
    fsc_rows = [r for r in priced_rows if r.get("airline_tier") == "FSC" and r.get("all_in_twd") is not None]
    lcc_rows = [r for r in priced_rows if r.get("airline_tier") == "LCC" and r.get("all_in_twd") is not None]
    fsc_moat = None
    if fsc_rows and lcc_rows:
        cheapest_fsc = min(fsc_rows, key=lambda r: r["all_in_twd"])
        cheapest_lcc = min(lcc_rows, key=lambda r: r["all_in_twd"])
        fsc_moat = airlines.fsc_moat_recommendation(
            cheapest_fsc["all_in_twd"], cheapest_lcc["all_in_twd"], threshold_twd=fsc_moat_twd
        )

    if best_net and ref_row and best_net["days"] != ref_row["days"] and (best_net["net_savings_twd"] or 0) > 0:
        summary = (
            f"錨定{'出發' if anchor_side == 'depart' else '回程'} {anchor_date}（{origin}→{destination}）："
            f"玩 {best_net['days']} 天總成本最低 NT${best_net['total_twd']:,}"
            f"（較 {ref_row['days']} 天淨省 NT${best_net['net_savings_twd']:,}）"
        )
    elif best_flight:
        summary = (
            f"錨定{'出發' if anchor_side == 'depart' else '回程'} {anchor_date}（{origin}→{destination}）："
            f"{best_flight['days']} 天機票最低 NT${best_flight['flight_twd']:,}"
        )
    else:
        summary = f"錨定 {anchor_date}（{origin}→{destination}）區間尚無足夠單程／來回票價資料。"

    return {
        "origin": origin,
        "destination": destination,
        "destination_label": airports.name(destination),
        "city_code": city_code,
        "anchor_date": anchor_date,
        "anchor_side": anchor_side,
        "min_days": min_days,
        "max_days": max_days,
        "include_stay_band": include_stay_band,
        "baseline_days": ref_row["days"] if ref_row else None,
        "best_flight_days": best_flight["days"] if best_flight else None,
        "best_flight_twd": best_flight["flight_twd"] if best_flight else None,
        "best_net_days": best_net["days"] if best_net else None,
        "best_net_total_twd": best_net["total_twd"] if best_net else None,
        "best_net_savings_twd": best_net["net_savings_twd"] if best_net else None,
        "verified_count": sum(1 for r in rows if r["verified"]),
        "fsc_moat": fsc_moat,
        "summary": summary,
        "rows": rows,
    }


TOOL_SPECS = [
    {
        "schema": {
            "type": "function",
            "function": {
                "name": "anchor_flex_scan",
                "description": (
                    "固定出發日或回程日（anchor_date），掃描彈性天數區間（min_days..max_days）的"
                    "機票票價與住宿 P50 總成本曲線，計算淨省金額並驗證前 3 便宜天數。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "origin": {"type": "string", "description": "出發地 IATA 代碼，如 TPE"},
                        "destination": {"type": "string", "description": "目的地 IATA 代碼，如 NRT"},
                        "anchor_date": {"type": "string", "description": "錨定日期 YYYY-MM-DD"},
                        "anchor_side": {
                            "type": "string",
                            "enum": ["depart", "return"],
                            "description": "錨定去程 (depart) 或回程 (return)",
                        },
                        "min_days": {"type": "integer", "description": "最短旅遊天數（1..60）"},
                        "max_days": {"type": "integer", "description": "最長旅遊天數（1..60）"},
                        "include_stay_band": {
                            "type": "boolean",
                            "description": "是否疊加住宿 P50 行情算總淨省金額（預設 true）",
                        },
                    },
                    "required": ["origin", "destination", "anchor_date", "anchor_side", "min_days", "max_days"],
                },
            },
        },
        "impl": anchor_flex_scan,
        "label": "彈性天數票價掃描",
        "mutating": False,
    }
]
