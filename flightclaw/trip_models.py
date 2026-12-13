"""Tables for the trip layer: one plan, its cost history, its checklist, what
has been booked for it (stays and reservations), and what was actually spent.

Deliberately a separate module from `database.py`. Everything here hangs off
one idea that the flight tables do not have — **the trip**, as opposed to the
route. `tracked_flights` answers 「這條航線多少錢」; nothing in it can answer
「這趟要花多少、我要請幾天假、訂完之後還有什麼沒辦」, because those are
properties of a journey rather than of a fare.

`Trip` spans both sides of the purchase on purpose. A row starts as
`planning`（在追價、在算總成本）, becomes `booked` the moment you enter a PNR,
and the same row then drives the countdown and the checklist. Two tables would
mean re-entering the whole trip at the exact moment you least want to — and
would lose the price history that says whether you booked well.

Registered with the shared `Base`, so `init_db()`'s `create_all` builds them;
importing this module anywhere before init_db runs is all that is required.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

try:
    from .database import Base
except ImportError:  # loaded via sys.path, which is how every entry point runs
    from database import Base


def _utcnow():
    return datetime.now(timezone.utc)


class ClimateNormal(Base):
    """Observed monthly climate for one city, averaged over real past years.

    Not a curated table of 「東京春天很舒服」. Every row is computed from daily
    observations pulled from Open-Meteo's archive (ERA5 reanalysis), so
    `sample_years` is a real number and a city with no row reports
    「尚無氣候資料」 rather than a plausible-sounding invention — the same rule
    holidays.py applies to unpublished calendars.

    `rain_days` is the count of days with ≥1mm precipitation, which is the
    figure that actually changes a plan: 200mm falling in three storms and
    200mm drizzling over twenty days are different holidays.
    """

    __tablename__ = "climate_normals"

    city_code: Mapped[str] = mapped_column(String, primary_key=True)
    month: Mapped[int] = mapped_column(Integer, primary_key=True)
    temp_max: Mapped[float | None] = mapped_column(Float, nullable=True)
    temp_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    temp_mean: Mapped[float | None] = mapped_column(Float, nullable=True)
    precip_mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    rain_days: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Days at or below 0°C — the difference between "cold" and "you need boots".
    freeze_days: Mapped[float | None] = mapped_column(Float, nullable=True)
    sample_years: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str | None] = mapped_column(String, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class Trip(Base):
    """One journey being decided on, or already booked.

    The fields that look redundant against `tracked_flights` are not: a trip
    can outlive the tracked route (you booked, the route stopped being
    scanned), and `adults`/`rooms` exist here because occupancy is a property
    of the journey — it is what turns 「機票 8,000」 into 「兩個人一共 46,000」,
    and it is the single number that most changes the answer.
    """

    __tablename__ = "trips"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    origin: Mapped[str] = mapped_column(String, nullable=False)
    destination: Mapped[str] = mapped_column(String, nullable=False)
    city_code: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    depart_date: Mapped[str] = mapped_column(String, nullable=False, index=True)
    return_date: Mapped[str | None] = mapped_column(String, nullable=True)
    adults: Mapped[int] = mapped_column(Integer, default=2)
    rooms: Mapped[int] = mapped_column(Integer, default=1)
    # planning → booked → done. `travelling` is derived from the dates rather
    # than stored, because nobody remembers to update a status at the airport.
    status: Mapped[str] = mapped_column(String, default="planning", index=True)
    # Which tracked route and stay this trip is watching. Nullable: a trip
    # entered after booking elsewhere has neither, and still deserves a
    # countdown and a checklist.
    flight_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    stay_track_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # ---- booking facts, entered by the user when they actually buy ----
    booked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    booked_flight_twd: Mapped[float | None] = mapped_column(Float, nullable=True)
    booked_stay_twd: Mapped[float | None] = mapped_column(Float, nullable=True)
    pnr: Mapped[str | None] = mapped_column(String, nullable=True)
    airline: Mapped[str | None] = mapped_column(String, nullable=True)
    platform: Mapped[str | None] = mapped_column(String, nullable=True)
    # Local times as strings ("2027-01-15 09:20"), because they are facts about
    # a clock on a wall in another country, not instants to be re-zoned.
    outbound_dep: Mapped[str | None] = mapped_column(String, nullable=True)
    outbound_arr: Mapped[str | None] = mapped_column(String, nullable=True)
    inbound_dep: Mapped[str | None] = mapped_column(String, nullable=True)
    inbound_arr: Mapped[str | None] = mapped_column(String, nullable=True)
    outbound_terminal: Mapped[str | None] = mapped_column(String, nullable=True)
    stay_name: Mapped[str | None] = mapped_column(String, nullable=True)
    stay_free_cancel_until: Mapped[str | None] = mapped_column(String, nullable=True)
    # Whatever the user corrected in the cost estimate, as {key: twd}. An
    # estimate the user has overridden must never drift back to the guess.
    cost_overrides_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Who is going, by name (["Arthur", "小美"]), for splitting the expense ledger.
    # Separate from `adults` on purpose: `adults` prices the trip and is right
    # from the first search, names only matter once money is actually spent.
    travelers_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    open_jaw_return_origin: Mapped[str | None] = mapped_column(String, nullable=True)
    multi_city_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    trip_type: Mapped[str] = mapped_column(String, default="roundtrip")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class TripCostSnapshot(Base):
    """The whole-trip total as it stood at one moment.

    This table is the reason 「機票降 1,100、住宿漲 900，整趟只便宜 200」 can be
    said at all. Watching the fare alone cannot produce that sentence, and a
    notification that omits the other half is worse than silence: it prompts a
    purchase on half the evidence.
    """

    __tablename__ = "trip_cost_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trip_id: Mapped[str] = mapped_column(String, ForeignKey("trips.id", ondelete="CASCADE"),
                                         nullable=False, index=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)
    flight_twd: Mapped[float | None] = mapped_column(Float, nullable=True)
    stay_twd: Mapped[float | None] = mapped_column(Float, nullable=True)
    other_twd: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_twd: Mapped[float | None] = mapped_column(Float, nullable=True)
    # observed | mixed | estimated — how much of the total is real quotes.
    basis: Mapped[str | None] = mapped_column(String, nullable=True)


class TripChecklistItem(Base):
    """One thing to do before or during the trip, with a clock on it.

    `key` is stable and unique per trip so regenerating the auto items after a
    date change updates them instead of stacking a second copy — the failure
    mode that makes generated checklists useless by the third edit.
    """

    __tablename__ = "trip_checklist"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trip_id: Mapped[str] = mapped_column(String, ForeignKey("trips.id", ondelete="CASCADE"),
                                         nullable=False, index=True)
    key: Mapped[str] = mapped_column(String, nullable=False)
    label: Mapped[str] = mapped_column(String, nullable=False)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    # doc | checkin | transport | stay | weather | money | pack | custom
    kind: Mapped[str] = mapped_column(String, default="custom")
    due_date: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    done: Mapped[int] = mapped_column(Integer, default=0)
    # 1 = generated from the trip's own facts; user edits to an auto item set
    # this to 0 so regeneration stops overwriting them.
    auto: Mapped[int] = mapped_column(Integer, default=1)
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class CalendarBlock(Base):
    """A date range the user has already spoken for.

    The leave optimiser is worthless if it keeps proposing the week of a
    wedding. Two kinds, and the distinction matters: `busy` removes candidate
    windows entirely, while `leave_taken` still allows the window but tells the
    optimiser those days are already paid for out of the annual balance.
    """

    __tablename__ = "calendar_blocks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    start: Mapped[str] = mapped_column(String, nullable=False, index=True)
    end: Mapped[str] = mapped_column(String, nullable=False)
    # busy | leave_taken | prefer
    kind: Mapped[str] = mapped_column(String, default="busy")
    label: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class TripStay(Base):
    """One stretch of nights in one place. A trip has as many as it has hotels.

    `trips.stay_name` could only say 「住哪裡」 once, which is true for a
    four-night Osaka trip and false for 大阪三晚 → 京都兩晚. The second shape is
    the one where the answer matters most: the scheduler draws every day's
    first leg from the hotel, and with one hotel per trip the Kyoto days start
    from Osaka — 50 minutes of commute that no one booked.

    Nights are `[checkin_date, checkout_date)`, the same half-open range a
    booking site uses: checking out on the 15th means you did not sleep there
    on the 15th. Coordinates are optional; a stay without them still shows up
    on the page and in the checklist, it just cannot anchor a route.

    `trips.stay_name` / `stay_free_cancel_until` / `booked_stay_twd` stay on
    the trip as a summary that `trip_bookings` keeps in step with these rows,
    so the clients that only know the old fields (the iOS app, signals) keep
    reading something true.
    """

    __tablename__ = "trip_stays"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trip_id: Mapped[str] = mapped_column(String, ForeignKey("trips.id", ondelete="CASCADE"),
                                         nullable=False, index=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    checkin_date: Mapped[str] = mapped_column(String, nullable=False)
    checkout_date: Mapped[str] = mapped_column(String, nullable=False)
    # Local clock times ("15:00"). Booking-site defaults are not filled in:
    # a guessed check-in time is the one that makes you wait in a lobby.
    checkin_time: Mapped[str | None] = mapped_column(String, nullable=True)
    checkout_time: Mapped[str | None] = mapped_column(String, nullable=True)
    address: Mapped[str | None] = mapped_column(String, nullable=True)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    place_id: Mapped[str | None] = mapped_column(String, nullable=True)
    confirmation: Mapped[str | None] = mapped_column(String, nullable=True)
    platform: Mapped[str | None] = mapped_column(String, nullable=True)
    # Whole-stay total actually paid, all rooms, TWD.
    price_twd: Mapped[float | None] = mapped_column(Float, nullable=True)
    free_cancel_until: Mapped[str | None] = mapped_column(String, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    # manual | legacy (moved over from trips.stay_name)
    source: Mapped[str] = mapped_column(String, default="manual")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class TripReservation(Base):
    """Anything else booked for a fixed time: a train, a domestic flight, a
    rental car, a restaurant table, a tour.

    The trip's own outbound/inbound flight stays on `trips` — it is the thing
    the whole app is built around and has its own price history. These rows
    are the rest of the bookings, the ones that today live in an email inbox
    and that the day timeline cannot see: a 19:00 kaiseki reservation is a
    fact about Day 3 whether or not the scheduler knows it.

    Times are local wall-clock strings ("2027-01-16 08:12"), for the same
    reason as `Trip.outbound_dep`.
    """

    __tablename__ = "trip_reservations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trip_id: Mapped[str] = mapped_column(String, ForeignKey("trips.id", ondelete="CASCADE"),
                                         nullable=False, index=True)
    # flight | train | bus | ferry | car | taxi | restaurant | activity | other
    kind: Mapped[str] = mapped_column(String, default="other")
    title: Mapped[str] = mapped_column(String, nullable=False)
    start_at: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    end_at: Mapped[str | None] = mapped_column(String, nullable=True)
    # Transport has two ends; a restaurant has one place (`location`).
    from_name: Mapped[str | None] = mapped_column(String, nullable=True)
    to_name: Mapped[str | None] = mapped_column(String, nullable=True)
    location: Mapped[str | None] = mapped_column(String, nullable=True)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    confirmation: Mapped[str | None] = mapped_column(String, nullable=True)
    provider: Mapped[str | None] = mapped_column(String, nullable=True)
    price_twd: Mapped[float | None] = mapped_column(Float, nullable=True)
    # pending | confirmed | cancelled
    status: Mapped[str] = mapped_column(String, default="confirmed")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class TripExpense(Base):
    """Money actually spent, one row per payment.

    `trip_cost` answers 「大概要花多少」 before the trip; this answers 「實際花了
    多少、誰付的」 during and after it. The two are kept apart on purpose — an
    estimate the user overwrote with receipts stops being an estimate, and the
    whole point of the comparison is that both numbers survive.

    Booked flights, stays and reservations are **not** copied in here: their
    prices already live on their own rows, and `trip_expenses.summary` reads
    them from there. A copy would drift the first time a stay's price is edited.

    The TWD figure is frozen when the row is written, with the rate that made
    it. The rate on the day you paid is the one that matters; re-converting a
    month later would quietly change what the trip cost.
    """

    __tablename__ = "trip_expenses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trip_id: Mapped[str] = mapped_column(String, ForeignKey("trips.id", ondelete="CASCADE"),
                                         nullable=False, index=True)
    spent_on: Mapped[str | None] = mapped_column(String, nullable=True)
    # flight | stay | transfer | transport | food | activity | shopping | visa | other
    category: Mapped[str] = mapped_column(String, default="other")
    title: Mapped[str] = mapped_column(String, nullable=False)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    currency: Mapped[str] = mapped_column(String, default="TWD")
    amount_twd: Mapped[float] = mapped_column(Float, nullable=False)
    fx_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    fx_source: Mapped[str | None] = mapped_column(String, nullable=True)
    # Traveller names from trips.travelers_json. NULL payer = not tracked;
    # NULL split = shared by everyone on the trip.
    paid_by: Mapped[str | None] = mapped_column(String, nullable=True)
    split_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    client_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class TripMemory(Base):
    """Per-trip decision & preference memory."""

    __tablename__ = "trip_memory"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trip_id: Mapped[str] = mapped_column(String, nullable=False)
    key: Mapped[str] = mapped_column(String, nullable=False)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)


class TripRetrospective(Base):
    """Post-trip retrospective summary, stats, and Markdown/HTML report."""

    __tablename__ = "trip_retrospectives"

    trip_id: Mapped[str] = mapped_column(String, primary_key=True)
    rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pace_feedback: Mapped[str | None] = mapped_column(String, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    report_md: Mapped[str | None] = mapped_column(Text, nullable=True)
    report_html: Mapped[str | None] = mapped_column(Text, nullable=True)
    stats_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)


class TripShopping(Base):
    """Souvenir & shopping wishlist linked to tax-free threshold, itinerary districts, and baggage."""

    __tablename__ = "trip_shopping"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trip_id: Mapped[str] = mapped_column(String, nullable=False)
    title: Mapped[str] = mapped_column(String, nullable=False)
    category: Mapped[str | None] = mapped_column(String, default="souvenir")
    area_name: Mapped[str | None] = mapped_column(String, nullable=True)
    store_name: Mapped[str | None] = mapped_column(String, nullable=True)
    recipient: Mapped[str | None] = mapped_column(String, nullable=True)
    est_jpy: Mapped[float | None] = mapped_column(Float, nullable=True)
    est_twd: Mapped[float | None] = mapped_column(Float, nullable=True)
    tax_free_eligible: Mapped[int] = mapped_column(Integer, default=0)
    bought: Mapped[int] = mapped_column(Integer, default=0)
    actual_twd: Mapped[float | None] = mapped_column(Float, nullable=True)
    weight_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)


class TripShare(Base):
    """Token-scoped read-only companion share page."""

    __tablename__ = "trip_shares"

    token: Mapped[str] = mapped_column(String, primary_key=True)
    trip_id: Mapped[str] = mapped_column(String, nullable=False)
    title: Mapped[str | None] = mapped_column(String, nullable=True)
    active: Mapped[int] = mapped_column(Integer, default=1)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class TripShareVote(Base):
    """Companion vote / comment on a shared itinerary candidate or stop."""

    __tablename__ = "trip_share_votes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token: Mapped[str] = mapped_column(String, nullable=False)
    item_key: Mapped[str] = mapped_column(String, nullable=False)
    voter_name: Mapped[str] = mapped_column(String, nullable=False)
    vote: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class ProactiveSuggestion(Base):
    """Proactive guardian suggestion (rain backup, cheaper refundable rebook, etc.)."""

    __tablename__ = "proactive_suggestions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trip_id: Mapped[str] = mapped_column(String, nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    dedup_key: Mapped[str] = mapped_column(String, nullable=False)
    title: Mapped[str] = mapped_column(String, nullable=False)
    detail_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str | None] = mapped_column(String, default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    acted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
