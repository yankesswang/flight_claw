"""Booking.com via local Playwright scraping — the first live stay provider.

DESIGN-stay.md §5 listed Booking's official Demand API as 「個人申請通常過不了」
and left every provider unverified. This one takes the other door: the same
zh-tw pages a person reads, rendered by a real Chrome profile that has passed
Booking's bot challenge once and keeps the cookies (scripts/booking/scrape.py,
shared with the ~/.claude web-scrape skill where it was proven interactively).

What each capability rests on, because they are not equally sturdy:

  * PROPERTY_QUOTE / FREE_CANCEL — the hotel page embeds the room table's own
    JSON (`b_rooms_available_and_soldout`): per rate block a total price,
    occupancy, breakfast flag and `free_cancellation` type; the deadline date
    is recovered from the row markup. This is render data, not screen-scraped
    text, and it is the reason this provider may power the rebook path.
  * CITY_BAND / RATING — one search-results page ≈ 25–50 priced cards for the
    exact (city, checkin, nights, adults). Cheap enough to be the band source.
  * NAME_SEARCH — the same page, with `ss` set to what the user typed instead
    of the city. Booking's search box resolves a property name, so 「給名字找
    那一間」 costs one render and reuses the whole card reader below.
  * Search cards state cancellation terms too, but only through the parser's
    GraphQL reader: the search document embeds the cards' own response, and
    each quoted rate block carries `freeCancellationUntil` — about 19 of every
    25 properties. One search page therefore answers for 25 properties what
    used to cost one hotel-page render each. The hotel page stays authoritative
    for a single identified property, where room-level occupancy and meal plan
    also matter. When the embedded payload is absent the parser falls back to
    the card markup and those quotes carry refundable=None again — unknown,
    not "no", which the comparison paths already refuse to read.

Operational cautions, learned the expensive way:

  * checkin dates in the past make Booking bounce to the homepage with
    `errorc_searchstring_not_found` — an empty result that looks like 客滿.
    Guard against ever asking.
  * Runs are serialized with a lock and floored to one scrape per
    FLIGHTCLAW_BOOKING_MIN_INTERVAL seconds; a Playwright run costs ~30–60 s of
    a real Chrome, so this source is for demand-driven lookups, never sweeps.
  * The subprocess python (FLIGHTCLAW_BOOKING_PYTHON, default python3) needs
    playwright + bs4; the server venv deliberately does not.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

from . import providers
from .providers import build_band

try:
    from .. import cities
except ImportError:  # package loaded as top-level `stays`, parent on sys.path
    import cities

SCRIPTS_DIR = Path(__file__).resolve().parent.parent.parent / "scripts" / "booking"
PROFILE_DIR = os.path.expanduser(
    os.environ.get("FLIGHTCLAW_BOOKING_PROFILE", "~/.flightclaw/booking_profile"))
COOKIE_EXPORT = Path(PROFILE_DIR) / "flightclaw-cookies.json"

_lock = threading.Lock()
_last_run = 0.0


def _python() -> str:
    return os.environ.get("FLIGHTCLAW_BOOKING_PYTHON", "python3")


def _min_interval() -> float:
    try:
        return float(os.environ.get("FLIGHTCLAW_BOOKING_MIN_INTERVAL", "20"))
    except ValueError:
        return 20.0


def _scrape(url: str, selector: str | None, scroll: int, *,
            network_idle_timeout: int = 15000,
            extra_wait: int = 1500,
            block_assets: bool = False) -> Path | None:
    """One serialized Playwright run; returns the output dir or None."""
    if (os.environ.get("FLIGHTCLAW_TEST_MODE") or "").strip() == "1":
        return None
    global _last_run
    with _lock:
        wait = _min_interval() - (time.time() - _last_run)
        if wait > 0:
            time.sleep(wait)
        out = Path(tempfile.mkdtemp(prefix="fc_booking_"))
        cmd = [_python(), str(SCRIPTS_DIR / "scrape.py"), url,
               "--out", str(out), "--profile", PROFILE_DIR,
               "--scroll", str(scroll), "--timeout", "90000",
               "--network-idle-timeout", str(network_idle_timeout),
               "--extra-wait", str(extra_wait)]
        if selector:
            cmd += ["--selector", selector]
        if block_assets:
            cmd += ["--block-assets"]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
        finally:
            _last_run = time.time()
        if proc.returncode != 0 or not (out / "page.html").exists():
            print(f"booking_scrape: scrape failed rc={proc.returncode} "
                  f"{proc.stderr.strip()[:300]}", file=sys.stderr)
            return None
        return out


def _parse(script: str, html: Path):
    proc = subprocess.run([_python(), str(SCRIPTS_DIR / script), str(html)],
                          capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        print(f"booking_scrape: {script} failed {proc.stderr.strip()[:300]}",
              file=sys.stderr)
        return None
    return json.loads(proc.stdout)


def _http_scrape(url: str) -> Path | None:
    """Fast path for hotel content using cookies exported by a prior search.

    Booking rejects an anonymous HTTP client with a tiny challenge page, but
    the rendered search already refreshed a valid browser session. Reusing
    those cookies turns a ~12s Chrome launch into a sub-second document fetch.
    Validation is deliberately strict; any challenge silently falls back to
    the proven browser path.
    """
    if (os.environ.get("FLIGHTCLAW_TEST_MODE") or "").strip() == "1":
        return None
    try:
        cookies = json.loads(COOKIE_EXPORT.read_text(encoding="utf-8"))
        cookie_header = "; ".join(
            f"{item['name']}={item['value']}" for item in cookies
            if item.get("name") and item.get("value") is not None
            and "booking.com" in (item.get("domain") or ""))
        if not cookie_header:
            return None
        request = urllib.request.Request(url, headers={
            "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/131.0.0.0 Safari/537.36"),
            "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
            "Cookie": cookie_header,
        })
        with urllib.request.urlopen(request, timeout=15) as response:
            html = response.read()
        if len(html) < 100_000 or b"bstatic.com/xdata/images/hotel" not in html:
            return None
        out = Path(tempfile.mkdtemp(prefix="fc_booking_http_"))
        (out / "page.html").write_bytes(html)
        return out
    except (OSError, ValueError, KeyError, json.JSONDecodeError):
        return None


def _dates(checkin: str, nights: int) -> tuple[str, str] | None:
    start = date.fromisoformat(checkin)
    if start <= date.today():
        return None  # past dates bounce to the homepage and read as no supply
    return checkin, (start + timedelta(days=nights)).isoformat()


def _slug_of(card_url: str) -> str | None:
    m = re.search(r"/hotel/([a-z]{2}/[^.]+)\.", card_url or "")
    return m.group(1) if m else None


class BookingScrapeProvider:
    name = "booking_scrape"
    capabilities = {
        providers.CITY_BAND,
        providers.PROPERTY_QUOTE,
        providers.NAME_SEARCH,
        providers.FREE_CANCEL,
        providers.DEEP_LINK,
        providers.RATING,
        providers.PHOTOS,
        providers.TAX_BREAKDOWN,
    }

    def configured(self) -> bool:
        if not (SCRIPTS_DIR / "scrape.py").exists():
            return False
        return shutil.which(_python()) is not None

    # ---------- search results → properties + quotes ----------

    def _search_url(self, terms: str, checkin: str, checkout: str,
                    adults: int) -> str:
        query = urllib.parse.urlencode({
            "ss": terms, "checkin": checkin, "checkout": checkout,
            "group_adults": adults, "no_rooms": 1, "group_children": 0,
            "lang": "zh-tw", "selected_currency": "TWD",
        })
        return f"https://www.booking.com/searchresults.zh-tw.html?{query}"

    def properties(self, city_code: str, checkin: str, nights: int, adults: int,
                   area_id: str | None = None, limit: int = 40,
                   currency: str = "TWD") -> list[tuple[providers.Property, providers.Quote]]:
        city_name = cities.name(city_code)
        if not city_name:
            return []
        return self._search(city_name, city_code, checkin, nights, adults, limit,
                            scroll=6)

    def search_by_name(self, query: str, city_code: str, checkin: str, nights: int,
                       adults: int, limit: int = 12,
                       currency: str = "TWD") -> list[tuple[providers.Property, providers.Quote]]:
        """Same search page, asked by hotel name instead of by city.

        `ss` is the box a person types into on booking.com, and it takes a
        property name as readily as a city — but only the name. Measured on
        2026-09-04 with the same date and party:

            ss="Kyostay Iroha"      → 該飯店排第一張卡
            ss="Kyostay Iroha 京都"  → 該飯店整個消失，回傳龜岡、樟葉一帶的旅館

        Booking resolves the whole string as one destination phrase, so the
        extra token turns an exact property match into a fuzzy area search.
        The city therefore stays a parameter (it says which market to file the
        result under — StayProperty.city_code is NOT NULL) and never a search
        term. A query that matches nothing comes back as 「沒找到這個名字」,
        which is the honest answer and what the caller reports.

        Scroll is shorter than the city sweep on purpose. A name query puts the
        match in the first few cards; the rest of the page is Booking's 「你可能
        也喜歡」 padding, which costs seconds and is not what was asked for.
        """
        terms = query.strip()
        if not terms:
            return []
        return self._search(terms, city_code, checkin, nights, adults, limit,
                            scroll=2)

    def _search(self, terms: str, city_code: str, checkin: str, nights: int,
                adults: int, limit: int, scroll: int
                ) -> list[tuple[providers.Property, providers.Quote]]:
        span = _dates(checkin, nights)
        if not span:
            return []
        out_dir = _scrape(self._search_url(terms, span[0], span[1], adults),
                          '[data-testid="property-card"]', scroll=scroll)
        if not out_dir:
            return []
        parsed = _parse("parse_booking_search.py", out_dir / "page.html")
        if not parsed:
            return []

        results = []
        for card in parsed.get("properties", []):
            slug = _slug_of(card.get("url", ""))
            total = card.get("price_value")
            if not slug or not total:
                continue
            deep = (f"{card['url']}?checkin={span[0]}&checkout={span[1]}"
                    f"&group_adults={adults}&no_rooms=1")
            prop = providers.Property(
                provider=self.name, provider_id=slug,
                name=card.get("name") or slug, city_code=city_code,
                stars=card.get("stars"), rating=card.get("score"),
                review_count=card.get("review_count"), deep_link=deep,
                photo_url=card.get("image"),
                location=card.get("location"), distance=card.get("distance"),
            )
            taxes_note = card.get("taxes_note") or ""
            tax_included = True if "含稅" in taxes_note else (
                False if "額外費用" in taxes_note else None)
            results.append((prop, providers.Quote(
                property_id=prop.id,
                price=round(total / nights),
                total=float(total),
                currency=card.get("currency") or "TWD",
                provider=self.name,
                room_type=card.get("room_type"),
                tax_included=tax_included,
                # All three come from the parser's GraphQL reader and are
                # absent under its DOM fallback, which is why they are read
                # with .get() rather than assumed present.
                refundable=card.get("refundable"),
                free_cancel_until=card.get("free_cancel_until"),
                breakfast=card.get("breakfast"),
                deep_link=deep,
            )))
            if len(results) >= limit:
                break
        return results

    # ---------- hotel page → one identified quote ----------

    def property_quote(self, provider_id: str, checkin: str, nights: int,
                       adults: int, rooms: int = 1,
                       currency: str = "TWD") -> providers.Quote | None:
        span = _dates(checkin, nights)
        if not span:
            return None
        url = (f"https://www.booking.com/hotel/{provider_id}.zh-tw.html"
               f"?checkin={span[0]}&checkout={span[1]}"
               f"&group_adults={adults}&no_rooms={rooms}"
               f"&lang=zh-tw&selected_currency=TWD")
        out_dir = _scrape(url, "#hprt-table", scroll=2)
        if not out_dir:
            return None
        blocks = _parse("parse_booking_quote.py", out_dir / "page.html")
        if not blocks:
            return None
        fits = [b for b in blocks
                if (b.get("max_persons") or 0) >= adults and b.get("price_total")]
        if not fits:
            return None
        # Refundable rates only, when any exist: the rebook path compares this
        # quote against a refundable booking, and mixing terms is the one error
        # that costs the user real money (DESIGN-stay.md §1.4).
        pool = [b for b in fits if b.get("refundable")] or fits
        best = min(pool, key=lambda b: b["price_total"])
        return providers.Quote(
            property_id=f"{self.name}:{provider_id}",
            price=round(best["price_total"] / nights),
            total=float(best["price_total"]),
            currency=best.get("currency") or "TWD",
            provider=self.name,
            room_type=best.get("room_name") or None,
            tax_included=None,   # the blob total's tax treatment is not stated
            refundable=bool(best.get("refundable")),
            free_cancel_until=best.get("free_cancel_until"),
            breakfast=best.get("breakfast"),
            deep_link=url,
        )

    # ---------- hotel page → gallery / reviews / description ----------

    def property_content(self, provider_id: str) -> dict | None:
        """Rich content so the UI never has to send the user to booking.com
        just to see what a place looks like. Dateless URL on purpose: the
        gallery and review quotes do not depend on a stay, and omitting dates
        skips the availability machinery that anti-bot watches hardest."""
        url = f"https://www.booking.com/hotel/{provider_id}.zh-tw.html?lang=zh-tw"
        # Gallery URLs are embedded in the initial hotel document. Waiting for
        # every analytics/advertising request to become idle and scrolling the
        # whole page added 15–25 seconds without improving the parsed images.
        out_dir = _http_scrape(url)
        if not out_dir:
            out_dir = _scrape(url, None, scroll=0,
                              network_idle_timeout=0, extra_wait=350,
                              block_assets=True)
        if not out_dir:
            return None
        return _parse("parse_booking_hotel.py", out_dir / "page.html")

    # ---------- band = percentiles over one search page ----------

    def city_band(self, city_code: str, checkin: str, nights: int, adults: int,
                  tier_key: str, area_id: str | None = None,
                  currency: str = "TWD") -> providers.Band | None:
        pairs = self.properties(city_code, checkin, nights, adults,
                                area_id=area_id, limit=60)
        prices = [q.price for _, q in pairs if q.price and q.price > 0]
        if not prices:
            return None
        return build_band(city_code, checkin, nights, adults, tier_key, prices,
                          currency="TWD", provider=self.name, area_id=area_id)


providers.register(BookingScrapeProvider())
