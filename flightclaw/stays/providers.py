"""Stay data providers, and the capability set that keeps them honest.

`DESIGN-watch-architecture.md` §5 argued the flight fetchers abstract at the
wrong level — transport (direct / playwright) rather than supplier. Stays start
at the right level, because they have to: the suppliers differ in *what they
can answer*, not just how they answer it.

That difference is the whole reason `capabilities` exists as data rather than
as a comment. The single most expensive mistake this feature can make is to
compare a non-refundable, tax-exclusive rate against the refundable one the
user actually booked, announce 「可改訂省 NT$2,800」, and have them cancel a
good booking for a worse one. A provider that cannot report cancellation terms
therefore does not declare FREE_CANCEL, and the rebook path will not read it.
The type system enforces what a docstring could only request.

None of these providers has been verified against a live account from this
machine — see scripts/spike_stay_provider.py, which answers the three
questions that decide whether the rebook path is viable at all.
"""

from __future__ import annotations

import hashlib
import json
import statistics
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

try:
    from .. import settings
except ImportError:  # package loaded as top-level `stays`, parent on sys.path
    import settings

# ---------- capabilities ----------
# What a provider can answer, not how it answers it.

CITY_BAND = "city_band"            # percentile band for a city/area/date
PROPERTY_QUOTE = "property_quote"  # price for one identified property
NAME_SEARCH = "name_search"        # find a property by the name a person types
FREE_CANCEL = "free_cancel"        # cancellation deadline, not just "refundable"
DEEP_LINK = "deep_link"            # a URL that reaches a bookable page
RATING = "rating"                  # guest score + review count
PHOTOS = "photos"
TAX_BREAKDOWN = "tax_breakdown"    # whether the figure includes tax/fees

ALL_CAPABILITIES = {
    CITY_BAND, PROPERTY_QUOTE, NAME_SEARCH, FREE_CANCEL, DEEP_LINK, RATING,
    PHOTOS, TAX_BREAKDOWN,
}

CAPABILITY_LABELS = {
    CITY_BAND: "城市價格帶",
    PROPERTY_QUOTE: "單一物件報價",
    NAME_SEARCH: "旅館名稱搜尋",
    FREE_CANCEL: "免費取消期限",
    DEEP_LINK: "訂房連結",
    RATING: "評分",
    PHOTOS: "照片",
    TAX_BREAKDOWN: "含稅資訊",
}


# ---------- transfer objects ----------

def _tri_bool(value) -> bool | None:
    if value is None:
        return None
    return bool(value)


def _norm_term(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    aliases = {
        "non-smoking": "non_smoking",
        "nonsmoking": "non_smoking",
        "no_smoking": "non_smoking",
        "smoke_free": "non_smoking",
        "禁菸": "non_smoking",
        "禁煙": "non_smoking",
        "smoking": "smoking",
        "吸菸": "smoking",
        "吸煙": "smoking",
        "twin": "twin",
        "雙床": "twin",
        "兩床": "twin",
        "double": "double",
        "大床": "double",
        "一大床": "double",
        "king": "king",
        "queen": "queen",
        "single": "single",
        "private": "private",
        "獨立衛浴": "private",
        "shared": "shared",
        "共用衛浴": "shared",
        "onsen": "onsen",
        "大浴場": "onsen",
    }
    return aliases.get(text, text)


def compute_terms_key(quote) -> tuple:
    """Tri-state normalized booking terms tuple. Unknown (None) stays distinct from False."""
    if isinstance(quote, dict):
        get = quote.get
    else:
        get = lambda k: getattr(quote, k, None)
    refundable = get("refundable")
    if refundable is None and get("free_cancel_until"):
        refundable = True
    return (
        _tri_bool(get("tax_included")),
        _tri_bool(refundable),
        _tri_bool(get("breakfast")),
        _norm_term(get("smoking")),
        _norm_term(get("bed_type")),
        _norm_term(get("bath_type")),
    )


def compute_terms_hash(quote) -> str:
    """Deterministic SHA-256 prefix over the tri-state normalized terms_key."""
    key = compute_terms_key(quote)
    payload = json.dumps(key, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


@dataclass
class Property:
    """One hotel as a provider describes it, before it is stored."""

    provider: str
    provider_id: str
    name: str
    city_code: str
    name_en: str | None = None
    stars: float | None = None
    rating: float | None = None
    review_count: int | None = None
    lat: float | None = None
    lon: float | None = None
    deep_link: str | None = None
    photo_url: str | None = None
    location: str | None = None
    distance: str | None = None
    brand_tier: str | None = None
    opened_year: int | None = None
    renovated_year: int | None = None
    room_sqm: float | None = None
    canonical_key: str | None = None
    amenities: list[str] | None = None

    @property
    def id(self) -> str:
        """Namespaced by provider on purpose.

        The same hotel from two providers is two rows, because their prices are
        not comparable — different tax treatment, different cancellation terms,
        sometimes a different room. Merging them would produce a price history
        that jumps every time the cheaper supplier wins.
        """
        return f"{self.provider}:{self.provider_id}"


@dataclass
class Quote:
    """One nightly price with the terms that decide comparability.

    `tax_included` / `refundable` / `free_cancel_until` / `breakfast` /
    `smoking` / `bed_type` / `bath_type` are not metadata. Two quotes that
    disagree on any of them are quotes for different products, and the
    comparison paths treat them that way.
    """

    property_id: str
    price: float                      # per night, in `currency`
    currency: str
    provider: str
    room_type: str | None = None
    tax_included: bool | None = None
    refundable: bool | None = None
    free_cancel_until: str | None = None   # YYYY-MM-DD, local to the property
    breakfast: bool | None = None
    total: float | None = None        # whole stay, when the provider gives one
    deep_link: str | None = None
    smoking: str | None = None
    bed_type: str | None = None
    bath_type: str | None = None
    room_sqm: float | None = None

    def terms_key(self) -> tuple:
        """Identity of the *product*, used to refuse cross-term comparisons."""
        return compute_terms_key(self)

    def terms_hash(self) -> str:
        """Short deterministic hash of `terms_key()`."""
        return compute_terms_hash(self)


@dataclass
class Band:
    """A percentile band over a constrained set — never a bare minimum.

    A city on a date is a supply curve, so the cheapest number in it is a
    hostel bunk and tells you nothing about what your trip costs. The band is
    the smallest honest summary, and `sample_count` is what says whether even
    that is supportable.
    """

    city_code: str
    checkin: str
    nights: int
    adults: int
    tier_key: str
    currency: str
    provider: str
    p25: float | None = None
    p50: float | None = None
    p75: float | None = None
    sample_count: int = 0
    area_id: str | None = None
    prices: list[float] = field(default_factory=list)
    day_bucket: str | None = None

    def usable(self) -> bool:
        return self.sample_count >= settings.stay_min_band_samples() and self.p50 is not None


class ProviderUnconfigured(RuntimeError):
    """Raised when a provider is listed but has no credentials.

    Deliberately distinct from a network failure: 「你還沒設定 Amadeus 金鑰」 and
    「Amadeus 沒有回應」 need different actions from the user, and the flight
    side's whole source_health design exists because those two used to render
    identically as a blank.
    """


@runtime_checkable
class StayProvider(Protocol):
    name: str
    capabilities: set[str]

    def configured(self) -> bool: ...

    def city_band(self, city_code: str, checkin: str, nights: int, adults: int,
                  tier_key: str, area_id: str | None = None,
                  currency: str = "TWD") -> Band | None: ...

    def properties(self, city_code: str, checkin: str, nights: int, adults: int,
                   area_id: str | None = None, limit: int = 40,
                   currency: str = "TWD") -> list[tuple[Property, Quote]]: ...

    def property_quote(self, provider_id: str, checkin: str, nights: int,
                       adults: int, rooms: int = 1,
                       currency: str = "TWD") -> Quote | None: ...

    # Optional; only providers declaring NAME_SEARCH implement it. Kept off the
    # required surface so a source that can only answer 「這個城市有什麼」 stays
    # a valid provider instead of growing a method that raises.
    def search_by_name(self, query: str, city_code: str, checkin: str, nights: int,
                       adults: int, limit: int = 12,
                       currency: str = "TWD") -> list[tuple[Property, Quote]]: ...


def build_band(city_code: str, checkin: str, nights: int, adults: int, tier_key: str,
               prices: list[float], currency: str, provider: str,
               area_id: str | None = None,
               day_bucket: str | None = None) -> Band:
    """Percentiles from a price list, shared by every provider.

    Uses nearest-rank rather than interpolation: with 10–40 samples an
    interpolated quartile invents a price nobody is charging, and these numbers
    are shown to a person as 「這幾天大概多少」.
    """
    ordered = sorted(p for p in prices if p and p > 0)
    if not ordered:
        return Band(city_code, checkin, nights, adults, tier_key,
                    currency, provider, area_id=area_id, day_bucket=day_bucket)

    def rank(p: float) -> float:
        index = max(0, min(len(ordered) - 1, round(p * (len(ordered) - 1))))
        return ordered[index]

    return Band(
        city_code=city_code, checkin=checkin, nights=nights, adults=adults,
        tier_key=tier_key, currency=currency, provider=provider, area_id=area_id,
        p25=rank(0.25), p50=statistics.median(ordered), p75=rank(0.75),
        sample_count=len(ordered), prices=ordered, day_bucket=day_bucket,
    )

# ---------- registry ----------

_REGISTRY: dict[str, StayProvider] = {}


def register(provider: StayProvider) -> None:
    unknown = set(provider.capabilities) - ALL_CAPABILITIES
    if unknown:
        raise ValueError(f"{provider.name} declares unknown capabilities: {sorted(unknown)}")
    _REGISTRY[provider.name] = provider


def _ensure_loaded() -> None:
    if _REGISTRY:
        return
    # Imported here rather than at module scope so a broken optional provider
    # cannot stop the rest of the app from starting.
    for module in ("serpapi", "amadeus", "hotellook", "booking_scrape", "demo"):
        try:
            if __package__:
                __import__(f"{__package__}.{module}", fromlist=["*"])
            else:  # pragma: no cover - sys.path loading
                __import__(module)
        except Exception:  # noqa: BLE001 - a bad provider must not be fatal
            continue


def all_providers() -> dict[str, StayProvider]:
    _ensure_loaded()
    return dict(_REGISTRY)


def get(name: str) -> StayProvider | None:
    _ensure_loaded()
    return _REGISTRY.get(name)


def enabled() -> list[StayProvider]:
    """Configured providers, in the order the user listed them.

    Names that exist but have no credentials are skipped rather than raising:
    listing amadeus before you have signed up should degrade to 「no source for
    this」, not take the page down.
    """
    _ensure_loaded()
    out = []
    for name in settings.stay_providers():
        provider = _REGISTRY.get(name.strip())
        if provider is None:
            continue
        try:
            if provider.configured():
                out.append(provider)
        except Exception:  # noqa: BLE001
            continue
    return out


def for_capability(capability: str) -> list[StayProvider]:
    """Configured providers that can answer this kind of question.

    This is the guard that stops a rebook decision from being built on a source
    that never reported cancellation terms.
    """
    return [p for p in enabled() if capability in p.capabilities]


def first_for(capability: str) -> StayProvider | None:
    providers = for_capability(capability)
    return providers[0] if providers else None


def status() -> list[dict]:
    """Per-provider readiness, for the system status page and the spike script."""
    _ensure_loaded()
    listed = [n.strip() for n in settings.stay_providers()]
    rows = []
    for name in listed:
        provider = _REGISTRY.get(name)
        if provider is None:
            rows.append({
                "name": name, "known": False, "configured": False,
                "capabilities": [], "note": "沒有這個來源",
            })
            continue
        try:
            ok = provider.configured()
            note = None if ok else "尚未設定憑證"
        except Exception as exc:  # noqa: BLE001
            ok, note = False, str(exc)
        rows.append({
            "name": name,
            "known": True,
            "configured": ok,
            "capabilities": sorted(provider.capabilities),
            "capability_labels": [CAPABILITY_LABELS.get(c, c) for c in sorted(provider.capabilities)],
            "note": note,
        })
    return rows
