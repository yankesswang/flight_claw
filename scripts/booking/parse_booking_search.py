#!/usr/bin/env python3
"""Parse a scraped Booking.com search-results page.html into structured JSON.

Two readers, tried in order, because they are not equally good:

  * **GraphQL (preferred).** The search document embeds the very response the
    cards render from — `results[]` of `SearchResultProperty`. It carries what
    the rendered card never prints: `blocks[].freeCancellationUntil`, an exact
    instant, for ~19 of every 25 properties. That is the field the REBOOK /
    FINAL_CALL path is built on, and reading it here means one search page
    answers for 25 properties what previously cost one hotel-page render each
    (~40 s of real Chrome per property).
  * **DOM (fallback).** The original `[data-testid=...]` reader, kept whole.
    Booking changes the embedded payload's shape more readily than it changes
    the card markup, so when the JSON is absent or unparseable the parser
    degrades to exactly what it did before rather than returning nothing.

`source` in the output says which one ran. Cards from the DOM reader carry no
cancellation terms, so they keep `refundable=None` — unknown, not "no".

Usage: parse_booking_search.py DIR/page.html [-o out.json]
Extracts per property card: name, url, review score/label/count, location,
distance, stars, room type, bed info, nights/guests, price, taxes note, and —
from the GraphQL reader only — refundable / free_cancel_until / breakfast.
"""
import argparse
import datetime
import json
import re
import sys
from pathlib import Path

from bs4 import BeautifulSoup

IMAGE_HOST = "https://cf.bstatic.com"
RESULTS_KEY = '"results":[{"__typename":"SearchResultProperty"'


def txt(el):
    return re.sub(r"\s+", " ", el.get_text(" ", strip=True)) if el else None


def image_url(img):
    """Return the best real URL from Booking's eager or lazy image markup."""
    if not img:
        return None
    for attr in ("src", "data-src", "data-lazy-src", "data-original"):
        value = (img.get(attr) or "").strip()
        if value.startswith("http"):
            return value
    # Booking sometimes leaves a tiny placeholder in src and the useful image
    # only in srcset. Prefer the last candidate, which is normally the largest.
    srcset = (img.get("srcset") or img.get("data-srcset") or "").strip()
    candidates = []
    for item in srcset.split(","):
        value = item.strip().split(" ", 1)[0]
        if value.startswith("http"):
            candidates.append(value)
    return candidates[-1] if candidates else None


def parse_card(card):
    d = {}
    d["name"] = txt(card.select_one('[data-testid="title"]'))
    link = card.select_one('a[data-testid="title-link"], a[data-testid="property-card-desktop-single-image"]')
    if link and link.get("href"):
        d["url"] = link["href"].split("?")[0]

    score_el = card.select_one('[data-testid="review-score"]')
    if score_el:
        t = txt(score_el) or ""
        m = re.search(r"(\d\.\d)", t)
        d["score"] = float(m.group(1)) if m else None
        m = re.search(r"([\d,]+)\s*則評語", t)
        d["review_count"] = int(m.group(1).replace(",", "")) if m else None
        m = re.search(r"(好極了|極好|很好|好|傑出|尚可)", t)
        d["score_label"] = m.group(1) if m else None

    img = card.select_one('img[data-testid="image"]') or card.select_one("img")
    image = image_url(img)
    if image:
        d["image"] = image

    # Booking renamed this element from `address` to `address-link` in the
    # current card markup. Keep both so location does not silently disappear.
    d["location"] = txt(card.select_one(
        '[data-testid="address"], [data-testid="address-link"]'))
    d["distance"] = txt(card.select_one('[data-testid="distance"]'))

    stars = card.select_one('[data-testid="rating-stars"], [data-testid="rating-squares"]')
    if stars:
        # each star is one direct child div (containing layered svgs)
        d["stars"] = len(stars.find_all("div", recursive=False)) or None

    d["room_type"] = txt(card.select_one('[data-testid="recommended-units"] h4'))
    price = txt(card.select_one('[data-testid="price-and-discounted-price"]'))
    if price:
        d["price"] = price.replace("\xa0", " ")
        m = re.search(r"([A-Z]{3})\s*([\d,]+)", d["price"])
        if m:
            d["currency"] = m.group(1)
            d["price_value"] = int(m.group(2).replace(",", ""))
    d["price_for"] = txt(card.select_one('[data-testid="price-for-x-nights"]'))
    d["taxes_note"] = txt(card.select_one('[data-testid="taxes-and-charges"]'))

    units = card.select_one('[data-testid="recommended-units"]')
    if units:
        beds = txt(units)
        m = re.search(r"(\d+\s*張[^ ]{1,12}床)", beds or "")
        if m:
            d["beds"] = m.group(1)
    return {k: v for k, v in d.items() if v is not None}


# ---------- GraphQL reader ----------

def _results_payload(html: str):
    """The `results` array Booking embeds in the search document, or None.

    Bracket matching has to be string-aware: property names and review
    snippets contain enough stray `[` and `]` that a naive depth count walks
    off the end of the array and swallows the rest of the page.
    """
    start = html.find(RESULTS_KEY)
    if start < 0:
        return None
    start = html.find("[", start)
    depth = 0
    in_string = False
    escaped = False
    for i in range(start, len(html)):
        ch = html[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(html[start:i + 1])
                except json.JSONDecodeError:
                    return None
    return None


def _last_free_day(deadline: str, longitude):
    """The last date on which cancelling is still free.

    Booking states an instant — `2026-11-13T15:00:00Z` — which is midnight at
    the property, i.e. the first moment cancelling costs money. The hotel-page
    reader phrases the same fact as 「11月14日前（不含當日）」 and stores the
    13th, so this has to land on the same day or the two sources disagree
    about one booking.

    The payload carries no timezone, so the offset comes from the property's
    own longitude. It is approximate against political time zones, but the
    deadline sits at local midnight and an hour or two of error cannot push a
    midnight over a date boundary. The error is also one-directional where it
    matters: a low offset yields the previous day, which is early and costs
    the user nothing, while a high one would claim a day they do not have —
    and political zones run east of solar time far more often than west.
    """
    try:
        moment = datetime.datetime.fromisoformat(deadline.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    zone = datetime.timezone(datetime.timedelta(hours=round((longitude or 0) / 15)))
    local = moment.astimezone(zone) - datetime.timedelta(seconds=1)
    return local.date().isoformat()


def _quoted_block(result, amount):
    """The rate block the displayed price came from.

    Every property observed so far carries exactly one block whose
    `finalPrice` equals the displayed total, but the cancellation terms are
    only worth reading off a block we can tie to the price being quoted.
    Matching on the amount says so explicitly instead of trusting position.
    """
    blocks = result.get("blocks") or []
    if amount is not None:
        for block in blocks:
            price = (block.get("finalPrice") or {}).get("amount")
            if price is not None and abs(price - amount) < 0.01:
                return block
    return blocks[0] if len(blocks) == 1 else None


def parse_result(result):
    basic = result.get("basicPropertyData") or {}
    page_name = basic.get("pageName")
    place = basic.get("location") or {}
    country = (place.get("countryCode") or "").lower()
    if not page_name or not country:
        return None

    d = {"url": f"https://www.booking.com/hotel/{country}/{page_name}.zh-tw.html"}
    d["name"] = (result.get("displayName") or {}).get("text") or page_name

    reviews = basic.get("reviews") or {}
    d["score"] = reviews.get("totalScore") or None
    d["review_count"] = reviews.get("reviewsCount") or None
    d["score_label"] = (reviews.get("totalScoreTextTag") or {}).get("translation")
    d["stars"] = (basic.get("starRating") or {}).get("value") or None

    relative = (((basic.get("photos") or {}).get("main") or {})
                .get("highResUrl") or {}).get("relativeUrl")
    if relative:
        d["image"] = f"{IMAGE_HOST}{relative}"

    where = result.get("location") or {}
    d["location"] = where.get("displayLocation")
    d["distance"] = where.get("mainDistance")

    units = result.get("matchingUnitConfigurations") or {}
    unit = units.get("commonConfiguration") or {}
    # The named configuration is the matched room ("標準雙床房"); the common
    # one only carries a type label, and only for apartment-style listings.
    d["room_type"] = next(
        (u.get("name") for u in (units.get("unitConfigurations") or []) if u.get("name")),
        next((t.get("translation") for t in (unit.get("unitTypeNames") or [])
              if (t or {}).get("translation")), None))
    if unit.get("nbAllBeds"):
        d["beds"] = f"{unit['nbAllBeds']} 張床"

    price_info = result.get("priceDisplayInfoIrene") or {}
    display = price_info.get("displayPrice") or {}
    stay = display.get("amountPerStay") or {}
    amount = stay.get("amountUnformatted")
    if amount:
        # Rounded to the figure the card itself shows: a total carrying
        # Booking's raw FX fraction would disagree with the price the user
        # lands on when they follow the deep link.
        d["price_value"] = round(amount)
        d["price"] = stay.get("amountRounded") or stay.get("amount")
        d["currency"] = stay.get("currency")
    d["price_for"] = (display.get("copy") or {}).get("translation")
    d["taxes_note"] = (price_info.get("chargesInfo") or {}).get("translation")

    block = _quoted_block(result, amount)
    if block:
        deadline = block.get("freeCancellationUntil")
        # False is a real answer here — this rate states no free cancellation —
        # and the comparison gate reads it as known, unlike the DOM reader's None.
        d["refundable"] = bool(deadline)
        if deadline:
            d["free_cancel_until"] = _last_free_day(deadline, place.get("longitude"))
        # Same convention as parse_booking_quote.py: True when stated, never
        # False. An absent meal plan is not a promise that none is offered.
        d["breakfast"] = bool(block.get("mealPlanIncluded")) or None

    return {k: v for k, v in d.items() if v is not None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("html")
    ap.add_argument("-o", "--out")
    args = ap.parse_args()

    html = Path(args.html).read_text(encoding="utf-8")

    payload = _results_payload(html)
    results = [r for r in (parse_result(x) for x in payload or []) if r]
    source = "graphql"
    if not results:
        source = "dom"

    soup = BeautifulSoup(html, "lxml")
    if source == "dom":
        results = [parse_card(c) for c in soup.select('[data-testid="property-card"]')]

    heading = soup.select_one("h1")
    out = {
        "heading": txt(heading),
        "source": source,
        "property_count": len(results),
        "properties": results,
    }
    payload = json.dumps(out, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(payload, encoding="utf-8")
        print(f"{len(results)} properties → {args.out}", file=sys.stderr)
    else:
        print(payload)


if __name__ == "__main__":
    main()
