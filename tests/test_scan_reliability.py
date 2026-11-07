"""Failure classification, backoff, and the rule that a failed scan keeps the
last good price.

The single most misleading thing this app could do was render "Google is
soft-blocking us", "the network is down" and "this route has no flights on sale
yet" identically — as a blank. You cannot tell from a blank whether to retry,
wait, or stop watching. And a failed refresh must never make a tracked route
look like it has no flights, because that is indistinguishable from the fare
having vanished.
"""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import database  # noqa: E402
import scan_ops  # noqa: E402
import source_health  # noqa: E402

from _dbfixture import TempDatabase, add_price, make_flight  # noqa: E402


class ClassificationTests(unittest.TestCase):
    def test_rate_limiting_is_recognised_however_it_is_phrased(self):
        for message in ("HTTP Error 429: Too Many Requests", "rate limit exceeded",
                        "429 Client Error"):
            self.assertEqual(
                source_health.classify_exception(Exception(message)),
                source_health.RATE_LIMITED, message,
            )

    def test_network_faults_are_separated_from_rate_limiting(self):
        for exc in (TimeoutError("timed out"), OSError("Connection reset by peer"),
                    Exception("SSL handshake failed"), Exception("proxy error")):
            self.assertEqual(source_health.classify_exception(exc), source_health.CONNECTION)

    def test_anything_unrecognised_falls_through_to_error_not_a_guess(self):
        self.assertEqual(source_health.classify_exception(ValueError("weird")),
                         source_health.ERROR)

    def test_empty_far_in_the_future_is_not_on_sale_yet_not_a_failure(self):
        """A year-long scan is mostly future dates; calling those failures is noise."""
        far = (datetime.now(timezone.utc) + timedelta(days=350)).strftime("%Y-%m-%d")
        near = (datetime.now(timezone.utc) + timedelta(days=30)).strftime("%Y-%m-%d")
        self.assertEqual(source_health.classify_empty(far), source_health.NOT_ON_SALE)
        self.assertEqual(source_health.classify_empty(near), source_health.NO_FLIGHTS)

    def test_every_category_has_a_human_label(self):
        for category in (source_health.OK, source_health.RATE_LIMITED,
                         source_health.SOFT_BLOCKED, source_health.CONNECTION,
                         source_health.NO_FLIGHTS, source_health.NOT_ON_SALE,
                         source_health.INVALID_PRICE, source_health.ERROR):
            self.assertNotEqual(source_health.label(category), category)


class SourceHealthTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-health-")
        self.db.start()

    def tearDown(self):
        self.db.stop()

    def test_a_streak_of_hard_failures_pauses_the_source(self):
        for _ in range(source_health.PAUSE_AFTER_FAILURES):
            source_health.record_failure("google_flights", source_health.RATE_LIMITED, "429")
        self.assertTrue(source_health.is_paused("google_flights"))

    def test_no_flights_never_pauses_a_healthy_source(self):
        """Scanning a year of unsold dates must not bench a working source."""
        for _ in range(source_health.PAUSE_AFTER_FAILURES * 3):
            source_health.record_failure("google_flights", source_health.NOT_ON_SALE)
        self.assertFalse(source_health.is_paused("google_flights"))
        state = next(s for s in source_health.all_sources() if s["name"] == "google_flights")
        self.assertEqual(state["consecutive_failures"], 0)

    def test_one_success_clears_the_streak_and_lifts_the_pause(self):
        for _ in range(source_health.PAUSE_AFTER_FAILURES):
            source_health.record_failure("google_flights", source_health.CONNECTION, "down")
        source_health.record_ok("google_flights")
        self.assertFalse(source_health.is_paused("google_flights"))

    def test_manual_reset_lifts_a_pause(self):
        for _ in range(source_health.PAUSE_AFTER_FAILURES):
            source_health.record_failure("google_flights", source_health.RATE_LIMITED, "429")
        source_health.reset("google_flights")
        self.assertFalse(source_health.is_paused("google_flights"))

    def test_reported_state_carries_the_success_rate_and_last_category(self):
        source_health.record_ok("google_flights")
        source_health.record_ok("google_flights")
        source_health.record_failure("google_flights", source_health.RATE_LIMITED, "429")
        state = next(s for s in source_health.all_sources() if s["name"] == "google_flights")
        self.assertEqual(state["ok_count"], 2)
        self.assertEqual(state["fail_count"], 1)
        self.assertAlmostEqual(state["success_rate"], 66.7, places=1)
        self.assertEqual(state["last_category"], source_health.RATE_LIMITED)
        self.assertIn("429", state["last_category_label"])


class RefreshFlightTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-refresh-")
        self.db.start()
        with database.get_session() as session:
            session.add(make_flight("TPE-NRT-2027-01-15"))
            add_price(session, "TPE-NRT-2027-01-15", 8800,
                      datetime.now(timezone.utc) - timedelta(days=2))
            session.commit()
        self._real_attempt = scan_ops._attempt
        # Otherwise every test here also makes a real network call to
        # Tigerair/AirAsia's live pricing and asserts against Google's mocked
        # figure regardless of which one is actually cheaper today — see
        # official_price_check. Provenance of *that* cross-check has its own
        # tests; these are about refresh_flight's retry/classify/persist logic.
        self._real_official = scan_ops.cheaper_official_price
        scan_ops.cheaper_official_price = lambda *a, **k: None
        self.slept = []

    def tearDown(self):
        scan_ops._attempt = self._real_attempt
        scan_ops.cheaper_official_price = self._real_official
        self.db.stop()

    def _refresh(self, **kwargs):
        return scan_ops.refresh_flight(
            "TPE-NRT-2027-01-15", sleep=self.slept.append, **kwargs,
        )

    def test_a_failed_refresh_writes_no_price_and_keeps_the_last_good_one(self):
        """Otherwise one bad night makes a tracked route look like it has no flights."""
        scan_ops._attempt = lambda f: (source_health.RATE_LIMITED, None, None, "429")
        outcome = self._refresh()

        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.category, source_health.RATE_LIMITED)
        self.assertEqual(outcome.last_known["price"], 8800)
        self.assertEqual(outcome.last_known["age_seconds"] // 3600, 48)
        with database.get_session() as session:
            self.assertEqual(
                session.query(database.PriceHistory)
                .filter(database.PriceHistory.flight_id == "TPE-NRT-2027-01-15").count(),
                1,   # unchanged: nothing was written, nothing was destroyed
            )

    def test_retryable_failures_back_off_exponentially(self):
        scan_ops._attempt = lambda f: (source_health.RATE_LIMITED, None, None, "429")
        outcome = self._refresh()
        self.assertEqual(outcome.attempts, scan_ops.MAX_ATTEMPTS)
        self.assertEqual(len(self.slept), scan_ops.MAX_ATTEMPTS - 1)
        self.assertGreater(self.slept[1], self.slept[0])   # exponential, plus jitter

    def test_no_flights_is_not_retried(self):
        """Retrying 「這天沒有班次」 just triples request volume for the same answer."""
        scan_ops._attempt = lambda f: (source_health.NO_FLIGHTS, None, None, None)
        outcome = self._refresh()
        self.assertEqual(outcome.attempts, 1)
        self.assertEqual(self.slept, [])

    def test_a_paused_source_is_not_called_at_all(self):
        for _ in range(source_health.PAUSE_AFTER_FAILURES):
            source_health.record_failure(scan_ops.SOURCE_NAME, source_health.RATE_LIMITED, "429")
        calls = []
        scan_ops._attempt = lambda f: calls.append(f) or (source_health.OK, None, None, None)
        outcome = self._refresh()
        self.assertFalse(outcome.ok)
        self.assertEqual(calls, [])
        self.assertEqual(outcome.last_known["price"], 8800)

    def test_a_successful_refresh_records_full_provenance(self):
        class Leg:
            airline = type("A", (), {"value": "China Airlines", "name": "CI"})()

        class Flight:
            legs = [Leg()]
            price = 7200.0

        scan_ops._attempt = lambda f: (source_health.OK, Flight(), "TWD", None)
        outcome = self._refresh(source="daily_check")

        self.assertTrue(outcome.ok)
        self.assertEqual(outcome.price, 7200.0)
        with database.get_session() as session:
            row = (
                session.query(database.PriceHistory)
                .order_by(database.PriceHistory.timestamp.desc()).first()
            )
            self.assertEqual(row.best_price, 7200.0)
            self.assertEqual(row.currency, "TWD")
            self.assertEqual(row.price_twd, 7200)
            self.assertEqual(row.source, "daily_check")
            self.assertEqual(row.fx_source, "identity")

    def test_a_deleted_route_reports_cleanly_instead_of_raising(self):
        outcome = scan_ops.refresh_flight("does-not-exist", sleep=self.slept.append)
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.category, source_health.ERROR)


class _Leg:
    def __init__(self, name):
        self.airline = type("A", (), {"value": name, "name": name})()


class _Flight:
    def __init__(self, price, airline_name=None):
        self.price = price
        self.legs = [_Leg(airline_name)] if airline_name else []


class RefreshRoundTripFlightTests(unittest.TestCase):
    """A round trip prices as 去程單程 + 回程單程, summed in TWD — the same
    method /api/vacations uses — instead of one combined round-trip search.
    See scan_ops._refresh_round_trip."""

    FLIGHT_ID = "TPE-NRT-2027-01-15-RT-2027-01-22"

    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-rt-refresh-")
        self.db.start()
        with database.get_session() as session:
            session.add(make_flight(self.FLIGHT_ID, return_date="2027-01-22"))
            session.commit()
        self._real_attempt_leg = scan_ops._attempt_leg
        self._real_official = scan_ops.cheaper_official_price  # see RefreshFlightTests.setUp
        scan_ops.cheaper_official_price = lambda *a, **k: None
        self.slept = []

    def tearDown(self):
        scan_ops._attempt_leg = self._real_attempt_leg
        scan_ops.cheaper_official_price = self._real_official
        self.db.stop()

    def _refresh(self, **kwargs):
        return scan_ops.refresh_flight(self.FLIGHT_ID, sleep=self.slept.append, **kwargs)

    def test_price_is_the_two_legs_summed_in_twd(self):
        calls = []

        def fake_leg(origin, destination, date, cabin, stops):
            calls.append((origin, destination, date))
            if origin == "TPE":
                return source_health.OK, _Flight(4000.0, "長榮"), "TWD", None
            return source_health.OK, _Flight(4500.0, "全日空"), "TWD", None

        scan_ops._attempt_leg = fake_leg
        outcome = self._refresh()

        self.assertTrue(outcome.ok)
        self.assertEqual(outcome.price, 8500.0)
        self.assertEqual(outcome.currency, "TWD")
        self.assertEqual(outcome.airline, "長榮 / 全日空")
        # 去程先搜、回程後搜，且回程要用「目的地→出發地／回程日」查，不是原地重查去程。
        self.assertEqual(
            [(o, d, dt) for o, d, dt in calls],
            [("TPE", "NRT", "2027-01-15"), ("NRT", "TPE", "2027-01-22")],
        )
        with database.get_session() as session:
            row = (
                session.query(database.PriceHistory)
                .order_by(database.PriceHistory.timestamp.desc()).first()
            )
            self.assertEqual(row.best_price, 8500.0)
            self.assertEqual(row.currency, "TWD")
            self.assertEqual(row.price_twd, 8500)
            # 加總之外，每一腿自己多少錢、哪家航空也要留下來 —— 抽屜要能說
            # 「去程 4,000 長榮 / 回程 4,500 全日空」，而不是一個數字配 "A / B"。
            legs = scan_ops.legs_from_row(row)
            self.assertEqual(legs["outbound"]["price_twd"], 4000)
            self.assertEqual(legs["outbound"]["airline"], "長榮")
            self.assertEqual((legs["outbound"]["origin"], legs["outbound"]["destination"],
                              legs["outbound"]["date"]), ("TPE", "NRT", "2027-01-15"))
            self.assertEqual(legs["return"]["price_twd"], 4500)
            self.assertEqual(legs["return"]["airline"], "全日空")
            self.assertEqual((legs["return"]["origin"], legs["return"]["destination"],
                              legs["return"]["date"]), ("NRT", "TPE", "2027-01-22"))
            # 每腿各有自己的單程訂票連結，不是共用來回票那一條。
            self.assertNotEqual(legs["outbound"]["booking_url"], legs["return"]["booking_url"])
        self.assertEqual(outcome.legs["outbound"]["price_twd"], 4000)

    def test_an_official_site_win_drops_googles_segments_from_that_leg(self):
        """The Tigerair quote has no schedule; Google's cheapest segments are a
        different flight. Pairing the two would label the wrong plane."""
        scan_ops.cheaper_official_price = (
            lambda origin, destination, d, twd: (3500.0, "tigerair_official") if origin == "TPE" else None
        )

        def fake_leg(origin, destination, date, cabin, stops):
            if origin == "TPE":
                return source_health.OK, _Flight(4000.0, "AirAsia X"), "TWD", None
            return source_health.OK, _Flight(4500.0, "全日空"), "TWD", None

        scan_ops._attempt_leg = fake_leg
        outcome = self._refresh()
        self.assertTrue(outcome.ok)
        out = outcome.legs["outbound"]
        self.assertEqual(out["provider"], "tigerair_official")
        self.assertEqual(out["price_twd"], 3500)
        self.assertEqual(out["flights"], [])
        self.assertIn("tigerairtw", out["booking_url"])
        # The Google-priced return leg keeps its segments.
        self.assertEqual(outcome.legs["return"]["airline"], "全日空")

    def test_one_way_rows_carry_no_leg_split(self):
        with database.get_session() as session:
            add_price(session, self.FLIGHT_ID, 8000, datetime.now(timezone.utc))
            session.commit()
            row = session.query(database.PriceHistory).first()
            self.assertIsNone(scan_ops.legs_from_row(row))

    def test_a_failing_return_leg_writes_nothing_and_keeps_the_last_good_price(self):
        with database.get_session() as session:
            add_price(session, self.FLIGHT_ID, 8000, datetime.now(timezone.utc) - timedelta(days=1))
            session.commit()

        def fake_leg(origin, destination, date, cabin, stops):
            if origin == "TPE":
                return source_health.OK, _Flight(4000.0, "長榮"), "TWD", None
            return source_health.NO_FLIGHTS, None, "TWD", None

        scan_ops._attempt_leg = fake_leg
        outcome = self._refresh()

        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.category, source_health.NO_FLIGHTS)
        self.assertEqual(outcome.last_known["price"], 8000)
        with database.get_session() as session:
            self.assertEqual(
                session.query(database.PriceHistory)
                .filter(database.PriceHistory.flight_id == self.FLIGHT_ID).count(),
                1,  # unchanged: the failing leg wrote nothing
            )

    def test_a_failing_outbound_leg_never_searches_the_return(self):
        """Searching the return leg after the outbound already failed just
        triples request volume for a result that will be discarded anyway."""
        calls = []

        def fake_leg(origin, destination, date, cabin, stops):
            calls.append(origin)
            return source_health.RATE_LIMITED, None, None, "429"

        scan_ops._attempt_leg = fake_leg
        outcome = self._refresh()

        self.assertFalse(outcome.ok)
        self.assertEqual(calls, ["TPE"] * scan_ops.MAX_ATTEMPTS)


if __name__ == "__main__":
    unittest.main()
