"""A synthetic stay source, so the pipeline can be exercised without an account.

Why this exists: every real source needs credentials the user may not have on
the day they upgrade, and a feature that cannot be seen until paperwork clears
is a feature nobody reviews. This provider makes the whole path — band,
scoring, advice, rebook, calendar cost mode, digest — runnable and testable
today.

Why it is opt-in only (`FLIGHTCLAW_STAY_PROVIDERS=demo`): the one genuinely
dangerous failure mode in this feature is a number that looks real and is not.
So three guards, none of which is optional:

  * it is never in the default provider list;
  * every property name is prefixed 「示範」;
  * every quote carries provider="demo", which the API echoes as `is_demo` and
    the UI renders as a standing 「示範資料」 badge.

Prices are deterministic (hashed from city/area/date), not random: a price
history that jitters on every scan would make the trend line meaningless and
would make the alert logic untestable. They move with weekday and season
because that is the shape the feature is built to expose — a weekend in
Namba costing more than a Tuesday is the thing 總成本 mode has to show.
"""

from __future__ import annotations

import hashlib
from datetime import date

from . import providers
from .providers import build_band

try:
    from .. import cities
except ImportError:  # package loaded as top-level `stays`, parent on sys.path
    import cities

# Rough nightly floor per city in TWD for a 3★ double, before any multiplier.
CITY_BASE = {
    "TYO": 3400, "OSA": 2900, "SPK": 2600, "FUK": 2500, "NGO": 2600,
    "OKA": 3000, "SEL": 2400, "PUS": 2000, "BKK": 1800, "SIN": 4200,
    "TPE": 2200,
}
DEFAULT_BASE = 3000

BRANDS = ["站前飯店", "格蘭飯店", "東橫 INN", "商務旅店", "精品旅館",
          "膠囊旅宿", "公寓式酒店", "老街民宿", "車站前東方", "河景飯店"]


def _hash_unit(*parts) -> float:
    """A stable 0–1 number from the inputs. Same inputs, same price, always."""
    seed = "|".join(str(p) for p in parts)
    digest = hashlib.sha256(seed.encode()).digest()
    return int.from_bytes(digest[:4], "big") / 0xFFFFFFFF


def _season_multiplier(day: date) -> float:
    """Hotels swing harder than fares, and that asymmetry is the whole point.

    Airport capacity is fixed so a fare can only climb so far; a hotel can
    triple over one weekend. If the multipliers here were as flat as the flight
    side's, 總成本 mode would have nothing to reveal.
    """
    peaks = {
        (12, 28): 1.9, (12, 31): 2.1, (1, 1): 1.9,       # 跨年
        (4, 1): 1.6, (4, 5): 1.7,                         # 櫻花
        (8, 10): 1.4,                                     # 暑假
    }
    for (month, mday), factor in peaks.items():
        if day.month == month and abs(day.day - mday) <= 4:
            return factor
    if day.month in (2, 6, 9):
        return 0.85
    return 1.0


class DemoProvider:
    name = "demo"
    capabilities = {
        providers.CITY_BAND,
        providers.PROPERTY_QUOTE,
        providers.NAME_SEARCH,
        providers.FREE_CANCEL,
        providers.TAX_BREAKDOWN,
        providers.DEEP_LINK,
        providers.RATING,
    }

    def configured(self) -> bool:
        # Listing it is the whole opt-in; there is nothing to configure.
        return True

    def _hotels(self, city_code: str, area_id: str | None) -> list[tuple[providers.Property, dict]]:
        areas = cities.areas_of(city_code)
        if area_id:
            areas = [a for a in areas if a["id"] == area_id]
        if not areas:
            centre = cities.coords_of(city_code)
            if not centre:
                return []
            areas = [{"id": None, "name": cities.name(city_code),
                      "lat": centre[0], "lon": centre[1], "radius_m": 2000,
                      "hub_station": None}]
        out = []
        for area in areas:
            for index, brand in enumerate(BRANDS):
                jitter = _hash_unit(city_code, area["id"], brand)
                offset = (jitter - 0.5) * (area["radius_m"] / 111000) * 1.6
                prop = providers.Property(
                    provider=self.name,
                    provider_id=f"{city_code}-{(area['id'] or 'c').split(':')[-1]}-{index}",
                    name=f"示範 {area['name']}{brand}",
                    city_code=city_code,
                    stars=round(2.5 + jitter * 2.5 * 2) / 2,
                    rating=round(7.2 + jitter * 2.4, 1),
                    review_count=int(120 + jitter * 3800),
                    lat=area["lat"] + offset,
                    lon=area["lon"] + offset * 0.8,
                    deep_link="https://www.google.com/travel/hotels",
                )
                out.append((prop, area))
        return out

    def _price(self, prop: providers.Property, checkin: str, nights: int,
               adults: int) -> float:
        day = date.fromisoformat(checkin)
        base = CITY_BASE.get(prop.city_code, DEFAULT_BASE)
        star_factor = 0.55 + (prop.stars or 3) * 0.28
        weekend = 1.22 if day.weekday() >= 4 else 1.0
        occupancy = 1.0 if adults <= 2 else 1.0 + 0.18 * (adults - 2)
        # A slow drift keyed on the check-in date, so successive scans of the
        # same night move a little rather than sitting frozen — otherwise the
        # advice engine's drop/new-low branches are unreachable in testing.
        drift = 0.9 + _hash_unit(prop.provider_id, checkin, nights) * 0.25
        price = base * star_factor * weekend * occupancy * drift * _season_multiplier(day)
        return round(price / 10) * 10

    def properties(self, city_code: str, checkin: str, nights: int, adults: int,
                   area_id: str | None = None, limit: int = 40,
                   currency: str = "TWD") -> list[tuple[providers.Property, providers.Quote]]:
        out = []
        for prop, area in self._hotels(city_code, area_id):
            price = self._price(prop, checkin, nights, adults)
            free_until = None
            refundable = _hash_unit(prop.provider_id, "refund") > 0.25
            if refundable:
                from datetime import timedelta
                free_until = (date.fromisoformat(checkin) - timedelta(days=7)).isoformat()
            out.append((prop, providers.Quote(
                property_id=prop.id,
                price=price,
                total=price * nights,
                currency="TWD",
                provider=self.name,
                room_type="雙人房",
                tax_included=True,
                refundable=refundable,
                free_cancel_until=free_until,
                breakfast=_hash_unit(prop.provider_id, "bf") > 0.5,
                deep_link=prop.deep_link,
            )))
        return out[:limit]

    def search_by_name(self, query: str, city_code: str, checkin: str, nights: int,
                       adults: int, limit: int = 12,
                       currency: str = "TWD") -> list[tuple[providers.Property, providers.Quote]]:
        """Substring match over the synthetic catalogue.

        Crude on purpose: the real provider asks Booking's own search box, so
        the only thing worth exercising here is the path around it — that a name
        query returns priced pairs the scan layer can rank and store.
        """
        needle = query.strip().lower()
        if not needle:
            return []
        hits = [(prop, quote)
                for prop, quote in self.properties(city_code, checkin, nights,
                                                   adults, limit=500)
                if needle in prop.name.lower()]
        return hits[:limit]

    def property_quote(self, provider_id: str, checkin: str, nights: int,
                       adults: int, rooms: int = 1,
                       currency: str = "TWD") -> providers.Quote | None:
        city_code = provider_id.split("-")[0]
        for prop, quote in self.properties(city_code, checkin, nights, adults, limit=500):
            if prop.provider_id == provider_id:
                return quote
        return None

    def city_band(self, city_code: str, checkin: str, nights: int, adults: int,
                  tier_key: str, area_id: str | None = None,
                  currency: str = "TWD") -> providers.Band | None:
        pairs = self.properties(city_code, checkin, nights, adults, area_id, limit=500)
        prices = [q.price for _, q in pairs if q.price > 0]
        if not prices:
            return None
        return build_band(city_code, checkin, nights, adults, tier_key, prices,
                          currency="TWD", provider=self.name, area_id=area_id)


providers.register(DemoProvider())
