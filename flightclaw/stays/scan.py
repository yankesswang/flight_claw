"""Demand-driven stay refresh, budgeted — stays have no全球盲掃 version.

The flight scan gets away with sweeping 98 destinations because the grid is
one dimension: (origin, dest, date). Stays add two more, and the arithmetic
stops being survivable on a home IP:

    城市 × checkin × 晚數 × 人數 × 條件組
    12   × 365     × 3     × 1    × 1      ≈ 13,000 lookups/day

So the demand-driven scheduling that DESIGN-watch-architecture.md schedules for
P2 on the flight side is a *precondition* here, not an improvement. The demand
signal already exists and needs no new user input: `tracked_flights` is a list
of trips this person has declared an interest in. Every (city, checkin,
checkout) it contains is worth a stay lookup; nothing else is.

    677 real tracked flights → ~400–600 distinct trips → tiered → ~150/day

Freshness is tiered for a stay-specific reason: a band is a summary of dozens
of hotels and barely moves week to week, while a booking sitting inside its
free-cancellation window is money on the table every single day. So bands are
weekly and pinned-with-a-booking is daily and first in the queue.

Nothing here is silent. What the budget cuts is logged and returned, because a
truncated run that renders as 「住宿沒資料」 is indistinguishable from a broken
source — the exact confusion source_health was built to end.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from . import providers, scoring, store
from .providers import build_band
from .http_util import HttpError

try:
    from .. import cities, settings, source_health, usage
    from ..database import StayPropertyQuote, StayQuote, TrackedFlight, get_session
except ImportError:  # package loaded as top-level `stays`, parent on sys.path
    import cities
    import settings
    import source_health
    import usage
    from database import StayPropertyQuote, StayQuote, TrackedFlight, get_session

BAND = "band"
PROPERTY = "property"


@dataclass
class Cell:
    """One unit of stay work, deduplicated across everything that wants it."""

    kind: str                    # band | property
    city_code: str
    checkin: str
    nights: int
    adults: int
    area_id: str | None = None
    property_id: str | None = None
    tier_key: str | None = None
    track_ids: list[str] = field(default_factory=list)
    booked: bool = False
    source: str = "flight"       # flight | track

    def key(self) -> tuple:
        return (self.kind, self.city_code, self.area_id, self.property_id,
                self.checkin, self.nights, self.adults)

    def label(self) -> str:
        where = cities.name(self.city_code)
        if self.area_id:
            area = cities.area(self.area_id)
            if area:
                where = f"{where} {area['name']}"
        what = "釘選" if self.kind == PROPERTY else "價格帶"
        return f"{where} {self.checkin} +{self.nights}晚 {what}"


def _today() -> date:
    return datetime.now(timezone.utc).date()


# ---------- freshness ----------

def refresh_interval_days(cell: Cell, days_to_checkin: int) -> int:
    """How often this cell is worth re-asking.

    Deliberately different from the flight tiers. A pinned property inside its
    free-cancellation window is checked daily however far out it is, because
    that is precisely the window in which a rebook is still free — the whole
    point of watching it.
    """
    if cell.kind == PROPERTY:
        if cell.booked:
            return 1
        if days_to_checkin <= 14:
            return 1
        if days_to_checkin <= 60:
            return 2
        return 4
    if days_to_checkin <= 14:
        return 1
    if days_to_checkin <= 60:
        return 3
    if days_to_checkin <= 180:
        return 7
    return 14


def last_fetched(cell: Cell) -> datetime | None:
    with get_session() as session:
        if cell.kind == PROPERTY:
            row = (session.query(StayPropertyQuote.fetched_at)
                   .filter(StayPropertyQuote.property_id == cell.property_id,
                           StayPropertyQuote.checkin == cell.checkin,
                           StayPropertyQuote.nights == cell.nights,
                           StayPropertyQuote.adults == cell.adults)
                   .order_by(StayPropertyQuote.fetched_at.desc()).first())
        else:
            query = (session.query(StayQuote.fetched_at)
                     .filter(StayQuote.city_code == cell.city_code,
                             StayQuote.checkin == cell.checkin,
                             StayQuote.nights == cell.nights,
                             StayQuote.adults == cell.adults))
            query = (query.filter(StayQuote.area_id == cell.area_id)
                     if cell.area_id else query.filter(StayQuote.area_id.is_(None)))
            row = query.order_by(StayQuote.fetched_at.desc()).first()
    if not row or not row[0]:
        return None
    value = row[0]
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def is_due(cell: Cell, today: date | None = None) -> tuple[bool, str]:
    today = today or _today()
    try:
        days_to_checkin = (date.fromisoformat(cell.checkin) - today).days
    except ValueError:
        return False, "入住日格式無效"
    if days_to_checkin < 0:
        return False, "入住日已過"
    # Hotels for a date two years out are usually not loaded yet. Same call as
    # the flight side's on-sale horizon: an empty answer there is 「尚未開賣」,
    # not a failure, and hammering it teaches you nothing.
    if days_to_checkin > 400:
        return False, "尚未開放訂房"
    previous = last_fetched(cell)
    if previous is None:
        return True, "從未查過"
    age_days = (datetime.now(timezone.utc) - previous).total_seconds() / 86400
    interval = refresh_interval_days(cell, days_to_checkin)
    if age_days >= interval:
        return True, f"上次 {age_days:.1f} 天前，間隔 {interval} 天"
    return False, f"{age_days:.1f} 天前才查過（間隔 {interval} 天）"


# ---------- demand ----------

def demand_cells(today: date | None = None) -> list[Cell]:
    """Every stay lookup something actually wants, deduplicated.

    Two sources, and the second is the one that makes this cheap: a tracked
    flight is a declared trip, so its (destination, depart, return) is already
    the stay cell. No new user input, no blind sweep.
    """
    today = today or _today()
    merged: dict[tuple, Cell] = {}

    def add(cell: Cell):
        existing = merged.get(cell.key())
        if existing is None:
            merged[cell.key()] = cell
            return
        existing.track_ids.extend(cell.track_ids)
        existing.booked = existing.booked or cell.booked
        if cell.source == "track":
            existing.source = "track"

    booked_ids = {b["stay_track_id"] for b in store.active_bookings()}
    for track in store.list_tracks():
        if track["paused"]:
            continue
        add(Cell(
            kind=PROPERTY if track["kind"] == "property" else BAND,
            city_code=track["city_code"],
            checkin=track["checkin"],
            nights=track["nights"],
            adults=track["adults"],
            area_id=track["area_id"],
            property_id=track["property_id"],
            tier_key=track["tier_key"],
            track_ids=[track["id"]],
            booked=track["id"] in booked_ids,
            source="track",
        ))

    adults = settings.stay_adults()
    with get_session() as session:
        rows = (
            session.query(TrackedFlight.destination, TrackedFlight.date,
                          TrackedFlight.return_date)
            .filter(TrackedFlight.return_date.isnot(None),
                    TrackedFlight.return_date != "",
                    # The 56k '-OW' rows are the crawler's own cache, not a
                    # declared trip. Treating them as demand would put the
                    # whole world back in the queue.
                    ~TrackedFlight.id.like("%-OW"))
            .distinct()
            .all()
        )
    for destination, depart, ret in rows:
        city = cities.for_airport(destination)
        if not city:
            continue
        try:
            nights = store.nights_between(depart, ret)
        except ValueError:
            continue
        if nights <= 0 or nights > 30:
            continue
        add(Cell(kind=BAND, city_code=city, checkin=depart, nights=nights,
                 adults=adults, tier_key=store.DEFAULT_TIER, source="flight"))

    return list(merged.values())


def _priority(cell: Cell, today: date) -> tuple:
    """Booked first, then pinned, then nearest check-in.

    A booking inside its cancellation window is the only cell where a missed
    day can cost real money, so it outranks everything regardless of date.
    """
    try:
        days = (date.fromisoformat(cell.checkin) - today).days
    except ValueError:
        days = 9999
    return (0 if cell.booked else (1 if cell.kind == PROPERTY else 2), days)


def plan(today: date | None = None, budget: int | None = None) -> dict:
    """Today's queue, plus exactly what the budget left out.

    `skipped_for_budget` is returned and logged rather than dropped: a
    truncated run that just shows less data reads as 「這裡沒有住宿」, and the
    user has no way to tell that from a broken source.
    """
    today = today or _today()
    budget = settings.stay_daily_call_budget() if budget is None else budget
    due, held = [], []
    for cell in demand_cells(today):
        ok, reason = is_due(cell, today)
        (due if ok else held).append((cell, reason))
    due.sort(key=lambda item: _priority(item[0], today))
    queue = [cell for cell, _ in due[:budget]] if budget else []
    dropped = [cell for cell, _ in due[budget:]] if budget else [c for c, _ in due]
    return {
        "queue": queue,
        "skipped_for_budget": dropped,
        "not_due": [{"cell": cell.label(), "reason": reason} for cell, reason in held],
        "budget": budget,
        "due_total": len(due),
    }


# ---------- fetching ----------

def _provider_for(capability: str):
    provider = providers.first_for(capability)
    if provider is None:
        raise providers.ProviderUnconfigured(
            f"沒有任何已設定的住宿來源支援「{providers.CAPABILITY_LABELS.get(capability, capability)}」"
        )
    return provider


def refresh_cell(cell: Cell, source: str = "stay_check") -> dict:
    """Fetch and store one cell. Never raises; classifies instead.

    Same contract as scan_ops.refresh_flight: a failure writes nothing, so the
    last good price survives, and the category says whether to retry, wait or
    stop asking.
    """
    outcome = {"cell": cell.label(), "kind": cell.kind, "ok": False,
               "category": source_health.ERROR, "message": None, "provider": None}
    try:
        if cell.kind == PROPERTY:
            provider_name, _, provider_id = (cell.property_id or "").partition(":")
            provider = providers.get(provider_name)
            if provider is None or not provider.configured():
                outcome["message"] = f"來源 {provider_name} 未設定"
                return outcome
            outcome["provider"] = provider.name
            quote = provider.property_quote(provider_id, cell.checkin, cell.nights,
                                            cell.adults, rooms=1,
                                            currency=settings.currency())
            if quote is None:
                outcome.update(category=source_health.NO_FLIGHTS, ok=False,
                               message="這個日期沒有可訂房型")
                source_health.record_failure(provider.name, source_health.NO_FLIGHTS)
                return outcome
            store.record_property_quote(quote, cell.checkin, cell.nights,
                                        cell.adults, rooms=1, source=source)
            outcome.update(ok=True, category=source_health.OK, price=quote.price)
            source_health.record_ok(provider.name)
            return outcome

        provider = _provider_for(providers.CITY_BAND)
        outcome["provider"] = provider.name
        band = provider.city_band(cell.city_code, cell.checkin, cell.nights,
                                  cell.adults, cell.tier_key or store.DEFAULT_TIER,
                                  cell.area_id, currency=settings.currency())
        if band is None or not band.sample_count:
            outcome.update(category=source_health.NO_FLIGHTS,
                           message="這個城市/日期沒有回傳任何房價")
            source_health.record_failure(provider.name, source_health.NO_FLIGHTS)
            return outcome
        stored = store.record_band(band)
        outcome.update(ok=True, category=source_health.OK, p50=band.p50,
                       samples=band.sample_count, usable=stored["usable"])
        source_health.record_ok(provider.name)
        return outcome
    except providers.ProviderUnconfigured as exc:
        outcome["message"] = str(exc)
        return outcome
    except HttpError as exc:
        outcome.update(category=exc.category, message=str(exc))
        if outcome["provider"]:
            source_health.record_failure(outcome["provider"], exc.category, str(exc))
        return outcome
    except Exception as exc:  # noqa: BLE001
        outcome.update(category=source_health.classify_exception(exc), message=str(exc))
        if outcome["provider"]:
            source_health.record_failure(outcome["provider"], outcome["category"], str(exc))
        return outcome


# The most a single "fill this screen" request may queue. The visible top-50
# combos are a real, bounded demand signal — the user is looking at them — but
# an unbounded fill would let one toggle spend the whole day's budget, and the
# failure would look like 「住宿沒資料」 rather than 「額度用完了」.
MAX_FILL_CELLS = 40


def cells_from_specs(specs: list[dict]) -> list[Cell]:
    """Build cells from an explicit request (city/checkin/nights), deduplicated.

    Used by the calendar's 補齊 action. Deliberately separate from demand_cells:
    that one answers 「什麼是我真的在追的」, this one answers 「使用者現在正在看
    什麼」. Conflating them would put the whole scan window back in the nightly
    queue, which is exactly the combinatorial explosion §6 refuses.
    """
    seen: dict[tuple, Cell] = {}
    for spec in specs or []:
        city = (spec.get("city") or spec.get("city_code") or "").upper()
        checkin = spec.get("checkin")
        try:
            nights = int(spec.get("nights") or 0)
            adults = int(spec.get("adults") or settings.stay_adults())
        except (TypeError, ValueError):
            continue
        if not city or not checkin or nights <= 0 or nights > 30:
            continue
        cell = Cell(kind=BAND, city_code=city, checkin=checkin, nights=nights,
                    adults=adults, tier_key=store.DEFAULT_TIER, source="screen")
        seen.setdefault(cell.key(), cell)
    return list(seen.values())


def run_cells(cells: list[Cell], progress=None) -> dict:
    """Fetch an explicit list, skipping any that are already fresh."""
    queue, fresh = [], 0
    for cell in cells[:MAX_FILL_CELLS]:
        due, _ = is_due(cell)
        if due:
            queue.append(cell)
        else:
            fresh += 1
    ok = empty = failed = 0
    failures = []
    for index, cell in enumerate(queue, 1):
        if progress:
            progress(index, len(queue), cell.label())
        outcome = refresh_cell(cell, source="screen_fill")
        if outcome["ok"]:
            ok += 1
        elif outcome["category"] in (source_health.NO_FLIGHTS, source_health.NOT_ON_SALE):
            empty += 1
        else:
            failed += 1
            failures.append({"cell": outcome["cell"], "category": outcome["category"],
                             "message": outcome["message"]})
    return {"ok": ok, "empty": empty, "failed": failed, "already_fresh": fresh,
            "planned": len(queue), "dropped": max(0, len(cells) - MAX_FILL_CELLS),
            "failures": failures}


def run(today: date | None = None, budget: int | None = None,
        progress=None) -> dict:
    """Execute today's plan. Returns a summary shaped like a JobRun row."""
    today = today or _today()
    planned = plan(today, budget)
    ok = failed = empty = 0
    failures = []
    # 排程跑的每一次查價都歸到 `stay_scan`。這是花費頁上「我沒動它，錢還是在
    # 流」的那一條 —— 跟使用者自己按搜尋分開才看得出來。
    for index, cell in enumerate(planned["queue"], 1):
        if progress:
            progress(index, len(planned["queue"]), cell.label())
        with usage.attribute("stay_scan", cell.city_code):
            outcome = refresh_cell(cell)
        if outcome["ok"]:
            ok += 1
        elif outcome["category"] in (source_health.NO_FLIGHTS, source_health.NOT_ON_SALE):
            empty += 1
        else:
            failed += 1
            failures.append({"cell": outcome["cell"], "category": outcome["category"],
                             "message": outcome["message"]})
    return {
        "ok": ok,
        "empty": empty,
        "failed": failed,
        "planned": len(planned["queue"]),
        "due_total": planned["due_total"],
        "skipped_for_budget": [c.label() for c in planned["skipped_for_budget"]],
        "budget": planned["budget"],
        "failures": failures,
    }


# ---------- live search ----------

def search(city_code: str, checkin: str, nights: int, adults: int = 2,
           area_id: str | None = None, profile_name: str | None = None,
           limit: int = 12, persist: bool = True,
           overrides: dict | None = None) -> dict:
    """One live search, filtered and ranked by the profile. Used by UI and agent.

    `persist` stores what came back, so a search doubles as a band observation
    — the cheapest possible way to accumulate the history the advice engine
    needs, and the reason a new install is not blank for a week.
    """
    profile = store.get_profile(profile_name)
    spec = dict(profile["spec"])
    # A one-off constraint from the chat ("三千以內") overlays the saved
    # profile rather than replacing it: the user stated a budget, not a whole
    # new definition of what they find acceptable.
    for key, value in (overrides or {}).items():
        if value is None:
            continue
        if key == "budget_nightly":
            budget = dict(spec.get("budget_nightly") or {})
            budget["max"] = value
            budget.setdefault("target", value)
            spec["budget_nightly"] = budget
        else:
            spec[key] = value
    adults = adults or spec.get("adults") or settings.stay_adults()
    provider = _provider_for(providers.PROPERTY_QUOTE)
    # 只有這一行會出去花錢。用 default_attribute 而不是 attribute：同一個函式也是
    # AI 助理的工具之一，那一次該算在對話頭上，不該被這裡蓋掉。
    with usage.default_attribute("stay_search", city_code):
        pairs = provider.properties(city_code, checkin, nights, adults, area_id,
                                    limit=max(limit * 4, 40), currency=settings.currency())

    candidates = []
    prices = []
    for prop, quote in pairs:
        if persist:
            store.upsert_property(prop)
            stored = store.record_property_quote(quote, checkin, nights, adults,
                                                 source="live_search")
        else:
            stored = {
                "price": quote.price, "currency": quote.currency,
                "price_twd": quote.price, "tax_included": quote.tax_included,
                "refundable": quote.refundable, "breakfast": quote.breakfast,
                "free_cancel_until": quote.free_cancel_until,
                "provider": quote.provider, "is_demo": quote.provider == "demo",
                "room_type": quote.room_type,
            }
        record = store.get_property(prop.id) if persist else {
            "id": prop.id, "name": prop.name, "city_code": prop.city_code,
            "stars": prop.stars, "rating": prop.rating,
            "review_count": prop.review_count, "lat": prop.lat, "lon": prop.lon,
            "deep_link": prop.deep_link, "photo_url": prop.photo_url,
            "location": prop.location, "distance": prop.distance,
            "is_demo": prop.provider == "demo",
            "area_id": None, "area_name": None, "hub_station": None, "walk_min": None,
        }
        # Booking's search card already knows the neighborhood and distance.
        # Keep these response-scoped: they can vary with the searched city and
        # should not be mistaken for durable property identity.
        if persist:
            record["location"] = prop.location
            record["distance"] = prop.distance
        candidates.append({"property": record, "quote": stored})
        if stored.get("price_twd") or stored.get("price"):
            prices.append(stored.get("price_twd") or stored["price"])

    band = None
    if prices:
        tier = spec_tier(spec)
        computed = build_band(city_code, checkin, nights, adults, tier, prices,
                          currency=settings.currency(), provider=provider.name,
                          area_id=area_id)
        band = store.record_band(computed) if persist else store.band_payload(computed)

    ranked = scoring.rank(candidates, band, spec, limit=limit)
    # Rich galleries live in a separate, on-demand cache. Reattach only an
    # existing cache and only after ranking; search must never fan out into a
    # browser scrape for every candidate.
    if persist:
        for entry in ranked.get("results", []):
            prop = entry.get("property") or {}
            content = store.get_property_content(prop.get("id")) if prop.get("id") else None
            if content and content.get("images"):
                prop["images"] = content["images"]
    return {
        "city_code": city_code,
        "city_name": cities.name(city_code),
        "area_id": area_id,
        "checkin": checkin,
        "nights": nights,
        "adults": adults,
        "profile": profile["name"],
        "spec": spec,
        "provider": provider.name,
        "band": band,
        "fetched": len(candidates),
        **ranked,
    }


def spec_tier(spec: dict) -> str:
    return store.tier_key(spec.get("min_stars"), spec.get("min_rating"))
