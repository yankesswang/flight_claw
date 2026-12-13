#!/usr/bin/env python3
# Run with: python3 server.py
"""FlightClaw MCP Server - flight search, tracking, trips, itinerary, stays, and FX as MCP tools & resources."""

from __future__ import annotations

import inspect
import json
import os
import sys
import urllib.parse
from datetime import datetime, timedelta
from typing import Any, Callable, Optional

from mcp.server.fastmcp import FastMCP

_ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
_SCRIPTS_DIR = os.path.join(_ROOT_DIR, "scripts")
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from fli.models import (
    Airport,
    DateSearchFilters,
    FlightSearchFilters,
    FlightSegment,
    PassengerInfo,
    SeatType,
    TripType,
)
from fli.search import SearchDates
from helpers import (
    SEAT_MAP,
    STOPS_MAP,
    build_filters,
    expand_routes,
    format_duration,
    format_flight,
    parse_airlines,
)
from search_utils import fmt_price, offer_total, search_with_currency
from tracking import register_tracking_tools

from fetchers import install_fli_proxy_rotation

# SearchDates below bypasses FetcherChain, so give it the proxy pool as well.
# No-op unless FLIGHTCLAW_PROXIES is configured.
install_fli_proxy_rotation()

mcp = FastMCP("flightclaw")

BOOKING_BASE_URL = "https://www.google.com/travel/flights/booking?tfs="

LEGACY_MCP_TOOLS: frozenset[str] = frozenset({
    "search_flights",
    "search_dates",
    "book_flight",
    "track_flight",
    "check_prices",
    "list_tracked",
    "remove_tracked",
})

COLLISION_ALIASES: dict[str, str] = {
    "search_flights": "fc_search_flights",
    "track_flight": "fc_track_flight",
    "list_tracked": "fc_list_tracked",
}

_JSON_TYPE_MAP: dict[str, Any] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
    "array": list[Any],
    "object": dict[str, Any],
}


def _import_local(name: str):
    try:
        return __import__(f"{__package__}.{name}", fromlist=[name]) if __package__ else __import__(name)
    except ImportError:
        return __import__(name)


@mcp.tool()
def search_flights(
    origin: str,
    destination: str,
    date: str,
    date_to: str | None = None,
    return_date: str | None = None,
    cabin: str = "ECONOMY",
    stops: str = "ANY",
    results: int = 5,
    adults: int = 1,
    children: int = 0,
    infants_in_seat: int = 0,
    infants_on_lap: int = 0,
    airlines: str | None = None,
    max_price: int | None = None,
    max_duration: int | None = None,
    earliest_departure: int | None = None,
    latest_departure: int | None = None,
    earliest_arrival: int | None = None,
    latest_arrival: int | None = None,
    max_layover_duration: int | None = None,
    sort_by: str | None = None,
) -> str:
    """Search Google Flights for prices on a route. Returns booking links for each result.

    Args:
        origin: Origin IATA code(s), comma-separated (e.g. LHR or LHR,MAN)
        destination: Destination IATA code(s), comma-separated (e.g. JFK or JFK,EWR)
        date: Departure date (YYYY-MM-DD)
        date_to: End of date range (YYYY-MM-DD), searches each day inclusive
        return_date: Return date for round trips (YYYY-MM-DD)
        cabin: ECONOMY, PREMIUM_ECONOMY, BUSINESS, or FIRST
        stops: ANY, NON_STOP, ONE_STOP, or TWO_STOPS
        results: Number of results per search (default 5)
        adults: Number of adult passengers (default 1)
        children: Number of child passengers (default 0)
        infants_in_seat: Number of infants in seat (default 0)
        infants_on_lap: Number of infants on lap (default 0)
        airlines: Filter to specific airlines, comma-separated IATA codes (e.g. BA,AA,DL)
        max_price: Maximum price in USD
        max_duration: Maximum total flight duration in minutes
        earliest_departure: Earliest departure hour 0-23 (e.g. 8 for 8am)
        latest_departure: Latest departure hour 1-23 (e.g. 20 for 8pm)
        earliest_arrival: Earliest arrival hour 0-23
        latest_arrival: Latest arrival hour 1-23
        max_layover_duration: Maximum layover time in minutes
        sort_by: Sort results by BEST, CHEAPEST, DEPARTURE, ARRIVAL, or DURATION
    """
    combos = expand_routes(origin, destination, date, date_to)
    output = []
    total = 0

    for orig_code, dest_code, d in combos:
        try:
            filters = build_filters(
                orig_code, dest_code, d, return_date, cabin, stops,
                adults, children, infants_in_seat, infants_on_lap,
                airlines, max_price, max_duration,
                earliest_departure, latest_departure,
                earliest_arrival, latest_arrival,
                max_layover_duration, sort_by,
            )
        except KeyError as e:
            output.append(f"Unknown airport code: {e}")
            continue

        search_results, currency = search_with_currency(filters, top_n=results)

        if not search_results:
            output.append(f"{orig_code} -> {dest_code} on {d}: No flights found")
            continue

        output.append(f"\n{orig_code} -> {dest_code} on {d} ({currency}):")
        is_round_trip = bool(return_date)

        for i, (result, token) in enumerate(search_results[:results], 1):
            if is_round_trip and isinstance(result, tuple):
                outbound, ret = result
                # Google prices a round trip as a whole, so only the pairing has
                # a price — the individual legs are printed without one.
                output.append(f"\nOption {i}: {fmt_price(offer_total(result), currency)} total")
                output.append(f"  Outbound: {format_flight(outbound, currency, show_price=False)}")
                output.append(f"  Return: {format_flight(ret, currency, show_price=False)}")
            else:
                flight = result[0] if isinstance(result, tuple) else result
                output.append(format_flight(flight, currency, index=i))

            if token:
                encoded_token = urllib.parse.quote(token, safe="")
                output.append(f"  Book: {BOOKING_BASE_URL}{encoded_token}")
            total += 1

    if len(combos) > 1:
        output.append(f"\nSearched {len(combos)} route/date combination(s). {total} total result(s).")

    return "\n".join(output)


@mcp.tool()
def search_dates(
    origin: str,
    destination: str,
    from_date: str,
    to_date: str,
    return_date: str | None = None,
    trip_duration: int | None = None,
    cabin: str = "ECONOMY",
    stops: str = "ANY",
    adults: int = 1,
    children: int = 0,
    infants_in_seat: int = 0,
    infants_on_lap: int = 0,
    airlines: str | None = None,
    max_price: int | None = None,
    max_duration: int | None = None,
) -> str:
    """Find the cheapest dates to fly across a date range (calendar view).

    Args:
        origin: Origin IATA code (e.g. LHR)
        destination: Destination IATA code (e.g. JFK)
        from_date: Start of date range (YYYY-MM-DD)
        to_date: End of date range (YYYY-MM-DD)
        return_date: Return date for round trips (YYYY-MM-DD). Use trip_duration instead for flexible returns.
        trip_duration: Number of days between outbound and return (e.g. 7 for a week). Makes this a round-trip search.
        cabin: ECONOMY, PREMIUM_ECONOMY, BUSINESS, or FIRST
        stops: ANY, NON_STOP, ONE_STOP, or TWO_STOPS
        adults: Number of adult passengers (default 1)
        children: Number of child passengers (default 0)
        infants_in_seat: Number of infants in seat (default 0)
        infants_on_lap: Number of infants on lap (default 0)
        airlines: Filter to specific airlines, comma-separated IATA codes (e.g. BA,AA,DL)
        max_price: Maximum price in USD
        max_duration: Maximum total flight duration in minutes
    """
    try:
        orig = Airport[origin.strip().upper()]
        dest = Airport[destination.strip().upper()]
    except KeyError as e:
        return f"Unknown airport code: {e}"

    is_round_trip = return_date is not None or trip_duration is not None
    trip_type = TripType.ROUND_TRIP if is_round_trip else TripType.ONE_WAY

    duration = trip_duration
    if return_date and not trip_duration:
        d1 = datetime.strptime(from_date, "%Y-%m-%d").date()
        d2 = datetime.strptime(return_date, "%Y-%m-%d").date()
        duration = (d2 - d1).days

    segments = [FlightSegment(
        departure_airport=[[orig, 0]],
        arrival_airport=[[dest, 0]],
        travel_date=from_date,
    )]
    if is_round_trip:
        ret_date = return_date or (datetime.strptime(from_date, "%Y-%m-%d") + timedelta(days=duration)).strftime("%Y-%m-%d")
        segments.append(FlightSegment(
            departure_airport=[[dest, 0]],
            arrival_airport=[[orig, 0]],
            travel_date=ret_date,
        ))

    from fli.models import PriceLimit
    price_limit = PriceLimit(max_price=max_price) if max_price else None

    filters = DateSearchFilters(
        trip_type=trip_type,
        passenger_info=PassengerInfo(
            adults=adults, children=children,
            infants_in_seat=infants_in_seat, infants_on_lap=infants_on_lap,
        ),
        flight_segments=segments,
        seat_type=SEAT_MAP.get(cabin, SeatType.ECONOMY),
        stops=STOPS_MAP.get(stops),
        airlines=parse_airlines(airlines),
        price_limit=price_limit,
        max_duration=max_duration,
        from_date=from_date,
        to_date=to_date,
        duration=duration,
    )

    searcher = SearchDates()
    date_results = searcher.search(filters)

    if not date_results:
        return f"No prices found for {origin} -> {destination} between {from_date} and {to_date}"

    date_results.sort(key=lambda r: r.price)

    output = [f"{origin} -> {destination} cheapest dates ({cabin}):"]
    for r in date_results:
        if isinstance(r.date, tuple) and len(r.date) == 2:
            output.append(f"  {r.date[0].strftime('%Y-%m-%d')} -> {r.date[1].strftime('%Y-%m-%d')}: ${r.price:,.0f}")
        else:
            d = r.date[0] if isinstance(r.date, tuple) else r.date
            output.append(f"  {d.strftime('%Y-%m-%d')}: ${r.price:,.0f}")

    output.append(f"\n{len(date_results)} date(s) found. Cheapest: ${date_results[0].price:,.0f}")
    return "\n".join(output)


@mcp.tool()
def book_flight(
    booking_token: str,
    passenger_first_name: str | None = None,
    passenger_last_name: str | None = None,
    passenger_email: str | None = None,
    passenger_phone: str | None = None,
) -> str:
    """Open a Google Flights booking page for a specific flight. Use after search_flights.

    The booking_token comes from the "Book:" URL in search results (the part after fli=).
    After calling this tool, use Chrome browser automation to navigate to the URL and
    complete the booking.

    Args:
        booking_token: The booking token from search results (from the Book URL)
        passenger_first_name: Passenger's first name (optional, for form filling)
        passenger_last_name: Passenger's last name (optional, for form filling)
        passenger_email: Contact email (optional, for form filling)
        passenger_phone: Contact phone number (optional, for form filling)
    """
    encoded_token = urllib.parse.quote(booking_token, safe="")
    booking_url = f"{BOOKING_BASE_URL}{encoded_token}"

    lines = [f"Booking URL: {booking_url}", ""]
    lines.append("To complete this booking, use Chrome automation to:")
    lines.append("1. Navigate to the booking URL above")
    lines.append("2. Select a booking option from the available airlines/OTAs")

    if any([passenger_first_name, passenger_last_name, passenger_email, passenger_phone]):
        lines.append("3. Fill in passenger details:")
        if passenger_first_name:
            lines.append(f"   - First name: {passenger_first_name}")
        if passenger_last_name:
            lines.append(f"   - Last name: {passenger_last_name}")
        if passenger_email:
            lines.append(f"   - Email: {passenger_email}")
        if passenger_phone:
            lines.append(f"   - Phone: {passenger_phone}")
        lines.append("4. Proceed to payment page and confirm with user before paying")
    else:
        lines.append("3. Proceed through booking flow to payment")
        lines.append("4. Confirm with user before completing payment")

    return "\n".join(lines)


# Register the 4 legacy tracking tools on our mcp instance
register_tracking_tools(mcp)


# ---------- Full Tool Registry Bridge (P1-8) ----------

def _make_mcp_wrapper(mcp_name: str, fn_spec: dict, impl: Callable) -> Callable:
    """Wrap a `tool_registry.TOOL_IMPLS` function with an explicit signature from its JSON schema."""
    params_schema = fn_spec.get("parameters") or {}
    props = params_schema.get("properties") or {}
    required = set(params_schema.get("required") or [])

    ordered_names = [k for k in props if k in required] + [k for k in props if k not in required]
    sig_params: list[inspect.Parameter] = []
    annotations: dict[str, Any] = {"return": str}

    for pname in ordered_names:
        prop = props.get(pname) or {}
        py_type = _JSON_TYPE_MAP.get(prop.get("type"), Any)
        if pname in required:
            sig_params.append(
                inspect.Parameter(pname, inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=py_type)
            )
            annotations[pname] = py_type
        else:
            opt_type = Optional[py_type] if py_type is not Any else Any
            sig_params.append(
                inspect.Parameter(
                    pname,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    default=None,
                    annotation=opt_type,
                )
            )
            annotations[pname] = opt_type

    sig = inspect.Signature(sig_params, return_annotation=str)

    def _wrapper(*args, **kwargs) -> str:
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        call_kwargs = {k: v for k, v in bound.arguments.items() if v is not None}
        result = impl(**call_kwargs)
        if isinstance(result, str):
            return result
        return json.dumps(result, ensure_ascii=False, default=str)

    _wrapper.__name__ = mcp_name
    _wrapper.__doc__ = fn_spec.get("description") or ""
    _wrapper.__annotations__ = annotations
    _wrapper.__signature__ = sig
    return _wrapper


def register_registry_tools(target_mcp: FastMCP) -> list[str]:
    """Register all non-colliding `tool_registry` tools plus `fc_*` collision aliases."""
    tool_registry = _import_local("tool_registry")
    tool_registry.ensure_populated()

    existing = set()
    tool_manager = getattr(target_mcp, "_tool_manager", None)
    if tool_manager is not None and hasattr(tool_manager, "_tools"):
        existing = set(tool_manager._tools.keys())

    registered: list[str] = []
    for schema in tool_registry.TOOL_SCHEMAS:
        fn_spec = schema.get("function") or {}
        reg_name = fn_spec.get("name")
        if not reg_name:
            continue
        impl = tool_registry.TOOL_IMPLS.get(reg_name)
        if impl is None:
            continue

        mcp_name = COLLISION_ALIASES.get(reg_name, reg_name)
        if mcp_name in LEGACY_MCP_TOOLS:
            mcp_name = f"fc_{reg_name}"
        if mcp_name in existing:
            continue

        wrapper = _make_mcp_wrapper(mcp_name, fn_spec, impl)
        target_mcp.add_tool(
            wrapper,
            name=mcp_name,
            description=fn_spec.get("description") or "",
        )
        existing.add(mcp_name)
        registered.append(mcp_name)

    return registered


register_registry_tools(mcp)


# ---------- MCP Resources (P1-8) ----------

@mcp.resource("trip://{trip_id}/overview", mime_type="application/json")
def resource_trip_overview(trip_id: str) -> str:
    """Read full trip overview (booking status, stays coverage, budget, checklist, climate)."""
    trips_mod = _import_local("trips")
    data = trips_mod.dashboard(trip_id)
    if data is None:
        return json.dumps({"error": "Trip not found", "trip_id": trip_id}, ensure_ascii=False)
    return json.dumps(data, ensure_ascii=False, default=str)


@mcp.resource("itinerary://{trip_id}/plan", mime_type="application/json")
def resource_itinerary_plan(trip_id: str) -> str:
    """Read scheduled day-by-day itinerary and candidate pool for a trip."""
    itinerary_mod = _import_local("itinerary")
    data = itinerary_mod.plan(trip_id)
    if data is None:
        return json.dumps({"error": "Itinerary not found", "trip_id": trip_id}, ensure_ascii=False)
    return json.dumps(data, ensure_ascii=False, default=str)


@mcp.resource("deals://opportunities", mime_type="application/json")
def resource_deals_opportunities() -> str:
    """Read current flight deal opportunities and urgency signals."""
    today_mod = _import_local("today")
    data = today_mod.opportunities(limit=10)
    return json.dumps(data, ensure_ascii=False, default=str)


@mcp.resource("fx://rates", mime_type="application/json")
def resource_fx_rates() -> str:
    """Read current TWD FX rates, freshness status, and tracked currencies."""
    fx_mod = _import_local("fx")
    fx_track_mod = _import_local("fx_track")
    if (
        os.environ.get("FLIGHTCLAW_TEST_MODE") == "1"
        and fx_mod.status().get("source") == "none"
        and getattr(fx_mod._fetch_rates, "__module__", "") == "fx"
    ):
        rates_data = dict(fx_mod.DEFAULT_TWD_RATES)
        fx_status = {**fx_mod.status(), "source": "fallback", "currencies": len(rates_data)}
    else:
        rates_data = fx_mod.rates()
        fx_status = fx_mod.status()
    try:
        tracked = fx_track_mod.list_tracked()
    except Exception:
        tracked = []
    return json.dumps(
        {
            "rates": rates_data,
            "status": fx_status,
            "tracked": tracked,
        },
        ensure_ascii=False,
        default=str,
    )


if __name__ == "__main__":
    mcp.run()
