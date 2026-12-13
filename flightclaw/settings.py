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
    from .scripts.env_config import env_bool, env_float, env_int, env_list, env_str
except ImportError:  # loaded via sys.path, which is how every entry point runs
    from env_config import env_bool, env_float, env_int, env_list, env_str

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


# ---------- accommodation ----------
#
# Everything here defaults to off or to a conservative number, so an install
# that never sets a variable behaves exactly as it did before stays existed.
# The one that matters most is FLIGHTCLAW_STAY_PROVIDERS: with no provider
# configured the feature reports 「尚未設定住宿來源」 rather than inventing a
# price, which is the only honest thing it can do.

DEFAULT_STAY_PROVIDERS = "serpapi,amadeus,hotellook"
DEFAULT_STAY_ADULTS = 2
DEFAULT_STAY_ROOMS = 1
DEFAULT_STAY_BUDGET = 200
DEFAULT_STAY_MIN_SAMPLES = 8


def stay_enabled() -> bool:
    """Master switch. `FLIGHTCLAW_STAY_ENABLED`.

    Off by default: stays add a second crawl to the same home IP the flight
    scan is already being soft-blocked on, so turning it on is a decision, not
    a side effect of upgrading.
    """
    return env_bool("FLIGHTCLAW_STAY_ENABLED", False)


def stay_providers() -> list[str]:
    """Ordered provider names. `FLIGHTCLAW_STAY_PROVIDERS`.

    Order is priority: the first provider that both declares the capability
    and is configured answers. Unconfigured names are skipped, not errors —
    listing amadeus without credentials should degrade, not crash.
    """
    return env_list("FLIGHTCLAW_STAY_PROVIDERS") or DEFAULT_STAY_PROVIDERS.split(",")


def stay_adults() -> int:
    """Default occupancy. `FLIGHTCLAW_STAY_ADULTS`.

    Flights price per person and hotels price per room, so this number moves
    the total-cost split more than anything else on the page: for one traveller
    the hotel is about two thirds of the trip, for two it is under half.
    """
    return max(1, env_int("FLIGHTCLAW_STAY_ADULTS", DEFAULT_STAY_ADULTS))


def stay_rooms() -> int:
    return max(1, env_int("FLIGHTCLAW_STAY_ROOMS", DEFAULT_STAY_ROOMS))


def stay_daily_call_budget() -> int:
    """Hard ceiling on stay lookups per day. `FLIGHTCLAW_STAY_DAILY_CALL_BUDGET`.

    Counted separately from the flight scan on purpose: sharing one pool means
    a night of flight retries silently eats the stay budget, and the failure
    looks like 「住宿沒資料」 rather than 「預算被用完了」.
    """
    return max(0, env_int("FLIGHTCLAW_STAY_DAILY_CALL_BUDGET", DEFAULT_STAY_BUDGET))


def stay_min_band_samples() -> int:
    """Below this, a percentile band is stored but never drawn.

    A P25/P50/P75 over four hotels is a shape the data cannot support — the
    same reason 今日機會 does not draw a price bar under three observations.
    """
    return max(1, env_int("FLIGHTCLAW_STAY_MIN_SAMPLES", DEFAULT_STAY_MIN_SAMPLES))


def stay_rebook_threshold_pct() -> float:
    """How much cheaper than what you booked is worth telling you about.

    Default 5%: hotel rates jitter more than fares, and a 2% move on a
    NT$3,000 room is NT$60 — below the effort of rebooking.
    """
    return env_float("FLIGHTCLAW_STAY_REBOOK_PCT", 5.0)


def stay_final_call_days() -> int:
    """Days before the free-cancellation deadline to force a decision prompt."""
    return max(1, env_int("FLIGHTCLAW_STAY_FINAL_CALL_DAYS", 3))


# ---------- 地圖（Composio → Google Maps Platform）----------

DEFAULT_MAPS_LANGUAGE = "zh-TW"
DEFAULT_MAPS_REGION = "TW"
DEFAULT_MAPS_DAILY_ELEMENTS = 2000


def maps_enabled() -> bool:
    """總開關。`FLIGHTCLAW_MAPS_ENABLED`。

    預設開著，但**沒有 `COMPOSIO_API_KEY` 就什麼都不會發生** —— key 本身就是同意書。
    這跟住宿的開關不一樣：住宿打的是自己家的 IP、會被軟封鎖，所以要明確開啟；
    地圖打的是付費 API，沒填 key 連帳單都不存在。
    """
    return env_bool("FLIGHTCLAW_MAPS_ENABLED", True)


def maps_language() -> str:
    """`GOOGLE_MAPS_LANGUAGE`。地名要用使用者讀得懂的字。"""
    return env_str("GOOGLE_MAPS_LANGUAGE", DEFAULT_MAPS_LANGUAGE)


def maps_region() -> str:
    return env_str("GOOGLE_MAPS_REGION", DEFAULT_MAPS_REGION)


def maps_embed_key() -> str:
    """`GOOGLE_MAPS_EMBED_KEY`（沒有就退回 `GOOGLE_MAPS_API_KEY`）。

    這是**瀏覽器直接用的**那一把，跟 `COMPOSIO_API_KEY` 是兩回事：後者是伺服器
    走代理用的 OAuth，前者會出現在 iframe 的網址裡。所以它在 Google Cloud
    Console 要用 HTTP referrer 限制，而且只開 Maps Embed API —— Embed 不計費，
    但同一把 key 如果也開了 Places 或 Routes，那些被別人拿去用就會計費。

    沒填就是沒有 Google 地圖，畫面退回自繪的路線示意圖並說明原因。
    **不會靜靜地少一塊東西** —— 一個沉默的缺席跟一個壞掉的功能長得一樣。
    """
    return env_str("GOOGLE_MAPS_EMBED_KEY", "") or env_str("GOOGLE_MAPS_API_KEY", "")


def maps_daily_elements() -> int:
    """一天最多幾個計費 element。`FLIGHTCLAW_MAPS_DAILY_ELEMENTS`。

    算 element 而不是算次數：矩陣一次呼叫可以是 144 個 element，用次數當上限
    等於沒有上限。跟住宿的預算分開計，理由同 `stay_daily_call_budget`。
    """
    return max(0, env_int("FLIGHTCLAW_MAPS_DAILY_ELEMENTS", DEFAULT_MAPS_DAILY_ELEMENTS))


DEFAULT_WEB_ENRICH_MAX_PAGES = 4
DEFAULT_WEB_ENRICH_CONCURRENCY = 3
DEFAULT_WEB_ENRICH_CACHE_DAYS = 30
DEFAULT_WEB_ENRICH_FAIL_STREAK_MAX = 5


def web_enrich_enabled() -> bool:
    """景點在地資訊補強的總開關。`FLIGHTCLAW_WEB_ENRICH_ENABLED`。

    跟住宿一樣預設關閉，不跟地圖一樣預設開著 —— 這是額外的網路搜尋＋爬取＋
    LLM 摘要，每個景點都要多花錢多花時間，該是使用者的決定，不是升級的副作用。
    而且**沒有 `SERPAPI_API_KEY` 就什麼都不會發生**，即使這裡設成開啟。
    """
    return env_bool("FLIGHTCLAW_WEB_ENRICH_ENABLED", False)


def web_enrich_max_pages() -> int:
    """每個景點最多抓幾個網頁來源。`FLIGHTCLAW_WEB_ENRICH_MAX_PAGES`。"""
    return max(1, env_int("FLIGHTCLAW_WEB_ENRICH_MAX_PAGES", DEFAULT_WEB_ENRICH_MAX_PAGES))


def web_enrich_concurrency() -> int:
    """同時抓幾個網頁。`FLIGHTCLAW_WEB_ENRICH_CONCURRENCY`。"""
    return max(1, env_int("FLIGHTCLAW_WEB_ENRICH_CONCURRENCY", DEFAULT_WEB_ENRICH_CONCURRENCY))


def web_enrich_cache_days() -> int:
    """快取幾天內算新鮮。`FLIGHTCLAW_WEB_ENRICH_CACHE_DAYS`。

    比 `MapsPlaceCache` 的營業時間快取久很多是刻意的：地點不會自己移動，
    網路上寫過的在地心得也不會每天變。
    """
    return max(1, env_int("FLIGHTCLAW_WEB_ENRICH_CACHE_DAYS", DEFAULT_WEB_ENRICH_CACHE_DAYS))


def web_enrich_fail_streak_max() -> int:
    """連續失敗這麼多次就停止這一輪剩下的補強。`FLIGHTCLAW_WEB_ENRICH_FAIL_STREAK_MAX`。

    理由跟 `EMPTY_STREAK_MAX` 一樣：連續壞掉代表這一層本身有問題（額度用完、
    SerpApi 掛了），不是這幾個景點剛好查無。
    """
    return max(1, env_int("FLIGHTCLAW_WEB_ENRICH_FAIL_STREAK_MAX",
                          DEFAULT_WEB_ENRICH_FAIL_STREAK_MAX))


DEFAULT_BIND_HOST = "127.0.0.1"
DEFAULT_PORT = 543


def bind_host() -> str:
    """Interface the API binds to. `FLIGHTCLAW_BIND`.

    Loopback by default. The API has no authentication of any kind — every
    endpoint is readable and the scan queue is writable by anyone who can reach
    the port — so the previous `0.0.0.0` published the whole thing to every
    café and hotel network the laptop joined. Remote access belongs behind
    Tailscale, Cloudflare Access or a VPN, not behind an open port.
    """
    return env_str("FLIGHTCLAW_BIND", DEFAULT_BIND_HOST)


def bind_port() -> int:
    """Port the API listens on. `FLIGHTCLAW_PORT`."""
    try:
        return int(env_str("FLIGHTCLAW_PORT", str(DEFAULT_PORT)))
    except ValueError:
        return DEFAULT_PORT


# ---------- optional ecosystem adapters (Web Search / Flight Status) ----------


def tavily_api_key() -> str:
    return env_str("TAVILY_API_KEY", "")


def brave_api_key() -> str:
    return env_str("BRAVE_API_KEY", "")


def firecrawl_api_key() -> str:
    return env_str("FIRECRAWL_API_KEY", "")


def aerodatabox_api_key() -> str:
    return env_str("AERODATABOX_API_KEY", "")


def flightaware_api_key() -> str:
    return env_str("FLIGHTAWARE_API_KEY", "")


def as_dict() -> dict:
    """Everything the frontend needs, as served by GET /api/config."""
    return {
        "home_origin": home_origin(),
        "currency": currency(),
        "locale": locale(),
        "quick_routes": quick_routes(),
        "bind_host": bind_host(),
        "port": bind_port(),
        "stay": {
            "enabled": stay_enabled(),
            "providers": stay_providers(),
            "adults": stay_adults(),
            "rooms": stay_rooms(),
            "min_band_samples": stay_min_band_samples(),
            "rebook_pct": stay_rebook_threshold_pct(),
            "final_call_days": stay_final_call_days(),
        },
    }
