"""SerpApi Google Hotels provider.

This is the lowest-friction live source for a personal FlightClaw install:
one API key returns Google Hotels properties, prices, ratings, photos and the
underlying booking-source links as structured JSON.  SerpApi caches identical
queries for an hour, so callers deliberately leave ``no_cache`` unset.

Google Hotels exposes whether a displayed total differs from its pre-tax
figure, but it does not reliably expose a free-cancellation *deadline* in the
property list.  This provider therefore declares TAX_BREAKDOWN but not
FREE_CANCEL.  The capability gate will never use one of these quotes to tell a
user to cancel and rebook a refundable reservation.

Credentials: SERPAPI_API_KEY. Optional localisation overrides:
SERPAPI_GL (default ``tw``) and SERPAPI_HL (default ``zh-tw``).
"""

from __future__ import annotations

import os
from datetime import date, timedelta

from . import http_util, providers
from .http_util import HttpError, get_json
from .providers import build_band

_ORIG_GET_JSON = http_util.get_json

try:
    from .. import cities, usage
    from ..scripts.env_config import env_str
except ImportError:  # package loaded as top-level ``stays``
    import cities
    import usage
    from env_config import env_str  # type: ignore[reportMissingImports]


BASE = "https://serpapi.com/search.json"


class SerpApiProvider:
    name = "serpapi"
    capabilities = {
        providers.CITY_BAND,
        providers.PROPERTY_QUOTE,
        providers.DEEP_LINK,
        providers.RATING,
        providers.PHOTOS,
        providers.TAX_BREAKDOWN,
    }

    def configured(self) -> bool:
        return bool(env_str("SERPAPI_API_KEY"))

    def _key(self) -> str:
        key = env_str("SERPAPI_API_KEY")
        if not key:
            raise providers.ProviderUnconfigured("未設定 SERPAPI_API_KEY")
        return key

    @staticmethod
    def _checkout(checkin: str, nights: int) -> str:
        return (date.fromisoformat(checkin) + timedelta(days=nights)).isoformat()

    @staticmethod
    def _query(city_code: str) -> str:
        city = cities.get(city_code) or {}
        name = city.get("name_en") or city.get("name") or city_code
        return f"{name} hotels"

    def _params(self, city_code: str, checkin: str, nights: int, adults: int,
                currency: str, property_token: str | None = None) -> dict:
        return {
            "engine": "google_hotels",
            "q": self._query(city_code),
            "check_in_date": checkin,
            "check_out_date": self._checkout(checkin, nights),
            "adults": max(1, adults),
            "children": 0,
            "currency": (currency or "TWD").upper(),
            "gl": env_str("SERPAPI_GL", "tw").lower(),
            "hl": env_str("SERPAPI_HL", "zh-tw").lower(),
            "property_token": property_token,
            "api_key": self._key(),
        }

    def _fetch(self, city_code: str, checkin: str, nights: int, adults: int,
               currency: str, property_token: str | None = None) -> dict:
        """一次 SerpApi 搜尋 = 一次計費。這是這個 provider 唯一出去的地方，
        所以記帳也只記在這裡；`usage` 會從呼叫脈絡認出是掃描還是使用者手動搜。

        失敗的搜尋照樣記一列（`ok=False`）。SerpApi 對 quota 用完的那次一樣算
        一次搜尋，而且「這個月被限流了幾次」正是要看帳的理由之一。
        """
        operation = "google_hotels.property" if property_token else "google_hotels"
        if (
            (os.environ.get("FLIGHTCLAW_TEST_MODE") or "").strip() == "1"
            and get_json is _ORIG_GET_JSON
            and http_util.get_json is _ORIG_GET_JSON
        ):
            raise HttpError("blocked in test mode", "connection")
        try:
            payload = get_json(
                BASE,
                self._params(city_code, checkin, nights, adults, currency, property_token),
            )
        except Exception as exc:
            usage.record("serpapi", operation, subject=city_code,
                         ok=False, error=str(exc)[:300])
            raise
        if not isinstance(payload, dict):
            usage.record("serpapi", operation, subject=city_code,
                         ok=False, error="回應格式錯誤")
            raise HttpError("SerpApi 回應格式錯誤", "error")
        if payload.get("error"):
            message = str(payload["error"])
            category = "rate_limited" if any(
                word in message.lower() for word in ("quota", "limit", "searches")
            ) else "error"
            usage.record("serpapi", operation, subject=city_code,
                         ok=False, error=message[:300])
            raise HttpError(message, category)
        usage.record("serpapi", operation, subject=city_code)
        return payload

    @staticmethod
    def _number(value) -> float | None:
        try:
            out = float(value)
        except (TypeError, ValueError):
            return None
        return out if out > 0 else None

    @classmethod
    def _price(cls, row: dict, nights: int) -> tuple[float, float, bool | None] | None:
        """Return nightly, total and whether the displayed figure includes fees."""
        nightly_data = row.get("rate_per_night") or {}
        total_data = row.get("total_rate") or {}
        nightly = cls._number(nightly_data.get("extracted_lowest"))
        total = cls._number(total_data.get("extracted_lowest"))
        if total is None and nightly is not None:
            total = nightly * nights
        if nightly is None and total is not None and nights > 0:
            nightly = total / nights
        if nightly is None or total is None:
            return None

        # SerpApi names the comparison field explicitly. If it is absent, do
        # not infer tax treatment from the formatted string or the price gap.
        before = (
            total_data.get("extracted_before_taxes_fees")
            if total_data.get("extracted_before_taxes_fees") is not None
            else nightly_data.get("extracted_before_taxes_fees")
        )
        tax_included = True if cls._number(before) is not None else None
        return round(nightly, 2), round(total, 2), tax_included

    @staticmethod
    def _best_link(row: dict, fallback: str | None = None) -> str | None:
        # A price-source link is the closest handoff to a bookable rate. The
        # property's own site is second; the Google Hotels result page is a
        # useful final fallback. Never expose serpapi_property_details_link —
        # it is an API URL, not a consumer booking page.
        for price in row.get("prices") or []:
            if isinstance(price, dict) and price.get("link"):
                return price["link"]
        return row.get("link") or fallback

    @staticmethod
    def _photo(row: dict) -> str | None:
        if row.get("thumbnail"):
            return row["thumbnail"]
        for image in row.get("images") or []:
            if isinstance(image, dict):
                url = image.get("original_image") or image.get("thumbnail")
                if url:
                    return url
        return None

    def _row_to_pair(self, row: dict, city_code: str, nights: int,
                     currency: str, fallback_link: str | None = None):
        token = row.get("property_token")
        price = self._price(row, nights)
        if not token or price is None:
            return None
        nightly, total, tax_included = price
        geo = row.get("gps_coordinates") or {}
        raw_amenities = [str(a).strip() for a in (row.get("amenities") or []) if str(a).strip()]
        amenities = {a.lower() for a in raw_amenities}
        breakfast = True if "free breakfast" in amenities else None
        smoking = (
            "non_smoking"
            if any(k in amenities for k in ("non-smoking", "smoke-free", "non-smoking rooms"))
            else None
        )
        raw_rating = self._number(row.get("overall_rating"))
        # Google uses a five-point scale; the rest of FlightClaw normalises
        # guest ratings to ten points (the default profile requires 8+).
        rating = min(10.0, raw_rating * 2) if raw_rating is not None else None
        provider_id = f"{city_code}@{token}"
        deep_link = self._best_link(row, fallback_link)
        prop = providers.Property(
            provider=self.name,
            provider_id=provider_id,
            name=str(row.get("name") or token),
            city_code=city_code,
            stars=self._number(row.get("hotel_class")),
            rating=round(rating, 1) if rating is not None else None,
            review_count=int(row["reviews"]) if row.get("reviews") is not None else None,
            lat=float(geo["latitude"]) if geo.get("latitude") is not None else None,
            lon=float(geo["longitude"]) if geo.get("longitude") is not None else None,
            deep_link=deep_link,
            photo_url=self._photo(row),
            amenities=raw_amenities or None,
        )
        quote = providers.Quote(
            property_id=prop.id,
            price=nightly,
            total=total,
            currency=(currency or "TWD").upper(),
            provider=self.name,
            room_type=None,
            tax_included=tax_included,
            refundable=None,
            free_cancel_until=None,
            breakfast=breakfast,
            deep_link=deep_link,
            smoking=smoking,
        )
        return prop, quote

    def properties(self, city_code: str, checkin: str, nights: int, adults: int,
                   area_id: str | None = None, limit: int = 40,
                   currency: str = "TWD") -> list[tuple[providers.Property, providers.Quote]]:
        payload = self._fetch(city_code, checkin, nights, adults, currency)
        fallback = payload.get("search_metadata", {}).get("google_hotels_url")
        out = []
        for row in payload.get("properties") or []:
            if not isinstance(row, dict):
                continue
            pair = self._row_to_pair(row, city_code, nights, currency, fallback)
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
            if len(out) >= max(1, limit):
                break
        return out

    def property_quote(self, provider_id: str, checkin: str, nights: int,
                       adults: int, rooms: int = 1,
                       currency: str = "TWD") -> providers.Quote | None:
        city_code, sep, token = provider_id.partition("@")
        if not sep or not city_code or not token:
            return None
        payload = self._fetch(city_code, checkin, nights, adults, currency, token)
        fallback = payload.get("search_metadata", {}).get("google_hotels_url")
        # Property-details responses are the property object itself; tolerate a
        # properties array too so schema drift fails soft instead of losing a
        # tracked hotel's last good quote.
        rows = payload.get("properties") or [payload]
        for row in rows:
            if not isinstance(row, dict):
                continue
            row.setdefault("property_token", token)
            pair = self._row_to_pair(row, city_code, nights, currency, fallback)
            if pair is not None:
                return pair[1]
        return None

    def city_band(self, city_code: str, checkin: str, nights: int, adults: int,
                  tier_key: str, area_id: str | None = None,
                  currency: str = "TWD") -> providers.Band | None:
        pairs = self.properties(city_code, checkin, nights, adults, area_id,
                                limit=100, currency=currency)
        prices = [quote.price for _, quote in pairs if quote.price > 0]
        if not prices:
            return None
        return build_band(
            city_code, checkin, nights, adults, tier_key, prices,
            currency=(currency or "TWD").upper(), provider=self.name,
            area_id=area_id,
        )


providers.register(SerpApiProvider())
