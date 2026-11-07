# Official-site fare checks

Manual, on-demand spot checks against an airline's own booking site — **not**
part of the nightly `scan_fullyear` pipeline. Built to answer one question:
"is this promo/flash-sale price I saw on Facebook actually real right now?"
Google Flights aggregates GDS fares and sometimes misses an airline's own
limited-inventory promo fare buckets; these scripts go straight to the source.

Kept deliberately separate from the main scan because the two have opposite
shapes: the nightly scan is cheap, headless, and covers 98 destinations ×
365 days every night; these are slow (seconds to a couple minutes per call),
sometimes need a visible browser window, and only make sense for "check this
one specific thing right now." See the parent project's `flight_claw.md` for
why that tradeoff was made deliberately rather than trying to make one engine
do both jobs.

## Which one to use

| Airline | File | How it works | Needs |
|---|---|---|---|
| Tigerair Taiwan | `tigerair.py` | Plain public JSON API, no browser at all | nothing extra |
| AirAsia | `airasia.py` | Public JSON API, but needs a short-lived auth token first | `playwright` (already a base dependency) |
| China Airlines | `china_airlines.py` | Full browser automation of the real booking form | `patchright` — `uv sync --extra official-check` |

Tigerair and AirAsia are fast (plain HTTP once bootstrapped) and reliable —
neither site has meaningful bot protection. China Airlines is the expensive
one: it sits behind **Akamai** (booking.china-airlines.com) *and* **Imperva**
(des-portal.china-airlines.com, where booking redirects to for results) — see
`china_airlines.py`'s module docstring for what that actually requires.

## Usage

```bash
# Tigerair — instant, full year in one call if you want it
python3 scripts/official_fares/tigerair.py TPE KIX 2026-10-01 2026-10-31

# AirAsia — ~5s bootstrap, then instant. --all shows Kiwi-resold rows too
# (read the module docstring before trusting a thin route's numbers)
python3 scripts/official_fares/airasia.py TPE KUL 2026-10-01 2026-10-31

# China Airlines — opens a real Chrome window, must stay in the foreground.
# One round trip (also prints the surrounding 7-day price strip for free):
python3 scripts/official_fares/china_airlines.py TPE KIX 2026-10-22 2026-10-26
# A whole range (walks depart dates ~7 days apart, a few browser round-trips):
python3 scripts/official_fares/china_airlines.py TPE KIX --scan 2026-10-01 2026-10-31
```

All three accept `--json` for machine-readable output.

## China Airlines specifics worth knowing before you touch this file

- **Must run headed.** Headless Playwright loads the page fine but the date
  picker silently stops registering clicks — no error, no console warning,
  just nothing happens. Confirmed by running the identical script headless
  vs. headed. This can't run on a bare CI box or a headless SSH session; it
  needs an actual display.
- **`patchright`, not `playwright`.** patchright is a CDP-detection-patched
  Playwright fork — Akamai/Imperva both fingerprint the DevTools Protocol
  connection that plain Playwright makes, and that alone is enough to get
  silently sabotaged the same way headless does. Per patchright's own advice,
  don't add a custom `user_agent` or a fixed `viewport` — that reintroduces
  exactly the fingerprint it's patching around. Use `no_viewport=True` and a
  real `--window-size` launch arg instead if you need a specific window size.
- **`--profile DIR`** keeps a persistent Chrome profile between runs, which
  keeps the Akamai/Imperva challenge cookies warm — worth using for anything
  beyond a one-off query, since a cold profile means paying the challenge
  cost every single time.
- **Destination codes** are looked up in `DEST_SEARCH_TEXT` by the Chinese
  city name China Airlines' own search box expects (their autocomplete
  doesn't take IATA codes). Only add a code once you've confirmed which
  result row it actually resolves to — the search box shows every airport
  serving that city (e.g. searching "大阪" lists both KIX and ITM), and the
  click targets the row's `data-iata` attribute directly, so as long as the
  code is right the airport ambiguity is a non-issue.
- **The 7-day price strip is a bonus, not a requirement.** The results page
  shows a calendar strip of one-way prices for the ~3 days either side of
  whatever date you searched — `scan()` exploits this to cover a date range
  in roughly 1/7th as many browser round-trips as querying every day would
  take.

## AirAsia's mixed-source calendar

`airasia.py`'s lowfare endpoint fills every day with *some* price by
blending AirAsia's own inventory with Kiwi.com resold fares, flagged via
`aaFlight`/`aa_flight`. On a thin route this can be the vast majority of
rows — TPE-KUL was ~84% Kiwi across a 6-month window when last checked, almost
entirely absent from September/October and concentrated in the Dec-Feb peak.
The default (no `--all`) filters to genuine AirAsia flights only; pass `--all`
if you specifically want to see what the calendar shows a casual visitor,
Kiwi markup and all.
