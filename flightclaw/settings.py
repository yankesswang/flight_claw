"""User-level settings: where you fly from, which currency, which language.

These three facts were spread across 31 hardcoded literals in 13 files — every
`"TPE"` in a scan route, an API query, a deep link and the world map's origin,
plus `"TWD"` wherever a price was formatted. That is fine for one person in
Taipei and unusable for anyone else: changing departure city meant editing
source in a dozen places and hoping none were missed.

Defaults keep the previous behaviour exactly (TPE / TWD / zh-TW), so nothing
changes until someone sets the variables. `FLIGHTCLAW_HOME_ORIGIN` is the one
value a new install genuinely has to change.

Validation deliberately lives elsewhere: this module only reads configuration,
so it stays importable before the database (and therefore the airports table)
exists. Callers that need to know the code is real ask `airports.exists()`.
"""

from __future__ import annotations

try:
    from .scripts.env_config import env_str
except ImportError:  # loaded via sys.path, which is how every entry point runs
    from env_config import env_str

DEFAULT_HOME_ORIGIN = "TPE"
DEFAULT_CURRENCY = "TWD"
DEFAULT_LOCALE = "zh-TW"
DEFAULT_QUICK_ROUTES = "NRT,KIX,ICN"


def home_origin() -> str:
    """IATA code the user departs from. `FLIGHTCLAW_HOME_ORIGIN`."""
    return env_str("FLIGHTCLAW_HOME_ORIGIN", DEFAULT_HOME_ORIGIN).upper()


def currency() -> str:
    """Currency prices are reported in. `FLIGHTCLAW_CURRENCY`."""
    return env_str("FLIGHTCLAW_CURRENCY", DEFAULT_CURRENCY).upper()


def locale() -> str:
    """UI/notification language tag. `FLIGHTCLAW_LOCALE`."""
    return env_str("FLIGHTCLAW_LOCALE", DEFAULT_LOCALE)


def quick_routes() -> list[str]:
    """Destination shortcuts on the search panel. `FLIGHTCLAW_QUICK_ROUTES`.

    Not decoration: paired with home_origin these are the buttons that say
    "TPE → NRT", so leaving the destinations hardcoded gave anyone departing
    elsewhere a row of shortcuts to routes they will never fly.
    """
    raw = env_str("FLIGHTCLAW_QUICK_ROUTES", DEFAULT_QUICK_ROUTES)
    return [code.strip().upper() for code in raw.split(",") if code.strip()]


def as_dict() -> dict:
    """Everything the frontend needs, as served by GET /api/config."""
    return {
        "home_origin": home_origin(),
        "currency": currency(),
        "locale": locale(),
        "quick_routes": quick_routes(),
    }
