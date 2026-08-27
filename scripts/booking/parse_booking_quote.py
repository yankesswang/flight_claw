#!/usr/bin/env python3
"""Parse a scraped Booking.com hotel page into room-rate blocks.

Reads the `b_rooms_available_and_soldout` JSON Booking embeds in the page —
the same data the room table renders from, which is why this is sturdier than
scraping the table's DOM. The one thing the blob lacks is the free-cancel
deadline date; that lives only in the row markup, so each block's <tr> chunk
is searched for the 「YYYY年M月D日前（不含當日）可免費取消」 string.

Usage: parse_booking_quote.py DIR/page.html
Emits a JSON list of blocks:
  {room_name, block_id, price_total, currency, max_persons,
   refundable, free_cancel_until, breakfast}
"""
import datetime
import json
import re
import sys
from pathlib import Path


def _blob(html: str):
    i = html.find("b_rooms_available_and_soldout")
    if i < 0:
        return []
    start = html.find("[", i)
    depth = 0
    for j in range(start, len(html)):
        c = html[j]
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                return json.loads(html[start:j + 1])
    return []


def _block_spans(html: str):
    """(start, block_id) for every room-rate block marker, in page order."""
    return [(m.start(), m.group(1)) for m in
            re.finditer(r'data-block-id="(\d[\d_]+)"', html)]


def _cancel_deadline(html: str, spans, block_id: str):
    """Last day the stay can be cancelled free, or None when not stated.

    Booking phrases it as 「2027年2月2日前（不含當日）可<b>免費取消</b>」 — the
    stated date itself is NOT free, so the deadline stored is the day before.
    The date lives in the row markup between this block's marker and the next
    different block's marker.
    """
    start = end = None
    for pos, bid in spans:
        if start is None and bid == block_id:
            start = pos
        elif start is not None and bid != block_id:
            end = pos
            break
    if start is None:
        return None
    chunk = html[start:end if end else start + 60000]
    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日前（不含當日）可", chunk)
    if not m:
        return None
    stated = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return (stated - datetime.timedelta(days=1)).isoformat()


def main():
    html = Path(sys.argv[1]).read_text(encoding="utf-8", errors="replace")
    spans = _block_spans(html)
    out = []
    for room in _blob(html):
        room_name = (room.get("b_name") or "").strip()
        for b in room.get("b_blocks") or []:
            raw = b.get("b_raw_price")
            try:
                total = float(raw)
            except (TypeError, ValueError):
                continue
            price_str = b.get("b_price") or ""
            cm = re.match(r"([A-Z]{3})", price_str)
            refundable = b.get("b_cancellation_type") == "free_cancellation"
            out.append({
                "room_name": room_name,
                "block_id": b.get("b_block_id"),
                "price_total": total,
                "currency": cm.group(1) if cm else None,
                "max_persons": b.get("b_max_persons"),
                "refundable": refundable,
                "free_cancel_until": _cancel_deadline(html, spans, b.get("b_block_id") or "") if refundable else None,
                "breakfast": (b.get("b_mealplan_included_name") == "breakfast") or None,
            })
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
