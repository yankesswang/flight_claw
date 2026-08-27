"""今日機會 cards for stays — the two signals that have a deadline.

The flight page ranks three signals (達標／新低／跌幅) by how actionable they
are. Stays add two that outrank all of them, because they expire:

    FINAL_CALL  free cancellation ends in a few days → decide now
    REBOOK      cheaper than what you booked, still cancellable → act now

Everything else (HOLD, BOOK_NOW) is shown below those, and WAIT is not shown
at all — a card that says "nothing to do" is the thing this page exists to
remove.
"""

from __future__ import annotations

from . import advice as stay_advice
from . import store

SHOWN_ACTIONS = (stay_advice.FINAL_CALL, stay_advice.REBOOK,
                 stay_advice.HOLD, stay_advice.BOOK_NOW)


def advice_for(track: dict) -> dict | None:
    """Full advice for one track, with every input assembled consistently.

    Single entry point on purpose: the drawer, the digest, 今日機會 and the
    alert evaluator all need exactly this, and three of them getting the
    term-filtering subtly different is how the numbers stop agreeing.
    """
    if track["kind"] != "property" or not track.get("property_id"):
        # A band track has no property to buy, so it has no buy advice —
        # it answers 「什麼時候去」, not 「這間該不該訂」.
        return None
    latest = store.latest_quote(track["property_id"], track["checkin"],
                                track["nights"], track["adults"])
    history = store.comparable_history(track["property_id"], track["checkin"],
                                       track["nights"], track["adults"], latest)
    band = (store.latest_band(track["city_code"], track["checkin"], track["nights"],
                              track["adults"], area_id=track["area_id"])
            or store.latest_band(track["city_code"], track["checkin"], track["nights"],
                                 track["adults"]))
    seasonal = store.recent_bands(track["city_code"],
                                  track.get("tier_key") or store.DEFAULT_TIER,
                                  track["nights"], track["adults"])
    return stay_advice.build_stay_advice(
        track, latest, history, band, store.active_booking(track["id"]), seasonal
    )


def card(track: dict) -> dict | None:
    advice = advice_for(track)
    if advice is None or advice["action"] not in SHOWN_ACTIONS:
        return None
    prop = store.get_property(track["property_id"]) if track.get("property_id") else None
    return {
        "track": track,
        "property": prop,
        "advice": advice,
        "signal": advice["action"],
        "signal_label": advice["action_label"],
        "rank": advice["rank"],
        "savings_twd": advice.get("savings_twd"),
        "days_to_deadline": advice.get("days_to_deadline"),
        "is_demo": advice.get("is_demo") or bool(prop and prop.get("is_demo")),
    }


def cards(limit: int = 20) -> dict:
    out = []
    for track in store.list_tracks(kind="property"):
        if track["paused"]:
            continue
        entry = card(track)
        if entry:
            out.append(entry)
    # Deadline first, then the biggest saving — the two things that decide
    # which one you should read if you only read one.
    out.sort(key=lambda c: (-c["rank"], -(c["savings_twd"] or 0),
                            c["days_to_deadline"] if c["days_to_deadline"] is not None else 999))
    return {
        "cards": out[:limit],
        "total": len(out),
        "by_signal": {
            action: [c for c in out if c["signal"] == action]
            for action in SHOWN_ACTIONS
        },
    }
