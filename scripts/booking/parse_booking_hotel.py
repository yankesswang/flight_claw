#!/usr/bin/env python3
"""Parse a scraped Booking.com hotel detail page into JSON.

Usage: parse_booking_hotel.py DIR   (a scrape.py output dir with page.html)
Emits: name, address, rating (ld+json), image URLs (deduped, max500),
review quotes (「…」 from rendered text).
"""
import json
import re
import sys
from pathlib import Path

from bs4 import BeautifulSoup


def main():
    arg = Path(sys.argv[1])
    html = (arg / "page.html" if arg.is_dir() else arg).read_text(encoding="utf-8", errors="replace")
    out = {}

    for block in re.findall(
            r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S):
        try:
            ld = json.loads(block)
        except json.JSONDecodeError:
            continue
        if ld.get("@type") == "Hotel":
            out["name"] = ld.get("name")
            out["address"] = (ld.get("address") or {}).get("streetAddress")
            agg = ld.get("aggregateRating") or {}
            out["score"] = agg.get("ratingValue")
            out["review_count"] = agg.get("reviewCount")
            out["description"] = ld.get("description")

    # gallery images: rebuild every photo id at max500, dedupe, keep order
    seen, images = set(), []
    for m in re.finditer(
            r'https://cf\.bstatic\.com/xdata/images/hotel/([a-z0-9x]+)/(\d+)\.(?:jpe?g|webp)\?k=([0-9a-f]+)', html):
        pid, k = m.group(2), m.group(3)
        if pid not in seen:
            seen.add(pid)
            images.append(f"https://cf.bstatic.com/xdata/images/hotel/max500/{pid}.jpg?k={k}&o=")
    out["images"] = images[:12]

    # Coordinates are present in the page bootstrap even when Hotel JSON-LD
    # omits GeoCoordinates. They power the in-app Google Maps preview.
    lat = re.search(r"b_map_center_latitude\s*=\s*(-?\d+(?:\.\d+)?)", html)
    lon = re.search(r"b_map_center_longitude\s*=\s*(-?\d+(?:\.\d+)?)", html)
    if lat and lon:
        out["lat"] = float(lat.group(1))
        out["lon"] = float(lon.group(1))

    # Read only actual featured-review nodes. The old whole-page quote regex
    # also captured Booking translation placeholders such as {name_of_list}
    # and policy links, which are UI templates rather than guest comments.
    soup = BeautifulSoup(html, "lxml")
    quotes = []
    selectors = (
        '[data-testid="featuredreview-text"]',
        '[data-testid="review-text"]',
        '.c-review-block__text',
    )
    for node in soup.select(", ".join(selectors)):
        q = re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip(" 「」\t\r\n")
        if (10 <= len(q) <= 500 and "{" not in q and "}" not in q
                and q not in quotes):
            quotes.append(q)
    out["reviews"] = quotes[:8]

    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
