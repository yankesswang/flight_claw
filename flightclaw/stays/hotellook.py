"""Hotellook (Travelpayouts) provider — breadth for bands, not terms for rebook.

Picked for one job: covering enough properties in a city to make a percentile
band meaningful. It is an aggregator, so what it gives is a lowest/average
figure per hotel rather than a specific bookable rate.

What it deliberately does **not** declare:

    FREE_CANCEL     no cancellation terms in the payload
    TAX_BREAKDOWN   no statement about whether tax is in the figure

Those omissions are the point. Quotes from here carry tax_included=None and
refundable=None, so `advice.can_compare()` refuses to weigh them against a
booking with known terms, and the REBOOK path stays silent instead of
confidently recommending a cancellation on the strength of an aggregate.

Credentials: TRAVELPAYOUTS_TOKEN (free affiliate signup). TRAVELPAYOUTS_MARKER
is optional and only decorates the deep link.

Unverified from this machine — spike questions for this source:
  * is `priceFrom` the whole stay or one night? Treated as **whole stay** here
    (which is what the field means in the cache.json docs); if that is wrong
    every band is off by a factor of `nights`, which the spike script prints
    side by side against a known hotel so the answer is obvious.
  * how sparse is coverage for secondary cities (金澤, 高松)?
"""

from __future__ import annotations

import os
import urllib.parse

from . import http_util, providers
from .providers import build_band
from .http_util import HttpError, get_json

_ORIG_GET_JSON = http_util.get_json

try:
    from .. import cities
    from ..scripts.env_config import env_str
except ImportError:  # package loaded as top-level `stays`, parent on sys.path
    import cities
    from env_config import env_str

BASE = "https://engine.hotellook.com/api/v2"


class HotellookProvider:
    name = "hotellook"
    capabilities = {
        providers.CITY_BAND,
        providers.PROPERTY_QUOTE,
        providers.DEEP_LINK,
        providers.RATING,
    }

    def configured(self) -> bool:
        return bool(env_str("TRAVELPAYOUTS_TOKEN"))

    def _token(self) -> str:
        token = env_str("TRAVELPAYOUTS_TOKEN")
        if not token:
            raise providers.ProviderUnconfigured("未設定 TRAVELPAYOUTS_TOKEN")
        return token

    @staticmethod
    def _checkout(checkin: str, nights: int) -> str:
        from datetime import date, timedelta
        return (date.fromisoformat(checkin) + timedelta(days=nights)).isoformat()

    def _location_query(self, city_code: str, area_id: str | None) -> str:
        """What to ask the API for. English city name, because the API's index is.

        Areas are not sent as a query: this endpoint resolves to city-level
        locations, and a mis-resolved neighbourhood name silently returns some
        other city's hotels. Area filtering happens locally on coordinates,
        where it is verifiable.
        """
        city = cities.get(city_code) or {}
        return city.get("name_en") or city.get("name") or city_code

    def _fetch(self, city_code: str, checkin: str, nights: int, adults: int,
               currency: str, limit: int) -> list[dict]:
        if (
            (os.environ.get("FLIGHTCLAW_TEST_MODE") or "").strip() == "1"
            and get_json is _ORIG_GET_JSON
            and http_util.get_json is _ORIG_GET_JSON
        ):
            raise HttpError("blocked in test mode", "connection")
        payload = get_json(f"{BASE}/cache.json", {
            "location": self._location_query(city_code, None),
            "checkIn": checkin,
            "checkOut": self._checkout(checkin, nights),
            "adults": adults,
            "limit": limit,
            "currency": (currency or "TWD").lower(),
            "token": self._token(),
        })
        # The endpoint answers with a bare list on success and an object with a
        # status field on failure; treat both without assuming either.
        if isinstance(payload, list):
            return [row for row in payload if isinstance(row, dict)]
        if isinstance(payload, dict) and payload.get("status") not in (None, "ok"):
            raise HttpError(str(payload.get("message") or payload.get("status")), "error")
        return []

    def _deep_link(self, city_code: str, name: str, checkin: str, nights: int) -> str:
        marker = env_str("TRAVELPAYOUTS_MARKER")
        params = {
            "destination": name,
            "checkIn": checkin,
            "checkOut": self._checkout(checkin, nights),
        }
        if marker:
            params["marker"] = marker
        return "https://search.hotellook.com/?" + urllib.parse.urlencode(params)

    def _row_to_pair(self, row: dict, city_code: str, checkin: str, nights: int,
                     currency: str):
        raw = row.get("priceFrom") or row.get("priceAvg")
        try:
            stay_total = float(raw)
        except (TypeError, ValueError):
            return None
        if stay_total <= 0 or nights <= 0:
            return None
        geo = (row.get("location") or {}).get("geo") or {}
        lat, lon = geo.get("lat"), geo.get("lon")
        name = row.get("hotelName") or row.get("name") or str(row.get("hotelId") or "?")
        prop = providers.Property(
            provider=self.name,
            provider_id=str(row.get("hotelId") or name),
            name=name,
            city_code=city_code,
            stars=float(row["stars"]) if row.get("stars") else None,
            rating=float(row["rating"]) / 10 if row.get("rating") else None,
            lat=float(lat) if lat is not None else None,
            lon=float(lon) if lon is not None else None,
            deep_link=self._deep_link(city_code, name, checkin, nights),
        )
        quote = providers.Quote(
            property_id=prop.id,
            price=round(stay_total / nights, 2),
            total=stay_total,
            currency=(currency or "TWD").upper(),
            provider=self.name,
            # Left as None on purpose — see the module docstring. An aggregate
            # lowest price says nothing about tax treatment or refundability,
            # and guessing here is how a bad rebook recommendation is born.
            tax_included=None,
            refundable=None,
            free_cancel_until=None,
            deep_link=prop.deep_link,
        )
        return prop, quote

    def properties(self, city_code: str, checkin: str, nights: int, adults: int,
                   area_id: str | None = None, limit: int = 40,
                   currency: str = "TWD") -> list[tuple[providers.Property, providers.Quote]]:
        rows = self._fetch(city_code, checkin, nights, adults, currency, max(limit, 60))
        out = []
        for row in rows:
            pair = self._row_to_pair(row, city_code, checkin, nights, currency)
            if pair is None:
                continue
            prop, quote = pair
            if area_id:
                area = cities.area(area_id)
                if not area or prop.lat is None or prop.lon is None:
                    continue
                if cities.distance_m(prop.lat, prop.lon, area["lat"], area["lon"]) > area["radius_m"]:
                    continue
            out.append((prop, quote))
        return out[:limit]

    def property_quote(self, provider_id: str, checkin: str, nights: int,
                       adults: int, rooms: int = 1,
                       currency: str = "TWD") -> providers.Quote | None:
        """Aggregated, so only usable as a rough re-read of a pinned property.

        There is no per-hotel endpoint that takes an id and returns a rate with
        terms, so this re-runs the city fetch and picks the matching row. That
        is wasteful for one hotel, which is exactly why the scan prefers a
        FREE_CANCEL-capable provider for pinned tracks.
        """
        city_code, _, hotel_id = provider_id.partition("@")
        if not hotel_id:
            return None
        for _, quote in self.properties(city_code, checkin, nights, adults,
                                        limit=200, currency=currency):
            if quote.property_id.endswith(f":{hotel_id}"):
                return quote
        return None

    def city_band(self, city_code: str, checkin: str, nights: int, adults: int,
                  tier_key: str, area_id: str | None = None,
                  currency: str = "TWD") -> providers.Band | None:
        pairs = self.properties(city_code, checkin, nights, adults, area_id,
                                limit=200, currency=currency)
        prices = [q.price for _, q in pairs if q.price and q.price > 0]
        if not prices:
            return None
        return build_band(city_code, checkin, nights, adults, tier_key, prices,
                          currency=(currency or "TWD").upper(), provider=self.name,
                          area_id=area_id)


providers.register(HotellookProvider())
