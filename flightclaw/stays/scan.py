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

import re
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
                                        cell.adults, rooms=1, source=source,
                                        city_code=cell.city_code)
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
        band.day_bucket = store.classify_day_bucket(cell.city_code, cell.checkin, cell.nights)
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

def _materialise(pairs, checkin: str, nights: int, adults: int,
                 persist: bool) -> tuple[list[dict], list[float]]:
    """Provider pairs → the {property, quote} rows the scorer and UI read.

    Shared by the city search and the by-name search so a price stored by one
    is the same row the other reads back: the property identity and the quote
    history are what make 追蹤 mean anything (§1.2), and having two writers with
    slightly different shapes is how that quietly stops being true.
    """
    candidates: list[dict] = []
    prices: list[float] = []
    for prop, quote in pairs:
        content = None
        if persist:
            store.upsert_property(prop)
            stored = store.record_property_quote(quote, checkin, nights, adults,
                                                 source="live_search",
                                                 city_code=prop.city_code)
            record = store.get_property(prop.id)
            content = store.get_property_content(prop.id)
        else:
            stored = {
                "price": quote.price, "currency": quote.currency,
                "price_twd": quote.price, "tax_included": quote.tax_included,
                "refundable": quote.refundable, "breakfast": quote.breakfast,
                "free_cancel_until": quote.free_cancel_until,
                "smoking": providers._norm_term(quote.smoking),
                "bed_type": providers._norm_term(quote.bed_type),
                "bath_type": providers._norm_term(quote.bath_type),
                "terms_hash": quote.terms_hash(),
                "day_bucket": store.classify_day_bucket(prop.city_code, checkin, nights),
                "provider": quote.provider, "is_demo": quote.provider == "demo",
                "room_type": quote.room_type,
            }
            matched_brand = scoring.match_brand(prop.name, prop.name_en)
            record = {
                "id": prop.id, "provider": prop.provider,
                "provider_id": prop.provider_id, "name": prop.name,
                "name_en": prop.name_en, "city_code": prop.city_code,
                "stars": prop.stars, "rating": prop.rating,
                "review_count": prop.review_count, "lat": prop.lat, "lon": prop.lon,
                "deep_link": prop.deep_link, "photo_url": prop.photo_url,
                "location": prop.location, "distance": prop.distance,
                "brand_tier": prop.brand_tier or (matched_brand["brand_tier"] if matched_brand else None),
                "opened_year": prop.opened_year, "renovated_year": prop.renovated_year,
                "room_sqm": prop.room_sqm, "canonical_key": prop.canonical_key,
                "is_demo": prop.provider == "demo",
                "area_id": None, "area_name": None, "hub_station": None, "walk_min": None,
            }
        if prop.amenities:
            record["amenities"] = prop.amenities
        elif content and content.get("amenities"):
            record["amenities"] = content["amenities"]
        if content and content.get("red_flags"):
            record["red_flags"] = content["red_flags"]
        # Booking's search card already knows the neighborhood and distance.
        # Keep these response-scoped: they can vary with the searched city and
        # should not be mistaken for durable property identity.
        if persist:
            record["location"] = prop.location
            record["distance"] = prop.distance
        candidates.append({"property": record, "quote": stored, "content": content})
        if stored.get("price_twd") or stored.get("price"):
            prices.append(stored.get("price_twd") or stored["price"])
    return candidates, prices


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

    candidates, prices = _materialise(pairs, checkin, nights, adults, persist)

    day_bucket = store.classify_day_bucket(city_code, checkin, nights)
    band = None
    if prices:
        tier = spec_tier(spec)
        computed = build_band(city_code, checkin, nights, adults, tier, prices,
                          currency=settings.currency(), provider=provider.name,
                          area_id=area_id, day_bucket=day_bucket)
        band = store.record_band(computed) if persist else store.band_payload(computed)

    ranked = scoring.rank(candidates, band, spec, limit=limit)
    # Rich galleries live in a separate, on-demand cache. Reattach only an
    # existing cache; search must never fan out into a browser scrape.
    for entry in ranked.get("results", []):
        content = entry.pop("content", None)
        prop = entry.get("property") or {}
        if content and content.get("images"):
            prop["images"] = content["images"]
    return {
        "city_code": city_code,
        "city_name": cities.name(city_code),
        "area_id": area_id,
        "checkin": checkin,
        "nights": nights,
        "adults": adults,
        "day_bucket": day_bucket,
        "profile": profile["name"],
        "spec": spec,
        "provider": provider.name,
        "band": band,
        "fetched": len(candidates),
        **ranked,
    }


# 名稱比對用：Booking 的卡片名字與人打的字幾乎不會逐字相同 ——
# 「Kyostay Iroha 東山」對上「KyoStay 伊呂波・東山本館」，差的是空白、中點與大小寫。
_NAME_NOISE = re.compile(r"[\s\-‧・·,，.。'’\"“”()（）&]+")
# 一個 token 命中就算 0.6；門檻放在 0.3，等於「兩個字裡對到一個」也還算數。
# 寧可多列一間讓人自己看，也不要把他指名的那間默默丟掉。
NAME_MATCH_FLOOR = 0.3

# 不具識別力的字。實測 2026-09-04：「Hotel Granvia Kyoto」不加這層，會把
# 「Hotel Route Inn Kyoto Kameoka」「hotel bolam kyoto」都算成 0.4 的「名稱符合」——
# 對到的只是 hotel 跟 kyoto。搜尋城市的名字也一起排除：這座城市裡每一間都有它。
_GENERIC_NAME_TOKENS = frozenset({
    "hotel", "hotels", "inn", "resort", "hostel", "house", "ryokan", "stay",
    "the", "and", "by", "at", "de", "no",
    "飯店", "酒店", "旅館", "旅店", "民宿", "公寓", "旅舍", "會館", "本館", "別館",
})


def _normalise_name(text: str) -> str:
    return _NAME_NOISE.sub("", (text or "").lower())


def name_match_score(query: str, name: str,
                     generic: frozenset[str] = frozenset()) -> float:
    """0–1，多像。用來排序與決定「有沒有找到你說的那間」，不用來排除。

    `generic` 是這次搜尋額外要當成雜訊的字（城市名），由呼叫端給 ——
    名字比對這件事本身不該知道有城市這回事。
    """
    q, n = _normalise_name(query), _normalise_name(name)
    if not q or not n:
        return 0.0
    if q == n:
        return 1.0
    if q in n or n in q:
        return 0.9
    noise = _GENERIC_NAME_TOKENS | generic
    tokens = [t for t in (_normalise_name(t) for t in query.split())
              if t and t not in noise]
    if not tokens:
        return 0.0
    return 0.6 * sum(1 for t in tokens if t in n) / len(tokens)


def _city_tokens(city_code: str) -> frozenset[str]:
    """城市自己的名字（中文與英文），在這座城市的搜尋裡不具識別力。"""
    out = set()
    for value in (cities.name(city_code), (cities.get(city_code) or {}).get("name_en")):
        token = _normalise_name(value or "")
        if token:
            out.add(token)
    return frozenset(out)


# 本地認得的門檻比 NAME_MATCH_FLOOR 高很多：直接跳過搜尋、認定就是這一間，
# 錯的代價是報一間他沒問的飯店的價格。0.9 = 完全相同或一個包含另一個。
LOCAL_MATCH_FLOOR = 0.9


def known_property(query: str, city_code: str) -> dict | None:
    """查過或追過的那間，就不用再讓 Booking 的搜尋框猜一次。

    這條路存在是因為一個實測到的限制：Booking 的 `ss` 對中文飯店名幾乎認不出來
    （「京都皇家花園飯店 梅小路」回傳的是完全無關的旅館），而這個工具存下來的名字
    正好都是中文。已經在庫裡的物件有 provider_id，可以直接開它的飯店頁 ——
    那也是比搜尋卡更權威的一頁（房型人數、餐食、可退條款都在上面）。
    """
    generic = _city_tokens(city_code)
    best, best_score = None, 0.0
    for row in store.list_properties(city_code):
        score = max(name_match_score(query, row.get("name") or "", generic),
                    name_match_score(query, row.get("name_en") or "", generic))
        if score >= LOCAL_MATCH_FLOOR and score > best_score:
            best, best_score = row, score
    return best


def _property_from_row(row: dict) -> providers.Property:
    return providers.Property(
        provider=row["provider"], provider_id=row["provider_id"],
        name=row["name"], city_code=row["city_code"], name_en=row.get("name_en"),
        stars=row.get("stars"), rating=row.get("rating"),
        review_count=row.get("review_count"), lat=row.get("lat"), lon=row.get("lon"),
        deep_link=row.get("deep_link"), photo_url=row.get("photo_url"))


def _quote_known(row: dict, checkin: str, nights: int, adults: int):
    """已知物件 → 直接問它的房價頁。

    回 None 只有一個意思：這個來源現在用不上（沒開、或答不了單一物件報價），
    請走搜尋那條路。查得到但沒有可訂房型會回空 list ——「這間這幾天沒房」是個
    答案，不是失敗，再花一次渲染去搜同一間拿回來的只會是同一件事。
    """
    provider = providers.get(row["provider"])
    if provider is None or providers.PROPERTY_QUOTE not in provider.capabilities:
        return None
    if provider not in providers.enabled():
        return None
    quote = provider.property_quote(row["provider_id"], checkin, nights, adults)
    return [(_property_from_row(row), quote)] if quote else []


def search_by_name(query: str, city_code: str, checkin: str, nights: int,
                   adults: int = 2, profile_name: str | None = None,
                   limit: int = 9, persist: bool = True) -> dict:
    """指名搜尋：使用者說了旅館名字，就去找那一間。

    跟 `search()` 有兩個刻意的不同，兩個都來自「他已經指定了」這件事：

      * **偏好不當篩選器。** 城市搜尋要從幾十間裡挑，所以預算／評分是必要的
        減法；指名搜尋只有一個答案，把它以 7.9 分或超預算為由排掉，畫面就變成
        「查無此飯店」——那是錯的訊息。偏好在這裡只影響排序理由。
      * **先問自己認不認得。** 查過或追過的那間直接開它的房價頁（known_property），
        跳過 Booking 搜尋框對中文名的猜測，也拿到房型層級的條款。
      * **不另外抓價格帶。** 一次 Booking 渲染 30–60 秒，為了「這間貴不貴」再掃
        一次整個城市不划算。改用同一組 (城市, 入住, 晚數, 人數) 已存的帶子；沒有
        就沒有，UI 本來就會顯示樣本不足。要帶子的人去跑城市搜尋，那趟會補上。

    回傳形狀與 `search()` 相同（多一個 `query` 與每筆的 `name_match`），
    所以候選卡、追蹤按鈕、畫廊全部沿用同一個 renderer。
    """
    query = (query or "").strip()
    if not query:
        raise ValueError("請給旅館名稱")
    profile = store.get_profile(profile_name)
    spec = dict(profile["spec"])
    adults = adults or spec.get("adults") or settings.stay_adults()
    known = known_property(query, city_code)
    with usage.default_attribute("stay_search", city_code):
        pairs = _quote_known(known, checkin, nights, adults) if known else None
        via_known = pairs is not None
        provider_name = known["provider"] if via_known else None
        if pairs is None:
            # 只有真的要用名字去搜時才要求 NAME_SEARCH：認得的那間走房價頁，
            # 一個只會 PROPERTY_QUOTE 的來源也答得出來。
            provider = _provider_for(providers.NAME_SEARCH)
            provider_name = provider.name
            pairs = provider.search_by_name(query, city_code, checkin, nights,
                                            adults, limit=max(limit, 12),
                                            currency=settings.currency())

    candidates, _prices = _materialise(pairs, checkin, nights, adults, persist)
    band = store.latest_band(city_code, checkin, nights, adults)
    usable_band = band if band and band.get("usable") else None

    generic = _city_tokens(city_code)
    scored = []
    for order, entry in enumerate(candidates):
        content = entry.pop("content", None)
        match = name_match_score(query, entry["property"].get("name") or "", generic)
        detail = scoring.score(entry["property"], entry["quote"], usable_band, spec, content=content)
        reasons = list(detail["reasons"])
        if match >= NAME_MATCH_FLOOR:
            reasons.insert(0, f"名稱符合你搜尋的「{query}」")
        if content and content.get("images"):
            entry["property"]["images"] = content["images"]
        scored.append({**entry, **detail, "name_match": round(match, 3),
                       "_order": order, "reasons": reasons})

    # 名稱相符優先，其餘照來源自己的排序 —— 不是照價格。名字查詢下，來源把哪一間
    # 放第一張卡是它對「你說的是哪間」的回答，用價格重排會把那個資訊丟掉。
    scored.sort(key=lambda item: (-item["name_match"], item["_order"]))
    matched = [item for item in scored if item["name_match"] >= NAME_MATCH_FLOOR]
    results = (matched or scored)[:limit]

    # 一間都沒對上時，來源的第一張卡仍然是它對這個名字的答案。實測 2026-09-04：
    # 查英文「Hotel Granvia Kyoto」，zh-tw 頁回的是「京都格蘭比亞大酒店」——
    # 同一間飯店，逐字比對永遠 0 分。所以標出來讓使用者自己認，但不假裝是命中。
    provider_pick = None
    if not matched and results and not via_known:
        provider_pick = results[0]["property"]["name"]
        results[0]["reasons"].insert(0, f"訂房來源把它排在「{query}」的第一個結果")
    for item in results:
        item.pop("_order", None)

    return {
        "mode": "name",
        "query": query,
        "city_code": city_code,
        "city_name": cities.name(city_code),
        "area_id": None,
        "checkin": checkin,
        "nights": nights,
        "adults": adults,
        "day_bucket": store.classify_day_bucket(city_code, checkin, nights),
        "profile": profile["name"],
        "spec": spec,
        "provider": provider_name,
        "band": band,
        "band_used": bool(usable_band),
        # 這一趟是直接問已知物件的房價頁，還是讓來源用名字重新搜。UI 說得出
        # 差別，使用者才知道「只回一間」是精準命中，不是搜尋壞掉。
        "via_known_property": via_known,
        # 沒有名稱命中時，來源自己排第一的那間叫什麼。UI 用它問使用者
        # 「是這間嗎」，而不是靜靜地列一排看起來像命中的卡片。
        "provider_pick": provider_pick,
        "fetched": len(candidates),
        "matched": len(matched),
        "results": results,
        # 指名搜尋不做減法，所以這兩欄永遠是空的 —— 留著是因為前端的
        # renderer 兩種搜尋共用，少一個 key 就多一段 undefined 判斷。
        "rejected_count": 0,
        "rejected_reasons": [],
        "unverifiable": [],
    }


def spec_tier(spec: dict) -> str:
    return store.tier_key(spec.get("min_stars"), spec.get("min_rating"))
