#!/usr/bin/env python3
"""Daily one-way fares off China Airlines' own booking site.

Unlike tigerair.py / airasia.py, there is no shortcut API here — CI's booking
domain sits behind Akamai, and the results domain it redirects to
(des-portal.china-airlines.com) sits behind Imperva on top of that. Getting
through both means driving the real booking form with `patchright`
(playwright's CDP-detection-patched fork — see the `official-check` extra in
pyproject.toml) in **headed** mode. Headless silently fails: the date picker
still opens and looks fine, but clicks on day cells stop registering (no
error, no console warning) — confirmed by A/B testing the identical script
headless vs headed. This needs an actual display; it will not run on a
headless CI box or a `ssh`-only Mac mini session.

The results page's calendar strip conveniently shows 7 days of one-way prices
around whatever date you search, so `scan()` walks a handful of depart dates
spaced ~7 days apart to cover a whole date range in a handful of browser
round-trips instead of one per day.

Usage:
    python3 china_airlines.py TPE KIX 2026-10-22 2026-10-26        # one round trip, prints its 7-day strip
    python3 china_airlines.py TPE KIX --scan 2026-10-01 2026-10-31  # whole month, several queries
"""
import argparse
import json
import re
import sys
import time
from datetime import date, datetime, timedelta

try:
    from patchright.sync_api import sync_playwright, TimeoutError as PWTimeout
except ImportError:
    print("patchright not installed — run: uv sync --extra official-check", file=sys.stderr)
    raise

BOOKING_URL = "https://booking.china-airlines.com/booking/Index?country=tw&locale=zh"
LOADING_MARKERS = ("進行中請稍候", "Pardon Our Interruption", "reese84")

# China Airlines only has a handful of Japanese destinations worth naming here;
# extend as needed. Their destination search accepts Chinese city names, not
# IATA codes, so this is the one thing that has to be spelled out per airport.
DEST_SEARCH_TEXT = {
    "KIX": "大阪",
    "NRT": "東京",
    "HND": "東京",
    "FUK": "福岡",
    "OKA": "沖繩",
    "ICN": "首爾",
}


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def dismiss_overlays(page, max_attempts: int = 3) -> bool:
    """Close any blocking modal that isn't the flight-date dialog itself."""
    closed_any = False
    for _ in range(max_attempts):
        found = False
        candidates = page.locator(
            '[role="dialog"][aria-modal="true"]:visible button[aria-label*="lose"], '
            '[role="dialog"][aria-modal="true"]:visible button[aria-label*="關閉"]'
        )
        for i in range(candidates.count()):
            el = candidates.nth(i)
            try:
                if el.locator("xpath=ancestor::*[starts-with(@id,'datepicker-')]").count():
                    continue
                if el.is_visible():
                    el.click(timeout=2000, force=True)
                    found = closed_any = True
                    page.wait_for_timeout(400)
            except Exception:
                pass
        if not found:
            break
    if not closed_any:
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
    return closed_any


def robust_click(page, locator, label: str, tries: int = 4):
    last_err = None
    for attempt in range(1, tries + 1):
        try:
            locator.click(timeout=6000)
            return
        except Exception as e:
            last_err = e
            log(f"  click({label}) attempt {attempt} failed: {type(e).__name__}")
            dismiss_overlays(page)
            page.wait_for_timeout(400)
    raise RuntimeError(f"robust_click failed for {label}: {last_err}")


def _content_safe(page, retries: int = 3) -> str:
    """page.content() can throw mid-navigation ("page is navigating and
    changing the content") right as an Angular route transition lands — a
    brief window, not a real failure, so just retry past it.
    """
    for attempt in range(retries):
        try:
            return page.content()
        except Exception:
            if attempt == retries - 1:
                raise
            page.wait_for_timeout(500)
    return ""  # unreachable, keeps type checkers happy


def wait_for_results(page, timeout_s: int = 90) -> bool:
    start = time.time()
    i = 0
    while time.time() - start < timeout_s:
        content = _content_safe(page)
        if not any(m in content for m in LOADING_MARKERS):
            page.wait_for_timeout(500)  # let a trailing route transition settle
            return True
        page.wait_for_timeout(2000)
        i += 1
        if i % 5 == 0:
            hit = next((m for m in LOADING_MARKERS if m in content), None)
            log(f"  still waiting (marker={hit!r})... t+{int(time.time()-start)}s")
    return False


def parse_price_strip(html: str) -> dict[date, float]:
    """The results page's 7-day calendar strip: {date: one-way TWD}."""
    pairs = re.findall(r'calendar-aria-date">([^<]+)</span>.*?data-amount="(\d+)"', html, re.DOTALL)
    out = {}
    for date_label, amount in pairs:
        m = re.match(r"(\d+)年(\d+)月(\d+)日", date_label)
        if m:
            y, mo, d = map(int, m.groups())
            out[date(y, mo, d)] = float(amount)
    return out


def _one_query(page, origin: str, destination: str, dest_search: str, depart: date, ret: date) -> dict[date, float]:
    page.goto(BOOKING_URL, wait_until="domcontentloaded", timeout=45000)
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except PWTimeout:
        pass
    page.wait_for_timeout(1200)
    dismiss_overlays(page)

    robust_click(page, page.locator("h5#IATA_arr").locator("xpath=ancestor::button[1]"), "dest-field")
    page.wait_for_timeout(700)
    page.locator("input[type='text']:visible").last.fill(dest_search)
    page.wait_for_timeout(1000)
    # Each result row is a <button data-iata="KIX">, so we can skip matching
    # on visible label text entirely — no ambiguity even when a city has more
    # than one airport (Osaka: KIX vs ITM both match the "大阪" search text).
    dest_option = page.locator(f'button[data-iata="{destination.upper()}"]')
    n = dest_option.count()
    visible_option = None
    for i in range(n):
        if dest_option.nth(i).is_visible():
            visible_option = dest_option.nth(i)
    if visible_option is None:
        raise RuntimeError(f"no visible destination option for {destination!r} "
                            f"({n} candidates, all hidden) — check dest_search={dest_search!r}")
    visible_option.click(timeout=6000)
    page.wait_for_timeout(800)

    robust_click(page, page.locator("#datepicker-round-1-button"), "datepicker-open")
    page.wait_for_timeout(500)
    dialog = page.locator("#datepicker-round-1-dialog")

    # The calendar opens on the current month; click "next" enough times for
    # the depart month to be one of the two visible panels. One click covers
    # a full extra month (e.g. Aug/Sep -> Sep/Oct), so this rarely loops more
    # than 1-2 times for dates within the next couple of months.
    today = date.today()
    months_ahead = (depart.year - today.year) * 12 + (depart.month - today.month)
    for _ in range(max(0, months_ahead)):
        robust_click(page, dialog.locator(".ui-datepicker-next"), "next-month")
        page.wait_for_timeout(400)

    depart_label = f"{depart.year}/{depart.month}/{depart.day}"
    return_label = f"{ret.year}/{ret.month}/{ret.day}"
    robust_click(page, dialog.locator(f'a[aria-label="{depart_label}"]'), f"depart {depart_label}")
    page.wait_for_timeout(400)
    robust_click(page, dialog.locator(f'a[aria-label="{return_label}"]'), f"return {return_label}")
    page.wait_for_timeout(400)
    robust_click(page, dialog.get_by_text("確認", exact=True), "confirm")
    page.wait_for_timeout(600)

    robust_click(page, page.get_by_role("button", name="搜尋航班"), "search")
    page.wait_for_timeout(2500)
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except PWTimeout:
        pass

    ok = wait_for_results(page, timeout_s=90)
    if not ok:
        log(f"  timed out waiting for {origin}->{dest_search} {depart_label} results (Akamai/Imperva gate)")
        return {}

    # Clearing the bot-detection gate just means the app shell landed — the
    # price strip itself still renders in afterward behind a skeleton
    # loading state, so wait for the actual price markup to show up too.
    try:
        page.wait_for_selector('[class*="calendar-aria-date"]', timeout=20000)
    except PWTimeout:
        log(f"  price strip never rendered for {origin}->{dest_search} {depart_label} "
            f"(page loaded but stayed on the loading skeleton)")
        return {}
    page.wait_for_timeout(500)
    return parse_price_strip(_content_safe(page))


def _open_context(p, headless: bool, profile_dir: str | None):
    if profile_dir:
        ctx = p.chromium.launch_persistent_context(
            profile_dir, headless=headless, channel="chrome", no_viewport=True,
            locale="zh-TW", timezone_id="Asia/Taipei",
            args=["--window-size=1440,960", "--window-position=0,0"],
        )
        return ctx, (ctx.pages[0] if ctx.pages else ctx.new_page())
    browser = p.chromium.launch(headless=headless, channel="chrome")
    ctx = browser.new_context(locale="zh-TW", timezone_id="Asia/Taipei",
                               viewport={"width": 1440, "height": 900})
    return ctx, ctx.new_page()


def single_round_trip(origin: str, destination: str, depart: date, ret: date,
                       headless: bool = False, profile_dir: str | None = None) -> dict[date, float]:
    """One exact round trip. Returns the 7-day price strip the results page
    shows around `depart` (a bonus of how CI's UI works, not just the one day).
    """
    dest_search = DEST_SEARCH_TEXT.get(destination.upper())
    if not dest_search:
        raise ValueError(f"don't know the search text China Airlines wants for {destination!r} "
                          f"— add it to DEST_SEARCH_TEXT")
    with sync_playwright() as p:
        ctx, page = _open_context(p, headless, profile_dir)
        try:
            return _one_query(page, origin, destination, dest_search, depart, ret)
        finally:
            ctx.close()


def scan(origin: str, destination: str, since: date, until: date,
          headless: bool = False, profile_dir: str | None = None) -> dict[date, float]:
    """Walk depart dates ~7 days apart so each query's price strip covers a
    fresh chunk of the range, then merge. Overlapping days should agree; if
    they don't, prices moved between queries (they're live).
    """
    dest_search = DEST_SEARCH_TEXT.get(destination.upper())
    if not dest_search:
        raise ValueError(f"don't know the search text China Airlines wants for {destination!r} "
                          f"— add it to DEST_SEARCH_TEXT")

    depart_dates = []
    cursor = since + timedelta(days=3)  # center of the first strip
    while cursor <= until + timedelta(days=3):
        depart_dates.append(min(cursor, until))
        cursor += timedelta(days=7)

    results: dict[date, float] = {}
    with sync_playwright() as p:
        ctx, page = _open_context(p, headless, profile_dir)

        for d in depart_dates:
            ret = min(d + timedelta(days=4), until + timedelta(days=4))
            log(f"=== querying around {d.isoformat()} ===")
            try:
                results.update(_one_query(page, origin, destination, dest_search, d, ret))
            except Exception as e:
                log(f"  query for {d.isoformat()} failed: {e}")

        ctx.close()

    return {d: p for d, p in results.items() if since <= d <= until}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("origin")
    ap.add_argument("destination", help="see DEST_SEARCH_TEXT for supported codes")
    ap.add_argument("depart", nargs="?", help="YYYY-MM-DD (single round trip mode)")
    ap.add_argument("ret", nargs="?", help="YYYY-MM-DD (single round trip mode)")
    ap.add_argument("--scan", nargs=2, metavar=("SINCE", "YYYY-MM-DD"),
                     help="scan a whole date range instead of one round trip")
    ap.add_argument("--headed", action="store_true", default=True,
                     help="(default) show the browser window — required, headless silently breaks the date picker")
    ap.add_argument("--profile", help="persistent Chrome profile dir (recommended for repeated runs — "
                                       "keeps the Akamai/Imperva challenge cookies warm between calls)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if args.scan:
        since = datetime.strptime(args.scan[0], "%Y-%m-%d").date()
        until = datetime.strptime(args.scan[1], "%Y-%m-%d").date()
        rows = scan(args.origin, args.destination, since, until, headless=False, profile_dir=args.profile)
    elif args.depart and args.ret:
        depart = datetime.strptime(args.depart, "%Y-%m-%d").date()
        ret = datetime.strptime(args.ret, "%Y-%m-%d").date()
        rows = single_round_trip(args.origin, args.destination, depart, ret,
                                  headless=False, profile_dir=args.profile)
    else:
        ap.error("either give depart+ret, or use --scan SINCE UNTIL")

    if not rows:
        print("no fares recovered — see stderr for what went wrong", file=sys.stderr)
        sys.exit(1)

    if args.json:
        print(json.dumps({d.isoformat(): p for d, p in sorted(rows.items())}, ensure_ascii=False, indent=2))
    else:
        for d in sorted(rows):
            print(f"{d.isoformat()}  {rows[d]:>10,.0f} TWD")


if __name__ == "__main__":
    main()
