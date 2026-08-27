"""Read side of the price store: what has been observed, keyed by trip shape.

Everything downstream of 「哪一天出發」 — 請假最佳化、目的地推薦、比較模式、
整趟成本 — needs the same thing and used to get it four different ways: the
latest observed fare for a leg on a date. Doing that per candidate turns one
page into a few thousand queries against a 830k-row table, so it is done here
once, in bulk, keyed the way the callers actually ask.

Two shapes, because the scanner stores two:

  * **one-way legs** (`…-OW` rows) are the dense grid. The rolling scan walks
    a year of departure dates per destination, which is what makes a
    date-by-date comparison possible at all.
  * **round-trip rows** are the sparse, exact ones the user chose to track.
    When one exists for a (dest, depart, return) it wins, because it is a fare
    someone actually quoted for that itinerary rather than two halves added up.

The distinction is carried out to the caller as `basis`, never flattened.
Summing two one-way legs is a good estimate of a round trip and a bad
substitute for one: airlines price return itineraries separately, and the gap
runs both ways.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import func, or_

try:
    from . import fx
    from .database import PriceHistory, TrackedFlight, get_session
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import fx
    from database import PriceHistory, TrackedFlight, get_session


def _twd(price, currency, frozen=None):
    """Prefer the rate frozen at capture time; fall back to today's."""
    if frozen is not None:
        return round(frozen)
    return fx.to_twd(price, currency or "TWD")


def _aware(value):
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def leg_prices(origin: str, destination: str, dates: list[str] | None = None) -> dict[str, dict]:
    """Latest observed one-way fare per departure date for one leg.

    `dates=None` means every date on file for this leg, which is what the
    destination finder wants; passing a list narrows the scan for the leave
    optimiser, whose candidate set is small and known up front.
    """
    origin, destination = (origin or "").upper(), (destination or "").upper()
    with get_session() as session:
        query = (
            session.query(
                TrackedFlight.date,
                TrackedFlight.currency,
                PriceHistory.best_price,
                PriceHistory.price_twd,
                PriceHistory.timestamp,
                PriceHistory.airline,
                PriceHistory.booking_url,
            )
            .join(PriceHistory, PriceHistory.flight_id == TrackedFlight.id)
            .filter(TrackedFlight.id.like("%-OW"))
            .filter(TrackedFlight.origin == origin)
            .filter(TrackedFlight.destination == destination)
            .filter(PriceHistory.best_price.isnot(None))
            .filter(PriceHistory.best_price > 0)
        )
        if dates:
            query = query.filter(TrackedFlight.date.in_(list(dates)))
        # id-ascending so the last row per date is the newest observation.
        rows = query.order_by(PriceHistory.id).all()

    out: dict[str, dict] = {}
    for day, currency, price, price_twd, ts, airline, url in rows:
        twd = _twd(price, currency, price_twd)
        if twd is None or twd <= 0:
            continue
        out[day] = {
            "twd": twd,
            "observed_at": _aware(ts).isoformat() if ts else None,
            "airline": airline,
            "booking_url": url,
        }
    return out


def roundtrip_rows(origin: str, destination: str) -> dict[tuple[str, str], dict]:
    """Latest observed price for every tracked *round-trip* on this route."""
    origin, destination = (origin or "").upper(), (destination or "").upper()
    with get_session() as session:
        rows = (
            session.query(
                TrackedFlight.date,
                TrackedFlight.return_date,
                TrackedFlight.currency,
                TrackedFlight.id,
                PriceHistory.best_price,
                PriceHistory.price_twd,
                PriceHistory.timestamp,
                PriceHistory.airline,
                PriceHistory.booking_url,
            )
            .join(PriceHistory, PriceHistory.flight_id == TrackedFlight.id)
            .filter(~TrackedFlight.id.like("%-OW"))
            .filter(TrackedFlight.origin == origin)
            .filter(TrackedFlight.destination == destination)
            .filter(TrackedFlight.return_date.isnot(None))
            .filter(PriceHistory.best_price.isnot(None))
            .filter(PriceHistory.best_price > 0)
            .order_by(PriceHistory.id)
            .all()
        )
    out: dict[tuple[str, str], dict] = {}
    for depart, ret, currency, flight_id, price, price_twd, ts, airline, url in rows:
        twd = _twd(price, currency, price_twd)
        if twd is None or twd <= 0:
            continue
        out[(depart, ret)] = {
            "twd": twd,
            "flight_id": flight_id,
            "observed_at": _aware(ts).isoformat() if ts else None,
            "airline": airline,
            "booking_url": url,
        }
    return out


class RoutePrices:
    """Both leg directions plus the exact round trips, loaded once.

    Built for the loops: the leave optimiser scores a few hundred date pairs
    and the destination finder scores a few thousand, and neither should touch
    the database inside the loop.
    """

    def __init__(self, origin: str, destination: str, dates: list[str] | None = None):
        self.origin = (origin or "").upper()
        self.destination = (destination or "").upper()
        self.outbound = leg_prices(self.origin, self.destination, dates)
        self.inbound = leg_prices(self.destination, self.origin, dates)
        self.exact = roundtrip_rows(self.origin, self.destination)

    @property
    def has_data(self) -> bool:
        return bool(self.outbound or self.inbound or self.exact)

    def quote(self, depart: str, ret: str | None) -> dict | None:
        """The best evidence for this itinerary, with its basis stated.

        `observed` = a tracked round trip. `legs` = two one-way observations
        added together. `partial` = only one leg is known, which is reported as
        a floor rather than as a price — half a round trip is not a cheaper
        round trip.
        """
        if ret:
            exact = self.exact.get((depart, ret))
            if exact:
                return {**exact, "basis": "observed",
                        "basis_label": "已追蹤的來回票價"}
        out = self.outbound.get(depart)
        if not ret:
            if not out:
                return None
            return {**out, "basis": "observed", "basis_label": "單程觀測價"}
        back = self.inbound.get(ret)
        if out and back:
            return {
                "twd": out["twd"] + back["twd"],
                "out_twd": out["twd"],
                "ret_twd": back["twd"],
                "observed_at": max(filter(None, [out["observed_at"], back["observed_at"]]), default=None),
                "airline": out.get("airline"),
                "booking_url": out.get("booking_url"),
                "basis": "legs",
                "basis_label": "去程＋回程單程價相加",
            }
        known = out or back
        if known:
            return {**known, "basis": "partial", "basis_label": "只有單邊有觀測價，僅供參考",
                    "twd": known["twd"]}
        return None


def observed_dates(origin: str, destination: str) -> list[str]:
    """Departure dates with at least one one-way observation, ascending."""
    origin, destination = (origin or "").upper(), (destination or "").upper()
    with get_session() as session:
        rows = (
            session.query(TrackedFlight.date)
            .join(PriceHistory, PriceHistory.flight_id == TrackedFlight.id)
            .filter(TrackedFlight.id.like("%-OW"))
            .filter(TrackedFlight.origin == origin)
            .filter(TrackedFlight.destination == destination)
            .filter(PriceHistory.best_price > 0)
            .distinct()
            .all()
        )
    return sorted(row[0] for row in rows)


def destinations_with_prices(origin: str, from_date: str, to_date: str) -> dict[str, dict]:
    """Cheapest observed one-way fare per destination inside a date range.

    The first pass of the destination finder: 「預算兩萬五、四天、直飛」 has to
    start from somewhere, and the somewhere is 「這段期間我們看過哪些地方多少
    錢」. Returns min/median plus how many days were actually observed, because
    a single lucky Tuesday is not a price level.
    """
    origin = (origin or "").upper()
    with get_session() as session:
        rows = (
            session.query(
                TrackedFlight.destination,
                TrackedFlight.date,
                TrackedFlight.currency,
                func.max(PriceHistory.id),
                PriceHistory.best_price,
                PriceHistory.price_twd,
            )
            .join(PriceHistory, PriceHistory.flight_id == TrackedFlight.id)
            .filter(TrackedFlight.id.like("%-OW"))
            .filter(TrackedFlight.origin == origin)
            .filter(TrackedFlight.date >= from_date)
            .filter(TrackedFlight.date <= to_date)
            .filter(PriceHistory.best_price > 0)
            .group_by(TrackedFlight.destination, TrackedFlight.date)
            .all()
        )
    per_dest: dict[str, list[tuple[str, int]]] = {}
    for destination, day, currency, _max_id, price, price_twd in rows:
        twd = _twd(price, currency, price_twd)
        if twd:
            per_dest.setdefault(destination, []).append((day, twd))

    out = {}
    for destination, pairs in per_dest.items():
        prices = sorted(p for _, p in pairs)
        mid = prices[len(prices) // 2]
        cheapest_day = min(pairs, key=lambda item: item[1])[0]
        out[destination] = {
            "min_twd": prices[0],
            "median_twd": mid,
            "days_observed": len(prices),
            "cheapest_date": cheapest_day,
        }
    return out
