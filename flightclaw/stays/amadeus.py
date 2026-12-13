"""Amadeus Self-Service hotel provider.

Chosen as the primary source for *property* quotes for one reason above all
others: it is the only free-tier candidate that returns cancellation policies.
Without a deadline, the whole REBOOK / FINAL_CALL path — the single most
valuable thing this feature does — has nothing to stand on.

Endpoints used (v1 reference data + v3 shopping):

    POST /v1/security/oauth2/token                      client credentials
    GET  /v1/reference-data/locations/hotels/by-geocode  hotels near a point
    GET  /v3/shopping/hotel-offers                       prices for hotel ids

Two things about this integration are known-unverified from this machine, and
scripts/spike_stay_provider.py exists to settle them rather than guess:

  * **Coverage.** The test environment carries a sparse hotel set. A band needs
    ~8 usable samples in one area; if the answer is three, the band path has to
    fall back to another source even though quoting works fine.
  * **Policy completeness.** `policies.cancellations` is optional per offer.
    Where it is absent this provider reports free_cancel_until=None rather than
    assuming refundable — an assumed deadline is how you talk someone into
    cancelling a good booking.

Credentials: AMADEUS_CLIENT_ID / AMADEUS_CLIENT_SECRET.
AMADEUS_ENV=test (default) or production.
"""

from __future__ import annotations

import os
import time
from datetime import date, datetime, timedelta

# Siblings are always imported relatively. Falling back to a bare
# `import providers` would resolve against flightclaw/ when that directory is
# on sys.path — and flightclaw/advice.py, /providers-shaped names collide with
# these on exactly that path. One shadowed module is a very quiet bug.
from . import http_util, providers
from .providers import build_band
from .http_util import HttpError, get_json, post_form

_ORIG_GET_JSON = http_util.get_json
_ORIG_POST_FORM = http_util.post_form

try:
    from .. import cities, usage
    from ..scripts.env_config import env_str
except ImportError:  # package loaded as top-level `stays`, parent on sys.path
    import cities
    import usage
    from env_config import env_str

BASES = {
    "test": "https://test.api.amadeus.com",
    "production": "https://api.amadeus.com",
}

# Test tier allows ~10 requests/second. One small sleep between calls is
# cheaper than discovering the limit as a stream of 429s that look like
# "no hotels here".
MIN_INTERVAL = 0.12

# hotel-offers takes a list of ids; long URLs get rejected and a single bad id
# can fail the whole batch, so keep batches small enough to lose little.
BATCH = 20


class AmadeusProvider:
    name = "amadeus"
    capabilities = {
        providers.PROPERTY_QUOTE,
        providers.CITY_BAND,
        providers.FREE_CANCEL,
        providers.TAX_BREAKDOWN,
        providers.DEEP_LINK,
    }

    def __init__(self):
        self._token: str | None = None
        self._token_expires: float = 0.0
        self._last_call: float = 0.0

    # ---------- plumbing ----------

    def _base(self) -> str:
        return BASES.get(env_str("AMADEUS_ENV", "test").lower(), BASES["test"])

    def configured(self) -> bool:
        return bool(env_str("AMADEUS_CLIENT_ID") and env_str("AMADEUS_CLIENT_SECRET"))

    def _throttle(self) -> None:
        gap = time.monotonic() - self._last_call
        if gap < MIN_INTERVAL:
            time.sleep(MIN_INTERVAL - gap)
        self._last_call = time.monotonic()

    def _access_token(self) -> str:
        if (
            (os.environ.get("FLIGHTCLAW_TEST_MODE") or "").strip() == "1"
            and post_form is _ORIG_POST_FORM
            and http_util.post_form is _ORIG_POST_FORM
        ):
            raise HttpError("blocked in test mode", "connection")
        if self._token and time.time() < self._token_expires:
            return self._token
        if not self.configured():
            raise providers.ProviderUnconfigured(
                "未設定 AMADEUS_CLIENT_ID / AMADEUS_CLIENT_SECRET"
            )
        self._throttle()
        payload = post_form(
            f"{self._base()}/v1/security/oauth2/token",
            {
                "grant_type": "client_credentials",
                "client_id": env_str("AMADEUS_CLIENT_ID"),
                "client_secret": env_str("AMADEUS_CLIENT_SECRET"),
            },
        )
        token = payload.get("access_token")
        if not token:
            raise HttpError("Amadeus 未回傳 access_token", "error")
        # Refresh a minute early; a token that expires mid-batch shows up as a
        # 401 that looks like bad credentials.
        self._token = token
        self._token_expires = time.time() + max(60, int(payload.get("expires_in", 1799)) - 60)
        return token

    def _get(self, path: str, params: dict) -> dict:
        """所有計費呼叫都走這裡，所以記帳也只記這裡。

        token 交換（`post_form` 到 oauth2）不計 —— 那是取憑證，不是查資料，而且
        一小時才換一次。把它算進「這個月打了幾次 Amadeus」只會讓數字看起來比
        帳單多。
        """
        if (
            (os.environ.get("FLIGHTCLAW_TEST_MODE") or "").strip() == "1"
            and get_json is _ORIG_GET_JSON
            and http_util.get_json is _ORIG_GET_JSON
        ):
            raise HttpError("blocked in test mode", "connection")
        self._throttle()
        try:
            payload = get_json(
                f"{self._base()}{path}", params,
                headers={"Authorization": f"Bearer {self._access_token()}"},
            )
        except Exception as exc:
            usage.record("amadeus", path, ok=False, error=str(exc)[:300])
            raise
        usage.record("amadeus", path)
        return payload

    # ---------- parsing ----------

    @staticmethod
    def _checkout(checkin: str, nights: int) -> str:
        return (date.fromisoformat(checkin) + timedelta(days=nights)).isoformat()

    @staticmethod
    def _tax_included(price: dict) -> bool | None:
        """None when the payload does not say. Never a guess.

        A rate quoted before tax and one quoted after are different numbers for
        the same room, and in Japan the gap is ~10% plus a per-person lodging
        levy — larger than most of the drops this app would alert on.
        """
        taxes = price.get("taxes")
        if not taxes:
            return None
        flags = [t.get("included") for t in taxes if isinstance(t, dict)]
        flags = [f for f in flags if f is not None]
        if not flags:
            return None
        return all(bool(f) for f in flags)

    @staticmethod
    def _cancellation(offer: dict) -> tuple[bool | None, str | None]:
        """(refundable, free_cancel_until) from policies.cancellations.

        Only a zero-penalty deadline counts as free cancellation. An entry with
        a non-zero amount means "cancel by then and pay X", which is a
        different product and must not be reported as free.
        """
        policies = offer.get("policies") or {}
        entries = policies.get("cancellations") or []
        deadlines: list[str] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            raw_amount = entry.get("amount")
            penalty = None
            if raw_amount is not None:
                try:
                    penalty = float(raw_amount)
                except (TypeError, ValueError):
                    penalty = None
            numeric = entry.get("numberOfNights")
            free = (penalty in (None, 0.0)) and not numeric
            deadline = entry.get("deadline")
            if free and deadline:
                deadlines.append(str(deadline)[:10])
        if deadlines:
            return True, max(deadlines)
        if entries:
            return False, None
        refundable = policies.get("refundable")
        if isinstance(refundable, dict) and refundable.get("cancellationRefund"):
            # Says refundable but gives no deadline: report the fact, withhold
            # the date. A missing deadline is not the same as "no deadline".
            return True, None
        return None, None

    def _quote_from_offer(self, hotel: dict, offer: dict, nights: int,
                          currency: str) -> providers.Quote | None:
        price = offer.get("price") or {}
        raw_total = price.get("total") or price.get("base")
        try:
            total = float(raw_total)
        except (TypeError, ValueError):
            return None
        if total <= 0 or nights <= 0:
            return None
        refundable, free_until = self._cancellation(offer)
        room = offer.get("room") or {}
        description = (room.get("description") or {}).get("text")
        type_est = room.get("typeEstimated") or {}
        room_type = type_est.get("category") or description
        raw_bed = str(type_est.get("bedType") or "").strip().lower()
        bed_type = None
        if "twin" in raw_bed:
            bed_type = "twin"
        elif "double" in raw_bed:
            bed_type = "double"
        elif "king" in raw_bed:
            bed_type = "king"
        elif "queen" in raw_bed:
            bed_type = "queen"
        elif "single" in raw_bed:
            bed_type = "single"
        desc_l = (description or "").lower()
        smoking = (
            "non_smoking"
            if ("non-smoking" in desc_l or "non smoking" in desc_l or "smoke-free" in desc_l)
            else ("smoking" if "smoking room" in desc_l else None)
        )
        board = (offer.get("boardType") or "").upper()
        hotel_id = hotel.get("hotelId") or ""
        return providers.Quote(
            property_id=f"{self.name}:{hotel_id}",
            price=round(total / nights, 2),
            total=total,
            currency=(price.get("currency") or currency or "TWD").upper(),
            provider=self.name,
            room_type=(room_type or "").strip()[:80] or None,
            tax_included=self._tax_included(price),
            refundable=refundable,
            free_cancel_until=free_until,
            breakfast=True if "BREAKFAST" in board else (False if board else None),
            deep_link=self._deep_link(hotel),
            smoking=smoking,
            bed_type=bed_type,
        )

    @staticmethod
    def _deep_link(hotel: dict) -> str | None:
        """A search URL, not a booking URL.

        Amadeus self-service returns offer ids, not consumer booking links, so
        pretending otherwise would give the user a dead button. A Google search
        for the property name reaches every booking site that carries it.
        """
        name = hotel.get("name")
        if not name:
            return None
        import urllib.parse
        return "https://www.google.com/search?q=" + urllib.parse.quote(f"{name} hotel booking")

    @staticmethod
    def _property_from_hotel(hotel: dict, city_code: str,
                             provider_name: str) -> providers.Property:
        geo = hotel.get("geoCode") or {}
        lat = geo.get("latitude", hotel.get("latitude"))
        lon = geo.get("longitude", hotel.get("longitude"))
        return providers.Property(
            provider=provider_name,
            provider_id=hotel.get("hotelId") or "",
            name=hotel.get("name") or hotel.get("hotelId") or "?",
            city_code=city_code,
            lat=float(lat) if lat is not None else None,
            lon=float(lon) if lon is not None else None,
        )

    # ---------- capability implementations ----------

    def _hotel_ids(self, city_code: str, area_id: str | None,
                   limit: int) -> list[dict]:
        """Hotels near the area centre, or the city centre when no area given.

        Anchored on the *city* coordinates, which are city-centre values — the
        airport's would put a 5 km radius over farmland.
        """
        anchor = None
        radius_km = 5
        if area_id:
            area = cities.area(area_id)
            if area:
                anchor = (area["lat"], area["lon"])
                radius_km = max(1, round(area["radius_m"] / 1000) + 1)
        if anchor is None:
            anchor = cities.coords_of(city_code)
        if not anchor:
            return []
        payload = self._get(
            "/v1/reference-data/locations/hotels/by-geocode",
            {
                "latitude": round(anchor[0], 5),
                "longitude": round(anchor[1], 5),
                "radius": radius_km,
                "radiusUnit": "KM",
                "hotelSource": "ALL",
            },
        )
        data = payload.get("data") or []
        return [h for h in data if isinstance(h, dict) and h.get("hotelId")][:limit]

    def properties(self, city_code: str, checkin: str, nights: int, adults: int,
                   area_id: str | None = None, limit: int = 40,
                   currency: str = "TWD") -> list[tuple[providers.Property, providers.Quote]]:
        hotels = self._hotel_ids(city_code, area_id, limit)
        if not hotels:
            return []
        by_id = {h["hotelId"]: h for h in hotels}
        out: list[tuple[providers.Property, providers.Quote]] = []
        ids = list(by_id)
        for start in range(0, len(ids), BATCH):
            batch = ids[start:start + BATCH]
            try:
                payload = self._get("/v3/shopping/hotel-offers", {
                    "hotelIds": ",".join(batch),
                    "adults": adults,
                    "checkInDate": checkin,
                    "checkOutDate": self._checkout(checkin, nights),
                    "roomQuantity": 1,
                    "currency": currency,
                    "bestRateOnly": "true",
                })
            except HttpError:
                # One bad batch must not lose the batches that worked — a
                # partial band is still usable, an exception is not.
                continue
            for entry in payload.get("data") or []:
                hotel = entry.get("hotel") or {}
                hotel_id = hotel.get("hotelId")
                offers = entry.get("offers") or []
                if not hotel_id or not offers:
                    continue
                merged = {**by_id.get(hotel_id, {}), **hotel}
                quote = self._quote_from_offer(merged, offers[0], nights, currency)
                if quote is None:
                    continue
                out.append((self._property_from_hotel(merged, city_code, self.name), quote))
        return out

    def property_quote(self, provider_id: str, checkin: str, nights: int,
                       adults: int, rooms: int = 1,
                       currency: str = "TWD") -> providers.Quote | None:
        payload = self._get("/v3/shopping/hotel-offers", {
            "hotelIds": provider_id,
            "adults": adults,
            "checkInDate": checkin,
            "checkOutDate": self._checkout(checkin, nights),
            "roomQuantity": rooms,
            "currency": currency,
            "bestRateOnly": "true",
        })
        for entry in payload.get("data") or []:
            offers = entry.get("offers") or []
            if offers:
                return self._quote_from_offer(entry.get("hotel") or {}, offers[0],
                                              nights, currency)
        return None

    def city_band(self, city_code: str, checkin: str, nights: int, adults: int,
                  tier_key: str, area_id: str | None = None,
                  currency: str = "TWD") -> providers.Band | None:
        pairs = self.properties(city_code, checkin, nights, adults, area_id,
                                limit=60, currency=currency)
        prices = sorted(q.price for _, q in pairs if q.price and q.price > 0)
        if not prices:
            return None
        return build_band(city_code, checkin, nights, adults, tier_key, prices,
                          currency=(pairs[0][1].currency if pairs else currency),
                          provider=self.name, area_id=area_id)


providers.register(AmadeusProvider())
