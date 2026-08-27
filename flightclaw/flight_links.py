"""Stable Google Flights search links.

Google no longer reliably applies the legacy ``#flt=...`` fragment.  Its
current search page expects a protobuf payload in the ``tfs`` query parameter.
Only the small subset needed for route/date links is encoded here, keeping
clickable links independent from a Google session or a particular fare token.
"""

from __future__ import annotations

import base64
import re
import urllib.parse


_AIRPORT_CODE = re.compile(r"^[A-Z0-9]{3,4}$")


def _varint(value: int) -> bytes:
    encoded = bytearray()
    while value > 0x7F:
        encoded.append((value & 0x7F) | 0x80)
        value >>= 7
    encoded.append(value)
    return bytes(encoded)


def _bytes_field(number: int, value: bytes) -> bytes:
    return _varint((number << 3) | 2) + _varint(len(value)) + value


def _int_field(number: int, value: int) -> bytes:
    return _varint(number << 3) + _varint(value)


def _airport(code: str) -> bytes:
    return _bytes_field(2, code.encode("ascii"))


def _leg(origin: str, destination: str, travel_date: str) -> bytes:
    return b"".join((
        _bytes_field(2, travel_date.encode("ascii")),
        _bytes_field(13, _airport(origin)),
        _bytes_field(14, _airport(destination)),
    ))


def _normalise_airport(value: str) -> str:
    code = (value or "").strip().upper()
    if not _AIRPORT_CODE.fullmatch(code):
        raise ValueError(f"Invalid airport code: {value!r}")
    return code


def search_results_url(
    origin: str,
    destination: str,
    date: str,
    return_date: str | None = None,
    currency: str | None = None,
) -> str:
    """Build a session-independent Google Flights route/date search URL."""
    origin = _normalise_airport(origin)
    destination = _normalise_airport(destination)
    currency = (currency or "TWD").strip().upper() or "TWD"

    legs = [_leg(origin, destination, date)]
    trip_type = 2  # ONE_WAY
    if return_date:
        legs.append(_leg(destination, origin, return_date))
        trip_type = 1  # ROUND_TRIP

    # Google Flights Info protobuf fields: data=3, passengers=8, seat=9,
    # trip=19. Passenger ADULT and seat ECONOMY both have enum value 1.
    payload = b"".join(_bytes_field(3, leg) for leg in legs)
    # Repeated protobuf enums are packed (wire type 2), hence passengers is a
    # one-byte payload rather than a plain varint field.
    payload += _bytes_field(8, _varint(1)) + _int_field(9, 1) + _int_field(19, trip_type)
    params = urllib.parse.urlencode({
        "tfs": base64.b64encode(payload).decode("ascii"),
        "hl": "zh-TW",
        "curr": currency,
    })
    return f"https://www.google.com/travel/flights/search?{params}"
