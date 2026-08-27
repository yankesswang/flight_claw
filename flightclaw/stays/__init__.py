"""Accommodation: the other half of what a trip costs.

FlightClaw keys everything on (destination, depart, return). A stay for that
same trip is keyed on (city, checkin, checkout) — the same row, one more cost
column — which is why this ships as a set of modules inside the app rather than
as a parallel app with its own calendar, map and filters.

    providers/   where prices come from, gated by capability
    store        DB reads and writes, provenance included
    scoring      what 「適合」 means, and why this hotel and not that one
    advice       HOLD / REBOOK / FINAL_CALL — a refundable booking is not a
                 flight, so BUY_NOW is the wrong vocabulary
    scan         demand-driven refresh, budgeted

Four assumptions the flight side makes and stays break are spelled out in
DESIGN-stay.md §1; every surprising line of code in here traces back to one
of them.
"""

from __future__ import annotations

from . import advice, providers, scan, scoring, store

__all__ = ["advice", "providers", "scan", "scoring", "store"]
