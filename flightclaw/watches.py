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
from datetime import datetime, timedelta, timezone
from statistics import median
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import and_, func, or_

try:
    from . import airports, settings
    from .database import Airport, AlertLog, FlightWatch, PriceHistory, TrackedFlight, get_session
    from .flight_links import search_results_url
except ImportError:
    import airports
    import settings
    from database import Airport, AlertLog, FlightWatch, PriceHistory, TrackedFlight, get_session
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
        for value in (self.start, self.end):
            if value:
                parsed = datetime.strptime(value, "%Y-%m-%d")
                if parsed.strftime("%Y-%m-%d") != value:
                    raise ValueError("日期格式須為 YYYY-MM-DD")
        if self.start and self.end < self.start:
            raise ValueError("結束日期不可早於起始日期")
        if self.mode == "targeted" and not (self.countries or self.destinations or self.start):
            raise ValueError("指定條件追蹤至少需要國家、目的地或日期區間")
        return self


def list_watches():
    with get_session() as session:
        return [{"id": r.id, "countries": [], **json.loads(r.spec_json)} for r in
                session.query(FlightWatch).order_by(FlightWatch.created_at, FlightWatch.id).all()]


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
                             PriceHistory.airline, PriceHistory.source).join(ranked, ranked.c.id == PriceHistory.id).filter(
            ranked.c.n == 1).order_by(PriceHistory.timestamp, PriceHistory.id).all()
        by_id = defaultdict(list)
        for row in rows:
            if _price(row) is not None:
                by_id[row.flight_id].append(row)
        flights = session.query(TrackedFlight).filter(TrackedFlight.id.in_(eligible)).all()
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
                "booking_url": search_results_url(flight.origin, flight.destination, flight.date,
                                                   flight.return_date, "TWD"),
            })
        return cards


def matches(watch, card):
    return (card["origin"] == watch["origin"]
            and (not watch.get("countries") or card["country"] in watch["countries"])
            and (not watch["destinations"] or card["destination"] in watch["destinations"])
            and (not watch["start"] or watch["start"] <= card["date"] <= watch["end"]
                 and (card["return_date"] or card["date"]) <= watch["end"])
            and (watch["trip_type"] == "any" or bool(card["return_date"]) == (watch["trip_type"] == "roundtrip")))


def assess(watch, card):
    c = dict(card)
    c["preferred"] = c["destination"] in watch["preferred_destinations"]
    c["within_budget"] = watch["budget_twd"] is None or c["price_twd"] <= watch["budget_twd"]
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
        result.append({"watch": watch, "count": len(cards), "known_count": known_total,
                       "fresh_count": sum(not c["stale"] for c in cards),
                       "special_count": sum(c["special_low"] for c in cards),
                       "eligible_count": sum(c["notify_eligible"] for c in cards),
                       "destinations": sorted({c["destination"] for c in cards}),
                       "country_summary": country_summary,
                       "filtered_count": len(filtered),
                       "monthly": [{"month": m[0], **monthly[m]} for m in sorted(monthly)],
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
