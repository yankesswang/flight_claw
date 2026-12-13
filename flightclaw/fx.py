"""TWD conversion that says where its rate came from and how old it is.

api.py converted with a module-level dict that fell back to a hardcoded table
on any network failure, then kept that fallback cached for an hour — silently.
A price shown as NT$8,420 could be a live rate, an hour-stale rate, or a
guess from a constant written months ago, and nothing on screen distinguished
them. For a tool whose whole job is "is this number worth acting on", that is
the wrong kind of quiet.

Every conversion now returns the rate, its source and its age alongside the
figure, and the capture path freezes all three onto the price row (see
database.PriceHistory) so a historical fare keeps the rate it was observed at
instead of being re-priced at today\'s.
"""

from __future__ import annotations

import json as _json
import os
import threading
import time
import urllib.request
from dataclasses import dataclass, asdict
from datetime import datetime, timezone

RATES_URL = "https://open.er-api.com/v6/latest/TWD"
FX_TTL = 3600  # seconds before a refresh is attempted
# How long a cached rate may be served after a failed refresh before the UI is
# told it is stale. Rates move slowly; a few hours old is fine to spend money
# on, a day old should be visible.
FX_STALE_AFTER = 6 * 3600

# 1 unit of the foreign currency = X TWD. Only ever used when the network is
# unreachable; anything converted with these is tagged fx_source="fallback".
DEFAULT_TWD_RATES = {
    "TWD": 1.0,
    "USD": 32.0,
    "EUR": 35.0,
    "GBP": 41.0,
    "JPY": 0.21,
    "KRW": 0.024,
    "CNY": 4.4,
    "HKD": 4.1,
    "SGD": 23.6,
    "THB": 0.88,
}

_lock = threading.Lock()
_rates: dict[str, float] = {}
_fetched_at: float = 0.0
_source: str = "none"          # live | fallback | none
_last_error: str | None = None


@dataclass
class Conversion:
    """One price converted to TWD, with everything needed to audit the number."""

    twd: int | None
    raw: float | None
    currency: str
    rate: float | None
    fx_source: str        # live | stale | fallback | identity | unknown
    fx_age_seconds: int | None

    def as_dict(self) -> dict:
        return asdict(self)


def _fetch_live() -> dict[str, float]:
    """Live open.er-api.com fetch, blocked in `FLIGHTCLAW_TEST_MODE=1`."""
    if os.environ.get("FLIGHTCLAW_TEST_MODE") == "1":
        raise RuntimeError("blocked live FX fetch in test mode")
    req = urllib.request.Request(RATES_URL, headers={"User-Agent": "flightclaw/1.0"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        data = _json.loads(resp.read())
    if data.get("result") != "success":
        raise RuntimeError(f"rate API returned result={data.get('result')!r}")
    # The API gives 1 TWD = X foreign; we want 1 foreign = X TWD.
    return {k: 1 / v for k, v in data.get("rates", {}).items() if v}


def _fetch_rates() -> dict[str, float]:
    return _fetch_live()


def refresh(force: bool = False) -> dict:
    """Refresh the rate table if it is due. Returns the status dict.

    Never raises: a conversion must still produce a number when the FX API is
    down — it just has to be honest about which number it produced.
    """
    global _rates, _fetched_at, _source, _last_error
    with _lock:
        fresh_enough = _rates and (time.time() - _fetched_at) < FX_TTL
        if fresh_enough and not force:
            return _status_locked()
        try:
            fetched = _fetch_rates()
        except Exception as exc:
            _last_error = str(exc)
            if not _rates:
                _rates = dict(DEFAULT_TWD_RATES)
                _fetched_at = time.time()
                _source = "fallback"
            # An existing table is kept and simply ages; status() reports it as
            # stale once it crosses FX_STALE_AFTER.
            return _status_locked()
        _rates = fetched
        _fetched_at = time.time()
        _source = "live"
        _last_error = None
        return _status_locked()


def _age_locked() -> int | None:
    if not _fetched_at:
        return None
    return int(time.time() - _fetched_at)


def _effective_source_locked() -> str:
    if _source == "live" and (_age_locked() or 0) > FX_STALE_AFTER:
        return "stale"
    return _source


def _status_locked() -> dict:
    return {
        "source": _effective_source_locked(),
        "fetched_at": (
            datetime.fromtimestamp(_fetched_at, tz=timezone.utc).isoformat()
            if _fetched_at else None
        ),
        "age_seconds": _age_locked(),
        "stale": _effective_source_locked() in ("stale", "fallback"),
        "currencies": len(_rates),
        "last_error": _last_error,
        "url": RATES_URL,
    }


def status() -> dict:
    """FX health for the system status page. Does not trigger a network call."""
    with _lock:
        if not _rates:
            return {
                "source": "none", "fetched_at": None, "age_seconds": None,
                "stale": True, "currencies": 0, "last_error": _last_error,
                "url": RATES_URL,
            }
        return _status_locked()


def rates() -> dict[str, float]:
    refresh()
    with _lock:
        return dict(_rates)


def convert(price: float | None, currency: str | None) -> Conversion:
    """Convert to TWD, carrying the provenance of the rate that was used."""
    currency = (currency or "TWD").upper()
    if price is None:
        return Conversion(None, None, currency, None, "identity", None)
    if currency == "TWD":
        return Conversion(round(price), price, currency, 1.0, "identity", None)
    # A KRW fare under 100k is not a KRW fare — Google occasionally reports a
    # already-converted figure under a KRW label, and multiplying it by 0.024
    # turned a real NT$25,000 ticket into NT$600. Treating it as TWD is the
    # behaviour this app has always had; it is preserved, but now labelled.
    if currency == "KRW" and price < 100000:
        return Conversion(round(price), price, currency, 1.0, "identity", None)

    refresh()
    with _lock:
        rate = _rates.get(currency)
        src = _effective_source_locked()
        age = _age_locked()
    if not rate:
        # Unknown currency: pass the figure through rather than invent a rate,
        # and say so, so a wrong-looking number is traceable to this branch.
        return Conversion(round(price), price, currency, None, "unknown", age)
    return Conversion(round(price * rate), price, currency, rate, src, age)


def to_twd(price: float | None, currency: str | None) -> int | None:
    """Bare converted value, for callers that don't need the provenance."""
    return convert(price, currency).twd
