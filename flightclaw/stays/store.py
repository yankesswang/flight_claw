"""Reads and writes for stay data, with the same provenance discipline as fares.

Every stored price freezes its own FX conversion (`price_twd` / `fx_rate` /
`fx_source`) for the reason fx.py already documents for flights, only more so:
hotels quote in JPY, KRW and EUR far more often than fares do, and a five-night
stay re-priced at today's rate drifts by hundreds of NT$ without anything on
screen changing.

The one rule that is enforced here rather than left to callers:
`comparable_history()` refuses to hand back quotes whose booking terms differ
from the reference quote. Tax-in versus tax-out, refundable versus not — those
are different products, and a price line that mixes them produces drops that
are not drops.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

from . import providers, scoring

try:
    from .. import cities, events, fx
    from ..database import (
        StayAlertRule, StayBooking, StayProfile, StayProperty,
        StayPropertyContent, StayPropertyQuote, StayQuote, StayTrack, get_session,
    )
except ImportError:  # package loaded as top-level `stays`, parent on sys.path
    import cities
    import events
    import fx
    from database import (
        StayAlertRule, StayBooking, StayProfile, StayProperty,
        StayPropertyContent, StayPropertyQuote, StayQuote, StayTrack, get_session,
    )

WEEKDAY_BUCKET = "weekday"
WEEKEND_EVENT_BUCKET = "weekend_event"

DEFAULT_TIER = "3star+|rating8+|double"

RULE_DEFAULTS = {
    "on_target": True,
    "on_drop_pct": 8.0,
    "on_new_low": False,
    "on_rebook": True,
    "on_cancel_deadline": True,
    "max_per_day": 1,
    "paused": False,
    "auto_archive": True,
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def nights_between(checkin: str, checkout: str) -> int:
    return max(1, (date.fromisoformat(checkout) - date.fromisoformat(checkin)).days)


def classify_day_bucket(city_code: str | None, checkin: str | None,
                        nights: int = 1) -> str:
    """Classify a stay date into `weekday` vs `weekend_event`.

    Fri (4) / Sat (5) check-ins or dates overlapping high-pressure events from
    `events.pressure()` belong to `weekend_event`; everything else is `weekday`.
    """
    if not checkin:
        return WEEKDAY_BUCKET
    try:
        checkin_date = date.fromisoformat(checkin[:10])
    except ValueError:
        return WEEKDAY_BUCKET
    if checkin_date.weekday() in (4, 5):
        return WEEKEND_EVENT_BUCKET
    if city_code:
        end_date = checkin_date + timedelta(days=max(0, (nights or 1) - 1))
        try:
            pressure = events.pressure(city_code, checkin_date.isoformat(),
                                       end_date.isoformat())
        except Exception:  # noqa: BLE001
            pressure = {}
        level = pressure.get("level")
        if level in ("stay_spike", "stay_up", "closed", "crowd", "cost"):
            return WEEKEND_EVENT_BUCKET
        if level == "draw":
            for ev in pressure.get("events") or []:
                try:
                    span_days = (date.fromisoformat(ev["date_end"]) - date.fromisoformat(ev["date_start"])).days + 1
                except (KeyError, ValueError, TypeError):
                    span_days = 999
                if ev.get("kind") == "festival" or span_days <= 25:
                    return WEEKEND_EVENT_BUCKET
    return WEEKDAY_BUCKET


def resolve_day_bucket(raw_bucket: str | None, city_code: str | None,
                       checkin: str | None, nights: int = 1) -> str:
    """Query-time fallback for historical `'all'` / `NULL` rows."""
    if raw_bucket in (WEEKDAY_BUCKET, WEEKEND_EVENT_BUCKET):
        return raw_bucket
    return classify_day_bucket(city_code, checkin, nights)


def tier_key(min_stars: float | None = 3, min_rating: float | None = 8.0,
             room: str = "double") -> str:
    """The constraint that makes two dates comparable.

    Without it a 20% swing between two check-in dates may only mean the cheap
    hostels sold out — the band would be measuring supply mix, not price.
    """
    star = f"{min_stars:g}star+" if min_stars else "any"
    rating = f"rating{min_rating:g}+" if min_rating else "anyrating"
    return f"{star}|{rating}|{room}"


# ---------- properties ----------

def upsert_property(prop: providers.Property) -> str:
    """Insert or refresh one property; returns its id.

    Area and walking time are derived here rather than by the provider, because
    they depend on this install's curated stay_areas — the same hotel is
    「難波步行 4 分」 to someone who set up Osaka areas and just 「大阪」 to
    someone who has not.
    """
    from . import entity_match

    area = cities.nearest_area(prop.city_code, prop.lat, prop.lon)
    area_id = area["id"] if area else None
    walk = cities.walk_minutes(prop.lat, prop.lon, area_id) if area_id else None
    matched_brand = scoring.match_brand(prop.name, prop.name_en)
    derived_tier = prop.brand_tier or (matched_brand["brand_tier"] if matched_brand else None)
    derived_canonical = prop.canonical_key or entity_match.canonical_key(
        prop.city_code, prop.name, prop.name_en, prop.lat, prop.lon
    )
    with get_session() as session:
        row = session.get(StayProperty, prop.id)
        if row is None:
            row = StayProperty(id=prop.id, provider=prop.provider,
                               provider_id=prop.provider_id, city_code=prop.city_code,
                               name=prop.name)
            session.add(row)
        row.name = prop.name or row.name
        row.name_en = prop.name_en or row.name_en
        row.city_code = prop.city_code
        row.area_id = area_id
        row.stars = prop.stars if prop.stars is not None else row.stars
        row.rating = prop.rating if prop.rating is not None else row.rating
        row.review_count = prop.review_count if prop.review_count is not None else row.review_count
        row.lat = prop.lat if prop.lat is not None else row.lat
        row.lon = prop.lon if prop.lon is not None else row.lon
        row.walk_min = walk if walk is not None else row.walk_min
        row.deep_link = prop.deep_link or row.deep_link
        row.photo_url = prop.photo_url or row.photo_url
        row.brand_tier = derived_tier or row.brand_tier
        if prop.opened_year is not None:
            row.opened_year = prop.opened_year
        if prop.renovated_year is not None:
            row.renovated_year = prop.renovated_year
        if prop.room_sqm is not None:
            row.room_sqm = prop.room_sqm
        row.canonical_key = derived_canonical or row.canonical_key
        session.commit()
        if prop.amenities:
            content = session.get(StayPropertyContent, row.id)
            if content is None:
                content = StayPropertyContent(property_id=row.id)
                session.add(content)
            if not content.amenities_json:
                content.amenities_json = json.dumps(prop.amenities, ensure_ascii=False)
                session.commit()
        return row.id


def get_property(property_id: str) -> dict | None:
    with get_session() as session:
        row = session.get(StayProperty, property_id)
        return serialize_property(row) if row else None


def list_properties(city_code: str | None = None,
                    limit: int | None = None) -> list[dict]:
    """Known properties, newest first. Small on purpose — this is a personal
    tool, not a hotel directory: rows only appear here after a search or a
    track put them there, so 「我認得這個名字」 can be answered in Python
    without a LIKE that would have to guess at 伊呂波／Iroha／KyoStay 的寫法。
    """
    with get_session() as session:
        query = session.query(StayProperty)
        if city_code:
            query = query.filter(StayProperty.city_code == city_code)
        query = query.order_by(StayProperty.updated_at.desc())
        if limit:
            query = query.limit(limit)
        return [serialize_property(row) for row in query.all()]


def update_property_coordinates(property_id: str, lat: float, lon: float) -> None:
    """Persist coordinates discovered on a rich property page."""
    with get_session() as session:
        row = session.get(StayProperty, property_id)
        if row is None:
            return
        row.lat = float(lat)
        row.lon = float(lon)
        area = cities.nearest_area(row.city_code, row.lat, row.lon)
        row.area_id = area["id"] if area else row.area_id
        if row.area_id:
            row.walk_min = cities.walk_minutes(row.lat, row.lon, row.area_id)
        session.commit()


def serialize_property(row: StayProperty) -> dict:
    area = cities.area(row.area_id) if row.area_id else None
    return {
        "id": row.id,
        "provider": row.provider,
        "provider_id": row.provider_id,
        "city_code": row.city_code,
        "city_name": cities.name(row.city_code),
        "area_id": row.area_id,
        "area_name": area["name"] if area else None,
        "hub_station": area["hub_station"] if area else None,
        "name": row.name,
        "name_en": row.name_en,
        "stars": row.stars,
        "rating": row.rating,
        "review_count": row.review_count,
        "lat": row.lat,
        "lon": row.lon,
        "walk_min": row.walk_min,
        "deep_link": row.deep_link,
        "photo_url": row.photo_url,
        "brand_tier": row.brand_tier,
        "opened_year": row.opened_year,
        "renovated_year": row.renovated_year,
        "room_sqm": row.room_sqm,
        "canonical_key": row.canonical_key,
        "is_demo": row.provider == "demo",
    }


# ---------- property quotes ----------

def record_property_quote(quote: providers.Quote, checkin: str, nights: int,
                          adults: int, rooms: int = 1,
                          source: str = "stay_check",
                          city_code: str | None = None) -> dict:
    conversion = fx.convert(quote.price, quote.currency)
    smoking = providers._norm_term(quote.smoking)
    bed_type = providers._norm_term(quote.bed_type)
    bath_type = providers._norm_term(quote.bath_type)
    t_hash = quote.terms_hash()
    with get_session() as session:
        resolved_city = city_code
        if not resolved_city:
            prop = session.get(StayProperty, quote.property_id)
            resolved_city = prop.city_code if prop else None
        day_bucket = classify_day_bucket(resolved_city, checkin, nights)
        row = StayPropertyQuote(
            property_id=quote.property_id,
            checkin=checkin, nights=nights, adults=adults, rooms=rooms,
            room_type=quote.room_type,
            price=quote.price, currency=quote.currency,
            price_twd=conversion.twd, fx_rate=conversion.rate,
            fx_source=conversion.fx_source,
            tax_included=_tri(quote.tax_included),
            refundable=_tri(quote.refundable),
            free_cancel_until=quote.free_cancel_until,
            breakfast=_tri(quote.breakfast),
            smoking=smoking,
            bed_type=bed_type,
            bath_type=bath_type,
            terms_hash=t_hash,
            day_bucket=day_bucket,
            provider=quote.provider, source=source, fetched_at=_now(),
        )
        session.add(row)
        session.commit()
        return serialize_quote(row)


def _tri(value: bool | None) -> int | None:
    """Keep unknown distinct from false. 「沒說」 is not 「不含稅」."""
    return None if value is None else int(bool(value))


def serialize_quote(row: StayPropertyQuote) -> dict:
    payload = {
        "id": row.id,
        "property_id": row.property_id,
        "checkin": row.checkin,
        "nights": row.nights,
        "adults": row.adults,
        "rooms": row.rooms,
        "room_type": row.room_type,
        "price": row.price,
        "currency": row.currency,
        "price_twd": row.price_twd,
        "total_twd": round(row.price_twd * row.nights * (row.rooms or 1))
        if row.price_twd else None,
        "fx_rate": row.fx_rate,
        "fx_source": row.fx_source,
        "tax_included": _bool_or_none(row.tax_included),
        "refundable": _bool_or_none(row.refundable),
        "free_cancel_until": row.free_cancel_until,
        "breakfast": _bool_or_none(row.breakfast),
        "smoking": row.smoking,
        "bed_type": row.bed_type,
        "bath_type": row.bath_type,
        "terms_hash": row.terms_hash,
        "day_bucket": row.day_bucket or "all",
        "provider": row.provider,
        "source": row.source,
        "fetched_at": row.fetched_at.isoformat() if row.fetched_at else None,
        "is_demo": row.provider == "demo",
    }
    if not payload["terms_hash"]:
        payload["terms_hash"] = providers.compute_terms_hash(payload)
    return payload


def _bool_or_none(value):
    return None if value is None else bool(value)


def latest_quote(property_id: str, checkin: str, nights: int, adults: int) -> dict | None:
    with get_session() as session:
        row = (
            session.query(StayPropertyQuote)
            .filter(StayPropertyQuote.property_id == property_id,
                    StayPropertyQuote.checkin == checkin,
                    StayPropertyQuote.nights == nights,
                    StayPropertyQuote.adults == adults)
            .order_by(StayPropertyQuote.fetched_at.desc())
            .first()
        )
        return serialize_quote(row) if row else None


def quote_history(property_id: str, checkin: str, nights: int, adults: int,
                  limit: int = 120) -> list[dict]:
    with get_session() as session:
        rows = (
            session.query(StayPropertyQuote)
            .filter(StayPropertyQuote.property_id == property_id,
                    StayPropertyQuote.checkin == checkin,
                    StayPropertyQuote.nights == nights,
                    StayPropertyQuote.adults == adults)
            .order_by(StayPropertyQuote.fetched_at.asc())
            .limit(limit)
            .all()
        )
        return [serialize_quote(row) for row in rows]


def terms_of(quote: dict | None) -> tuple:
    if not quote:
        return ()
    return (quote.get("tax_included"), quote.get("refundable"), quote.get("breakfast"))


def can_compare(a: dict | None, b: dict | None) -> bool:
    """Whether two quotes are for the same product.

    Unknown terms never match known ones. That looks strict, and it is the
    point: an aggregator's 「最低 NT$2,900」 next to your refundable,
    breakfast-included NT$3,680 is not a NT$780 saving, and telling you it is
    costs real money when you act on it.
    """
    if not a or not b:
        return False
    ta, tb = terms_of(a), terms_of(b)
    if not all(x is not None and x == y for x, y in zip(ta, tb)):
        return False
    for extra in ("smoking", "bed_type", "bath_type"):
        va = providers._norm_term(a.get(extra))
        vb = providers._norm_term(b.get(extra))
        if va is not None and vb is not None and va != vb:
            return False
    return True


def comparable_history(property_id: str, checkin: str, nights: int, adults: int,
                       reference: dict | None = None) -> list[dict]:
    """History filtered to quotes sharing the reference's booking terms."""
    rows = quote_history(property_id, checkin, nights, adults)
    if reference is None:
        reference = rows[-1] if rows else None
    if reference is None:
        return []
    return [row for row in rows if can_compare(row, reference)]


# ---------- bands ----------

def record_band(band: providers.Band) -> dict:
    conversion = fx.convert(band.p50, band.currency)
    bucket = band.day_bucket or classify_day_bucket(band.city_code, band.checkin, band.nights)
    with get_session() as session:
        row = StayQuote(
            city_code=band.city_code, area_id=band.area_id, checkin=band.checkin,
            nights=band.nights, adults=band.adults, tier_key=band.tier_key,
            p25=band.p25, p50=band.p50, p75=band.p75,
            sample_count=band.sample_count, currency=band.currency,
            p50_twd=conversion.twd, fx_rate=conversion.rate,
            fx_source=conversion.fx_source, provider=band.provider,
            day_bucket=bucket, fetched_at=_now(),
        )
        session.add(row)
        session.commit()
        return serialize_band(row)


def serialize_band(row: StayQuote) -> dict:
    try:
        from .. import settings
    except ImportError:
        import settings
    usable = row.sample_count >= settings.stay_min_band_samples()
    bucket = resolve_day_bucket(getattr(row, "day_bucket", None),
                                row.city_code, row.checkin, row.nights)
    return {
        "id": row.id,
        "city_code": row.city_code,
        "city_name": cities.name(row.city_code),
        "area_id": row.area_id,
        "checkin": row.checkin,
        "nights": row.nights,
        "adults": row.adults,
        "tier_key": row.tier_key,
        "p25": row.p25,
        "p50": row.p50,
        "p75": row.p75,
        "sample_count": row.sample_count,
        "currency": row.currency,
        "p50_twd": row.p50_twd,
        "fx_source": row.fx_source,
        "provider": row.provider,
        "day_bucket": bucket,
        "fetched_at": row.fetched_at.isoformat() if row.fetched_at else None,
        # Stored either way, drawn only when supportable — a quartile over four
        # hotels is a shape the data cannot carry.
        "usable": usable,
        "is_demo": row.provider == "demo",
    }


def band_payload(band: providers.Band) -> dict:
    """Serialise a computed band without storing it.

    The preview path (persist=False) still has to answer 「這幾天貴不貴」, and
    it must apply the same sample threshold as a stored one — a band that is
    drawable when previewed and not when saved would be the worst of both.
    """
    try:
        from .. import settings
    except ImportError:
        import settings
    conversion = fx.convert(band.p50, band.currency)
    bucket = band.day_bucket or classify_day_bucket(band.city_code, band.checkin, band.nights)
    return {
        "id": None, "city_code": band.city_code,
        "city_name": cities.name(band.city_code), "area_id": band.area_id,
        "checkin": band.checkin, "nights": band.nights, "adults": band.adults,
        "tier_key": band.tier_key, "p25": band.p25, "p50": band.p50, "p75": band.p75,
        "sample_count": band.sample_count, "currency": band.currency,
        "p50_twd": conversion.twd, "fx_source": conversion.fx_source,
        "provider": band.provider, "day_bucket": bucket,
        "fetched_at": _now().isoformat(),
        "usable": band.sample_count >= settings.stay_min_band_samples(),
        "is_demo": band.provider == "demo",
    }


def latest_band(city_code: str, checkin: str, nights: int, adults: int,
                area_id: str | None = None, tier: str | None = None) -> dict | None:
    with get_session() as session:
        query = (
            session.query(StayQuote)
            .filter(StayQuote.city_code == city_code,
                    StayQuote.checkin == checkin,
                    StayQuote.nights == nights,
                    StayQuote.adults == adults)
        )
        if area_id is not None:
            query = query.filter(StayQuote.area_id == area_id)
        if tier:
            query = query.filter(StayQuote.tier_key == tier)
        row = query.order_by(StayQuote.fetched_at.desc()).first()
        return serialize_band(row) if row else None


def bands_for_city(city_code: str, checkins: list[str], nights: int,
                   adults: int) -> dict[str, dict]:
    """Newest city-wide band per check-in date, for the calendar's cost mode.

    One query for the whole month rather than one per cell: the calendar draws
    31 cells and the tracked list draws hundreds of rows.
    """
    if not checkins:
        return {}
    with get_session() as session:
        rows = (
            session.query(StayQuote)
            .filter(StayQuote.city_code == city_code,
                    StayQuote.checkin.in_(checkins),
                    StayQuote.nights == nights,
                    StayQuote.adults == adults,
                    StayQuote.area_id.is_(None))
            .order_by(StayQuote.fetched_at.desc())
            .all()
        )
    out: dict[str, dict] = {}
    for row in rows:
        out.setdefault(row.checkin, serialize_band(row))
    return out


def recent_bands(city_code: str, tier: str, nights: int, adults: int,
                 days: int = 30, area_id: str | None = None,
                 day_bucket: str | None = None) -> list[dict]:
    """Bands captured in the last N days — the seasonal baseline for advice.

    When `day_bucket` is specified (`weekday` or `weekend_event`), filters bands
    by their resolved `day_bucket` (with query-time classification fallback for
    historical `'all'`/`NULL` rows).
    """
    cutoff = _now() - timedelta(days=days)
    with get_session() as session:
        query = (
            session.query(StayQuote)
            .filter(StayQuote.city_code == city_code,
                    StayQuote.tier_key == tier,
                    StayQuote.nights == nights,
                    StayQuote.adults == adults,
                    StayQuote.fetched_at >= cutoff)
        )
        if area_id is not None:
            query = query.filter(StayQuote.area_id == area_id)
        rows = [serialize_band(row) for row in query.all()]
    if day_bucket in (WEEKDAY_BUCKET, WEEKEND_EVENT_BUCKET):
        return [row for row in rows if row.get("day_bucket") == day_bucket]
    return rows


# ---------- tracks ----------

def make_track_id(kind: str, checkin: str, nights: int, adults: int,
                  property_id: str | None = None, city_code: str | None = None,
                  area_id: str | None = None) -> str:
    if kind == "property":
        return f"stay:{property_id}:{checkin}:{nights}:{adults}"
    scope = area_id or city_code
    return f"stayband:{scope}:{checkin}:{nights}:{adults}"


def create_track(kind: str, city_code: str, checkin: str, checkout: str,
                 adults: int, rooms: int = 1, property_id: str | None = None,
                 area_id: str | None = None, tier: str | None = None,
                 profile_name: str | None = None, target_nightly: float | None = None,
                 board: str = "住宿", flight_id: str | None = None) -> dict:
    nights = nights_between(checkin, checkout)
    track_id = make_track_id(kind, checkin, nights, adults, property_id,
                             city_code, area_id)
    with get_session() as session:
        row = session.get(StayTrack, track_id)
        created = row is None
        if created:
            row = StayTrack(id=track_id, kind=kind, city_code=city_code,
                            checkin=checkin, checkout=checkout)
            session.add(row)
        row.area_id = area_id
        row.property_id = property_id
        row.adults = adults
        row.rooms = rooms
        row.tier_key = tier or DEFAULT_TIER
        row.profile_name = profile_name
        row.target_nightly = target_nightly
        row.board = board or "住宿"
        row.flight_id = flight_id
        session.commit()
        payload = serialize_track(row)
    ensure_rule(track_id)
    payload["created"] = created
    return payload


def serialize_track(row: StayTrack) -> dict:
    area = cities.area(row.area_id) if row.area_id else None
    return {
        "id": row.id,
        "kind": row.kind,
        "city_code": row.city_code,
        "city_name": cities.name(row.city_code),
        "area_id": row.area_id,
        "area_name": area["name"] if area else None,
        "property_id": row.property_id,
        "checkin": row.checkin,
        "checkout": row.checkout,
        "nights": nights_between(row.checkin, row.checkout),
        "adults": row.adults,
        "rooms": row.rooms,
        "tier_key": row.tier_key,
        "profile_name": row.profile_name,
        "target_nightly": row.target_nightly,
        "board": row.board,
        "flight_id": row.flight_id,
        "paused": bool(row.paused),
        "added_at": row.added_at.isoformat() if row.added_at else None,
    }


def list_tracks(kind: str | None = None, board: str | None = None,
                flight_id: str | None = None) -> list[dict]:
    with get_session() as session:
        query = session.query(StayTrack)
        if kind:
            query = query.filter(StayTrack.kind == kind)
        if board:
            query = query.filter(StayTrack.board == board)
        if flight_id:
            query = query.filter(StayTrack.flight_id == flight_id)
        rows = query.order_by(StayTrack.checkin, StayTrack.id).all()
        return [serialize_track(row) for row in rows]


def get_track(track_id: str) -> dict | None:
    with get_session() as session:
        row = session.get(StayTrack, track_id)
        return serialize_track(row) if row else None


def delete_track(track_id: str) -> bool:
    with get_session() as session:
        row = session.get(StayTrack, track_id)
        if row is None:
            return False
        session.query(StayBooking).filter(StayBooking.stay_track_id == track_id).delete()
        session.query(StayAlertRule).filter(StayAlertRule.stay_track_id == track_id).delete()
        session.delete(row)
        session.commit()
        return True


def set_paused(track_id: str, paused: bool) -> bool:
    with get_session() as session:
        row = session.get(StayTrack, track_id)
        if row is None:
            return False
        row.paused = int(bool(paused))
        session.commit()
        return True


# ---------- bookings ----------

def record_booking(track_id: str, booked_price: float, currency: str | None = None,
                   free_cancel_until: str | None = None, property_id: str | None = None,
                   room_type: str | None = None, tax_included: bool | None = None,
                   breakfast: bool | None = None, confirmation_ref: str | None = None,
                   platform: str | None = None) -> dict:
    """Record what the user actually paid — the input REBOOK cannot work without.

    Kept to the shortest possible form (price + deadline) because it competes
    with 「訂完就關掉分頁」. Everything else is inherited from the pinned
    property when it is not supplied.
    """
    conversion = fx.convert(booked_price, currency or "TWD")
    with get_session() as session:
        # Re-booking the same stay supersedes the old record rather than
        # accumulating: the question is always "against what am I comparing
        # today", and two open bookings for one stay is not a real state.
        session.query(StayBooking).filter(
            StayBooking.stay_track_id == track_id,
            StayBooking.cancelled_at.is_(None),
        ).update({"cancelled_at": _now()})
        row = StayBooking(
            stay_track_id=track_id, property_id=property_id, room_type=room_type,
            booked_price=booked_price, currency=(currency or "TWD").upper(),
            booked_twd=conversion.twd, tax_included=_tri(tax_included),
            breakfast=_tri(breakfast), free_cancel_until=free_cancel_until,
            confirmation_ref=confirmation_ref, platform=platform, booked_at=_now(),
        )
        session.add(row)
        session.commit()
        return serialize_booking(row)


def serialize_booking(row: StayBooking) -> dict:
    return {
        "id": row.id,
        "stay_track_id": row.stay_track_id,
        "property_id": row.property_id,
        "room_type": row.room_type,
        "booked_price": row.booked_price,
        "currency": row.currency,
        "booked_twd": row.booked_twd,
        "tax_included": _bool_or_none(row.tax_included),
        "breakfast": _bool_or_none(row.breakfast),
        "refundable": bool(row.free_cancel_until),
        "free_cancel_until": row.free_cancel_until,
        "confirmation_ref": row.confirmation_ref,
        "platform": row.platform,
        "booked_at": row.booked_at.isoformat() if row.booked_at else None,
        "cancelled_at": row.cancelled_at.isoformat() if row.cancelled_at else None,
    }


def active_booking(track_id: str) -> dict | None:
    with get_session() as session:
        row = (
            session.query(StayBooking)
            .filter(StayBooking.stay_track_id == track_id,
                    StayBooking.cancelled_at.is_(None))
            .order_by(StayBooking.booked_at.desc())
            .first()
        )
        return serialize_booking(row) if row else None


def active_bookings() -> list[dict]:
    with get_session() as session:
        rows = (
            session.query(StayBooking)
            .filter(StayBooking.cancelled_at.is_(None))
            .all()
        )
        return [serialize_booking(row) for row in rows]


def cancel_booking(track_id: str) -> bool:
    with get_session() as session:
        updated = session.query(StayBooking).filter(
            StayBooking.stay_track_id == track_id,
            StayBooking.cancelled_at.is_(None),
        ).update({"cancelled_at": _now()})
        session.commit()
        return bool(updated)


# ---------- alert rules ----------

def _serialize_rule(row: StayAlertRule) -> dict:
    return {
        "stay_track_id": row.stay_track_id,
        "on_target": bool(row.on_target),
        "on_drop_pct": row.on_drop_pct,
        "on_new_low": bool(row.on_new_low),
        "on_rebook": bool(row.on_rebook),
        "on_cancel_deadline": bool(row.on_cancel_deadline),
        "max_per_day": row.max_per_day if row.max_per_day is not None else 1,
        "paused": bool(row.paused),
        "auto_archive": bool(row.auto_archive),
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def get_rule(track_id: str) -> dict:
    with get_session() as session:
        row = session.get(StayAlertRule, track_id)
        if row is None:
            return {"stay_track_id": track_id, **RULE_DEFAULTS,
                    "updated_at": None, "default": True}
        payload = _serialize_rule(row)
        payload["default"] = False
        return payload


def ensure_rule(track_id: str) -> dict:
    with get_session() as session:
        row = session.get(StayAlertRule, track_id)
        if row is None:
            row = StayAlertRule(
                stay_track_id=track_id,
                on_target=int(RULE_DEFAULTS["on_target"]),
                on_drop_pct=RULE_DEFAULTS["on_drop_pct"],
                on_new_low=int(RULE_DEFAULTS["on_new_low"]),
                on_rebook=int(RULE_DEFAULTS["on_rebook"]),
                on_cancel_deadline=int(RULE_DEFAULTS["on_cancel_deadline"]),
                max_per_day=RULE_DEFAULTS["max_per_day"],
                paused=int(RULE_DEFAULTS["paused"]),
                auto_archive=int(RULE_DEFAULTS["auto_archive"]),
            )
            session.add(row)
            session.commit()
        return _serialize_rule(row)


def set_rule(track_id: str, **fields) -> dict:
    allowed = set(RULE_DEFAULTS)
    with get_session() as session:
        row = session.get(StayAlertRule, track_id)
        if row is None:
            row = StayAlertRule(stay_track_id=track_id)
            for key, value in RULE_DEFAULTS.items():
                setattr(row, key, int(value) if isinstance(value, bool) else value)
            session.add(row)
        for key, value in fields.items():
            if key not in allowed or value is None:
                continue
            if key == "on_drop_pct":
                row.on_drop_pct = float(value) if float(value) > 0 else None
            elif key == "max_per_day":
                row.max_per_day = max(0, int(value))
            elif isinstance(RULE_DEFAULTS[key], bool):
                setattr(row, key, 1 if value else 0)
            else:
                setattr(row, key, value)
        row.updated_at = _now()
        session.commit()
        return _serialize_rule(row)


# ---------- profiles ----------

DEFAULT_PROFILE_SPEC = {
    "adults": 2,
    "rooms": 1,
    "budget_nightly": {"target": 3000, "max": 4500},
    "min_rating": 8.0,
    "min_stars": 3,
    "must": ["free_cancel"],
    "nice": ["breakfast"],
    "avoid": [],
    "location": {"areas": [], "max_walk_min": 12},
}


def list_profiles() -> list[dict]:
    with get_session() as session:
        rows = session.query(StayProfile).order_by(StayProfile.is_default.desc(),
                                                   StayProfile.name).all()
        return [
            {"name": row.name, "is_default": bool(row.is_default),
             "spec": json.loads(row.spec_json)}
            for row in rows
        ]


def get_profile(name: str | None = None) -> dict:
    """A named profile, the default one, or the shipped fallback.

    Never returns None: 「適合」 has to have a definition before the user states
    one, otherwise the first search is an unranked price list.
    """
    with get_session() as session:
        row = None
        if name:
            row = session.get(StayProfile, name)
        if row is None:
            row = (session.query(StayProfile)
                   .order_by(StayProfile.is_default.desc(), StayProfile.name)
                   .first())
        if row is None:
            return {"name": "預設", "is_default": True,
                    "spec": dict(DEFAULT_PROFILE_SPEC)}
        return {"name": row.name, "is_default": bool(row.is_default),
                "spec": json.loads(row.spec_json)}


def save_profile(name: str, spec: dict, is_default: bool = False) -> dict:
    with get_session() as session:
        row = session.get(StayProfile, name)
        if row is None:
            row = StayProfile(name=name, spec_json="{}")
            session.add(row)
        row.spec_json = json.dumps(spec, ensure_ascii=False)
        if is_default:
            session.query(StayProfile).update({"is_default": 0})
            row.is_default = 1
        session.commit()
        return {"name": row.name, "is_default": bool(row.is_default), "spec": spec}


def delete_profile(name: str) -> bool:
    with get_session() as session:
        row = session.get(StayProfile, name)
        if row is None or row.is_default:
            return False
        session.delete(row)
        session.commit()
        return True


# ---------- property content (gallery / reviews / description) ----------

def save_property_content(property_id: str, content: dict) -> dict:
    """Persist one scrape's rich content & quality analysis; returns the serialized row."""
    with get_session() as session:
        row = session.get(StayPropertyContent, property_id)
        if row is None:
            row = StayPropertyContent(property_id=property_id)
            session.add(row)
        row.address = content.get("address") or row.address
        row.description = content.get("description") or row.description
        if content.get("images"):
            row.images_json = json.dumps(content["images"], ensure_ascii=False)
        if content.get("reviews"):
            row.reviews_json = json.dumps(content["reviews"], ensure_ascii=False)
        row.rating = content.get("score") if content.get("score") is not None else row.rating
        row.review_count = (content.get("review_count")
                            if content.get("review_count") is not None else row.review_count)
        if content.get("amenities") is not None:
            row.amenities_json = json.dumps(content["amenities"], ensure_ascii=False)
        if content.get("vlm_interior") is not None:
            row.vlm_interior_json = json.dumps(content["vlm_interior"], ensure_ascii=False)

        # Compute deterministic 6-aspect scores / red-flags if reviews or description arrived
        aspect_scores = content.get("aspect_scores")
        red_flags = content.get("red_flags")
        if aspect_scores is None and (content.get("reviews") or content.get("description")):
            clean_reviews = [
                r for r in (content.get("reviews") or [])
                if isinstance(r, str)
                and 10 <= len(r.strip()) <= 500
                and "{" not in r and "}" not in r
                and "start_link" not in r
            ]
            diag = scoring.analyze_reviews(clean_reviews, content.get("description"))
            aspect_scores = diag["aspect_scores"]
            if red_flags is None:
                red_flags = diag["red_flags"]

        if aspect_scores is not None:
            row.aspect_scores_json = json.dumps(aspect_scores, ensure_ascii=False)
        if red_flags is not None:
            row.red_flags_json = json.dumps(red_flags, ensure_ascii=False)

        # Optionally update StayProperty hardware/brand columns if provided in content
        prop_row = session.get(StayProperty, property_id)
        if prop_row is not None:
            if content.get("opened_year") is not None:
                prop_row.opened_year = int(content["opened_year"])
            if content.get("renovated_year") is not None:
                prop_row.renovated_year = int(content["renovated_year"])
            if content.get("room_sqm") is not None:
                prop_row.room_sqm = float(content["room_sqm"])
            if content.get("brand_tier"):
                prop_row.brand_tier = str(content["brand_tier"])

        row.fetched_at = _now().replace(tzinfo=None)
        session.commit()
        return serialize_property_content(row)


def get_property_content(property_id: str) -> dict | None:
    with get_session() as session:
        row = session.get(StayPropertyContent, property_id)
        return serialize_property_content(row) if row else None


def serialize_property_content(row: StayPropertyContent) -> dict:
    def _json_val(raw, default):
        try:
            return json.loads(raw) if raw else default
        except (TypeError, ValueError):
            return default
    raw_reviews = _json_val(row.reviews_json, [])
    reviews = [review for review in raw_reviews
               if isinstance(review, str)
               and 10 <= len(review.strip()) <= 500
               and "{" not in review and "}" not in review
               and "start_link" not in review]
    aspect_scores = _json_val(getattr(row, "aspect_scores_json", None), None)
    red_flags = _json_val(getattr(row, "red_flags_json", None), None)
    if aspect_scores is None and (reviews or row.description):
        diag = scoring.analyze_reviews(reviews, row.description)
        aspect_scores = diag["aspect_scores"]
        red_flags = diag["red_flags"]
    return {
        "property_id": row.property_id,
        "address": row.address,
        "description": row.description,
        "images": _json_val(row.images_json, []),
        "reviews": reviews,
        "reviews_rejected": len(raw_reviews) - len(reviews),
        "rating": row.rating,
        "review_count": row.review_count,
        "aspect_scores": aspect_scores,
        "red_flags": red_flags if red_flags is not None else [],
        "vlm_interior": _json_val(getattr(row, "vlm_interior_json", None), None),
        "amenities": _json_val(getattr(row, "amenities_json", None), []),
        "fetched_at": row.fetched_at.isoformat() if row.fetched_at else None,
    }
