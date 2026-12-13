"""An official-site price must link to the site that actually shows it.

When Tigerair's or AirAsia's own price beats Google's, the saved fare is one
Google Flights does not have — so leaving the Google link on the booking
button sends you to a page showing a different number, which is worse than
showing no link at all. Both airlines publish a query-string format that lands
on the filled-in search (both taken from links the airlines put on their own
pages, and both checked in a real browser), so the button can go where the
price is.
"""

import sys
import unittest
import urllib.parse
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import database  # noqa: E402
import official_airasia  # noqa: E402
import official_price_check as opc  # noqa: E402
import official_tigerair  # noqa: E402
import scan_ops  # noqa: E402
import source_health  # noqa: E402

from _dbfixture import TempDatabase, make_flight  # noqa: E402


def query(url):
    return urllib.parse.parse_qs(urllib.parse.urlparse(url).query)


class TigerairLinkTests(unittest.TestCase):
    def test_one_way_carries_the_route_and_date(self):
        url = official_tigerair.booking_url("TPE", "NRT", date(2027, 1, 15))
        q = query(url)
        self.assertTrue(url.startswith("https://booking.tigerairtw.com/"))
        self.assertEqual(q["outbound"], ["TPE-NRT"])
        self.assertEqual(q["departureDate"], ["2027-01-15"])
        self.assertEqual(q["type"], ["oneWay"])
        self.assertNotIn("returnDate", q)

    def test_round_trip_adds_the_inbound_leg(self):
        url = official_tigerair.booking_url("TPE", "NRT", date(2027, 1, 15), date(2027, 1, 20))
        q = query(url)
        self.assertEqual(q["type"], ["roundTrip"])
        self.assertEqual(q["inbound"], ["NRT-TPE"])
        self.assertEqual(q["returnDate"], ["2027-01-20"])


class AirAsiaLinkTests(unittest.TestCase):
    def test_dates_use_the_day_first_format_the_site_expects(self):
        url = official_airasia.booking_url("TPE", "KUL", date(2027, 1, 15))
        q = query(url)
        self.assertEqual(q["departDate"], ["15/01/2027"])
        self.assertEqual(q["tripType"], ["O"])

    def test_round_trip_switches_trip_type_and_adds_the_return(self):
        q = query(official_airasia.booking_url("TPE", "KUL", date(2027, 1, 15), date(2027, 1, 20)))
        self.assertEqual(q["tripType"], ["R"])
        self.assertEqual(q["returnDate"], ["20/01/2027"])

    def test_it_asks_for_twd_and_airasia_operated_flights(self):
        """Both must match the price we saved: fetch_daily_prices filters to
        aaFlight rows, and the saved figure is already TWD. A page defaulting
        to MYR and Kiwi resales would show a different number."""
        q = query(official_airasia.booking_url("TPE", "KUL", date(2027, 1, 15)))
        self.assertEqual(q["currency"], ["TWD"])
        self.assertEqual(q["isAirasiaFlightOnly"], ["true"])

    def test_it_sends_the_full_parameter_set(self):
        """A partial query string is silently ignored by the search page — it
        falls back to an empty route on today's date. Dropping any of these
        turns the deep link back into a plain homepage visit."""
        q = query(official_airasia.booking_url("TPE", "KUL", date(2027, 1, 15)))
        for required in ("upsellWidget", "isOC", "isDC", "uce", "ancillaryAbTest",
                          "airlineProfile", "cabinClass", "type", "j"):
            self.assertIn(required, q, f"missing {required}")


class DispatchTests(unittest.TestCase):
    def test_it_routes_each_provider_to_its_own_site(self):
        tiger = opc.official_booking_url("tigerair_official", "TPE", "NRT", "2027-01-15")
        aa = opc.official_booking_url("airasia_official", "TPE", "KUL", "2027-01-15")
        self.assertIn("tigerairtw.com", tiger)
        self.assertIn("airasia.com", aa)

    def test_it_accepts_the_iso_strings_the_pipeline_stores(self):
        url = opc.official_booking_url("tigerair_official", "TPE", "NRT", "2027-01-15", "2027-01-20")
        self.assertEqual(query(url)["returnDate"], ["2027-01-20"])

    def test_no_provider_means_no_opinion(self):
        """None tells the caller to keep the Google link it already built,
        which is correct whenever Google's price is the one being saved."""
        self.assertIsNone(opc.official_booking_url(None, "TPE", "NRT", "2027-01-15"))
        self.assertIsNone(opc.official_booking_url("", "TPE", "NRT", "2027-01-15"))

    def test_an_unknown_provider_does_not_invent_a_link(self):
        self.assertIsNone(opc.official_booking_url("someone_else", "TPE", "NRT", "2027-01-15"))

    def test_an_unusable_date_falls_back_rather_than_building_a_broken_link(self):
        self.assertIsNone(opc.official_booking_url("tigerair_official", "TPE", "NRT", "not-a-date"))
        self.assertIsNone(opc.official_booking_url("tigerair_official", "TPE", "NRT", None))

    def test_a_bad_return_date_still_yields_a_usable_one_way_link(self):
        """Losing the return leg is a downgrade; losing the whole link is a
        dead booking button."""
        url = opc.official_booking_url("tigerair_official", "TPE", "NRT", "2027-01-15", "garbage")
        self.assertEqual(query(url)["type"], ["oneWay"])


class _Flight:
    """Google's answer: real, priced, and — for these tests — beatable."""
    class _Leg:
        airline = type("A", (), {"value": "China Airlines", "name": "CI"})()
    legs = [_Leg()]
    price = 9000.0


class PersistedLinkTests(unittest.TestCase):
    """The unit tests above prove the builders; these prove the pipeline
    actually stores what they build. A correct builder nobody calls would
    leave the booking button pointing at Google exactly as before."""

    FLIGHT_ID = "TPE-NRT-2027-01-15"

    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-officiallink-")
        self.db.start()
        with database.get_session() as session:
            session.add(make_flight(self.FLIGHT_ID))
            session.commit()
        self._real_attempt = scan_ops._attempt
        self._real_official = scan_ops.cheaper_official_price
        scan_ops._attempt = lambda f: (source_health.OK, _Flight(), "TWD", None)
        source_health.reset(scan_ops.SOURCE_NAME)

    def tearDown(self):
        scan_ops._attempt = self._real_attempt
        scan_ops.cheaper_official_price = self._real_official
        self.db.stop()

    def _saved_row(self):
        with database.get_session() as session:
            return (session.query(database.PriceHistory)
                    .order_by(database.PriceHistory.timestamp.desc()).first())

    def test_an_official_win_stores_the_airlines_own_link(self):
        scan_ops.cheaper_official_price = lambda *a, **k: (5899.0, "tigerair_official")
        outcome = scan_ops.refresh_flight(self.FLIGHT_ID, sleep=lambda _s: None)

        self.assertTrue(outcome.ok)
        self.assertEqual(outcome.price_provider, "tigerair_official")
        for url in (outcome.booking_url, self._saved_row().booking_url):
            self.assertIn("booking.tigerairtw.com", url)
            self.assertNotIn("google.com", url)
            q = query(url)
            self.assertEqual(q["outbound"], ["TPE-NRT"])
            self.assertEqual(q["departureDate"], ["2027-01-15"])

    def test_google_keeping_the_price_keeps_the_google_link(self):
        """The cross-check is a second opinion — when it doesn't win, nothing
        about the row should change, the link least of all."""
        scan_ops.cheaper_official_price = lambda *a, **k: None
        outcome = scan_ops.refresh_flight(self.FLIGHT_ID, sleep=lambda _s: None)

        self.assertTrue(outcome.ok)
        self.assertIsNone(outcome.price_provider)
        self.assertIn("google.com", self._saved_row().booking_url)


class PersistedRoundTripLinkTests(unittest.TestCase):
    FLIGHT_ID = "TPE-NRT-2027-01-15-RT"

    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-officiallink-rt-")
        self.db.start()
        with database.get_session() as session:
            session.add(make_flight(self.FLIGHT_ID, return_date="2027-01-20"))
            session.commit()
        self._real_attempt = scan_ops._attempt
        self._real_attempt_leg = scan_ops._attempt_leg
        self._real_official = scan_ops.cheaper_official_price
        scan_ops._attempt = lambda f: (source_health.OK, _Flight(), "TWD", None)
        scan_ops._attempt_leg = lambda o, d, dt, c, st: (source_health.OK, _Flight(), "TWD", None)
        source_health.reset(scan_ops.SOURCE_NAME)

    def tearDown(self):
        scan_ops._attempt = self._real_attempt
        scan_ops._attempt_leg = self._real_attempt_leg
        scan_ops.cheaper_official_price = self._real_official
        self.db.stop()

    def _link(self):
        with database.get_session() as session:
            return (session.query(database.PriceHistory)
                    .order_by(database.PriceHistory.timestamp.desc()).first().booking_url)

    def test_both_legs_on_one_airline_gets_a_real_round_trip_link(self):
        scan_ops.cheaper_official_price = lambda *a, **k: (4000.0, "tigerair_official")
        scan_ops.refresh_flight(self.FLIGHT_ID, sleep=lambda _s: None)

        q = query(self._link())
        self.assertEqual(q["type"], ["roundTrip"])
        self.assertEqual(q["outbound"], ["TPE-NRT"])
        self.assertEqual(q["inbound"], ["NRT-TPE"])
        self.assertEqual(q["returnDate"], ["2027-01-20"])

    def test_only_the_outbound_going_official_links_that_leg_one_way(self):
        """Half the itinerary priced elsewhere has no single correct page.
        Linking the leg that changed still beats Google, which has neither
        of the two numbers being shown."""
        def only_outbound(origin, destination, *a, **k):
            return (4000.0, "tigerair_official") if origin == "TPE" else None

        scan_ops.cheaper_official_price = only_outbound
        scan_ops.refresh_flight(self.FLIGHT_ID, sleep=lambda _s: None)

        q = query(self._link())
        self.assertEqual(q["type"], ["oneWay"])
        self.assertEqual(q["outbound"], ["TPE-NRT"])

    def test_only_the_return_going_official_links_the_return_leg(self):
        def only_return(origin, destination, *a, **k):
            return (4000.0, "tigerair_official") if origin == "NRT" else None

        scan_ops.cheaper_official_price = only_return
        scan_ops.refresh_flight(self.FLIGHT_ID, sleep=lambda _s: None)

        q = query(self._link())
        self.assertEqual(q["type"], ["oneWay"])
        self.assertEqual(q["outbound"], ["NRT-TPE"])
        self.assertEqual(q["departureDate"], ["2027-01-20"])


class FullYearScanLinkTests(unittest.TestCase):
    """The year scan feeds the 低價地圖 / vacation board — the same 訂 button,
    a different write path. Fixing only scan_ops would leave every scanned row
    still pointing at Google."""

    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-fullyear-link-")
        self.db.start()
        sys.path.insert(0, str(ROOT / "scripts"))
        import scan_fullyear
        self.scan_fullyear = scan_fullyear

    def tearDown(self):
        self.db.stop()

    def _url_for(self, flight_id):
        with database.get_session() as session:
            return (session.query(database.PriceHistory)
                    .filter(database.PriceHistory.flight_id == flight_id).first().booking_url)

    def test_an_official_price_is_stored_with_the_airlines_link(self):
        with database.get_session() as session:
            self.scan_fullyear.upsert_result(
                session, "TPE", "NRT", "2027-01-15", 5899, None, "TWD",
                provider="tigerair_official",
            )
        q = query(self._url_for("TPE-NRT-2027-01-15-OW"))
        self.assertEqual(q["outbound"], ["TPE-NRT"])
        self.assertEqual(q["departureDate"], ["2027-01-15"])

    def test_a_google_price_keeps_the_google_link(self):
        with database.get_session() as session:
            self.scan_fullyear.upsert_result(
                session, "TPE", "KIX", "2027-01-16", 7200, None, "TWD",
            )
        self.assertIn("google.com", self._url_for("TPE-KIX-2027-01-16-OW"))


class TestModeIsolationGuardTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-testmode-guard-")
        self.db.start()

    def tearDown(self):
        self.db.stop()

    def test_unpatched_scan_ops_fails_closed_in_test_mode(self):
        flight = make_flight("TPE-NRT-2027-01-15")
        cat1, res1, _cur1, msg1 = scan_ops._attempt(flight)
        self.assertEqual(cat1, source_health.CONNECTION)
        self.assertIsNone(res1)
        self.assertIn("test mode", msg1)

        cat2, res2, _cur2, msg2 = scan_ops._attempt_leg("TPE", "NRT", "2027-01-15", "ECONOMY", "ANY")
        self.assertEqual(cat2, source_health.CONNECTION)
        self.assertIsNone(res2)
        self.assertIn("test mode", msg2)

        self.assertIsNone(scan_ops._try_official("TPE", "NRT", "2027-01-15", 8000))


if __name__ == "__main__":
    unittest.main()
