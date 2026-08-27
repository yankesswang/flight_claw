"""Prices carry where they came from, when, and at what exchange rate.

The bug this closes is not a crash — it is that a cached figure and a live one
looked identical on screen, and a six-month-old JPY fare was re-converted at
today's rate every time the page loaded. Both make the number less trustworthy
than it appears, which is the one thing this app cannot afford.
"""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import api  # noqa: E402
import database  # noqa: E402
import fx  # noqa: E402
import today as today_mod  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
from _dbfixture import TempDatabase, add_price, make_flight  # noqa: E402


class FxProvenanceTests(unittest.TestCase):
    def setUp(self):
        self._saved = (dict(fx._rates), fx._fetched_at, fx._source, fx._last_error)

    def tearDown(self):
        fx._rates, fx._fetched_at, fx._source, fx._last_error = (
            self._saved[0], self._saved[1], self._saved[2], self._saved[3],
        )

    def _seed(self, rates, source, age_seconds=0):
        import time

        fx._rates = dict(rates)
        fx._fetched_at = time.time() - age_seconds
        fx._source = source
        fx._last_error = None

    def test_conversion_reports_the_rate_and_where_it_came_from(self):
        self._seed({"JPY": 0.22}, "live")
        result = fx.convert(40000, "JPY")
        self.assertEqual(result.twd, 8800)
        self.assertEqual(result.rate, 0.22)
        self.assertEqual(result.fx_source, "live")
        self.assertEqual(result.currency, "JPY")
        self.assertEqual(result.raw, 40000)

    def test_twd_needs_no_rate_and_says_so(self):
        result = fx.convert(8420, "TWD")
        self.assertEqual(result.twd, 8420)
        self.assertEqual(result.fx_source, "identity")

    def test_a_rate_served_past_its_freshness_window_is_labelled_stale(self):
        """A day-old rate still converts — it just must not claim to be live.

        The refresh is forced to fail so the cached table is what gets served;
        that is precisely the situation the label exists for.
        """
        self._seed({"JPY": 0.22}, "live", age_seconds=fx.FX_STALE_AFTER + 60)
        real = fx._fetch_rates
        fx._fetch_rates = lambda: (_ for _ in ()).throw(OSError("offline"))
        try:
            self.assertEqual(fx.convert(40000, "JPY").fx_source, "stale")
            self.assertTrue(fx.status()["stale"])
            # Still converts, using the rate it has.
            self.assertEqual(fx.convert(40000, "JPY").twd, 8800)
        finally:
            fx._fetch_rates = real

    def test_network_failure_falls_back_but_marks_the_result(self):
        """The old code silently cached the hardcoded table for an hour."""
        fx._rates, fx._fetched_at, fx._source = {}, 0.0, "none"

        def boom():
            raise OSError("dns failure")

        real = fx._fetch_rates
        fx._fetch_rates = boom
        try:
            status = fx.refresh(force=True)
            self.assertEqual(status["source"], "fallback")
            self.assertTrue(status["stale"])
            self.assertIn("dns", status["last_error"])
            self.assertEqual(fx.convert(100, "USD").fx_source, "fallback")
        finally:
            fx._fetch_rates = real

    def test_unknown_currency_passes_the_figure_through_rather_than_inventing_a_rate(self):
        self._seed({"JPY": 0.22}, "live")
        result = fx.convert(500, "XYZ")
        self.assertEqual(result.twd, 500)
        self.assertIsNone(result.rate)
        self.assertEqual(result.fx_source, "unknown")


class PriceStateTests(unittest.TestCase):
    """即時 / 今日 / 快取 must be three distinguishable claims."""

    def test_states_are_bucketed_by_age(self):
        self.assertEqual(today_mod.price_state(60)["state"], "live")
        self.assertEqual(today_mod.price_state(3600)["state"], "today")
        self.assertEqual(today_mod.price_state(20 * 3600)["state"], "recent")
        self.assertEqual(today_mod.price_state(3 * 86400)["state"], "cached")

    def test_only_the_cached_state_is_marked_stale(self):
        self.assertFalse(today_mod.price_state(3600)["stale"])
        self.assertTrue(today_mod.price_state(3 * 86400)["stale"])
        self.assertTrue(today_mod.price_state(None)["stale"])

    def test_age_is_rendered_in_words_not_seconds(self):
        self.assertEqual(today_mod.humanize_age(30), "剛剛")
        self.assertEqual(today_mod.humanize_age(600), "10 分鐘前")
        self.assertEqual(today_mod.humanize_age(7200), "2 小時前")
        self.assertEqual(today_mod.humanize_age(3 * 86400), "3 天前")


class SerializedProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-prov-")
        self.db.start()
        now = datetime.now(timezone.utc)
        with database.get_session() as session:
            session.add(make_flight("TPE-NRT-2027-01-15", currency="JPY"))
            # Captured months ago at a rate of 0.25; today's rate is different.
            add_price(session, "TPE-NRT-2027-01-15", 40000, now - timedelta(days=120),
                      currency="JPY", price_twd=10000, fx_rate=0.25,
                      fx_source="live", source="scan")
            add_price(session, "TPE-NRT-2027-01-15", 38000, now - timedelta(hours=2),
                      currency="JPY", price_twd=8360, fx_rate=0.22,
                      fx_source="live", source="daily_check")
            session.commit()
        self.client = TestClient(api.app)

    def tearDown(self):
        self.db.stop()

    def test_history_rows_keep_the_rate_they_were_captured_at(self):
        payload = self.client.get("/api/flights/TPE-NRT-2027-01-15/history").json()
        old, new = payload["history"]
        self.assertEqual(old["best_price"], 10000)
        self.assertEqual(old["provenance"]["fx_rate"], 0.25)
        self.assertEqual(new["best_price"], 8360)
        self.assertEqual(new["provenance"]["fx_rate"], 0.22)

    def test_every_price_says_which_path_produced_it(self):
        payload = self.client.get("/api/flights/TPE-NRT-2027-01-15/history").json()
        self.assertEqual(
            [h["provenance"]["source"] for h in payload["history"]],
            ["scan", "daily_check"],
        )

    def test_the_card_reports_the_freshness_of_the_price_it_shows(self):
        payload = self.client.get("/api/flights/TPE-NRT-2027-01-15/history").json()
        # Two hours old — inside the current scan cycle, so 今日掃描.
        self.assertEqual(payload["freshness"]["state"], "today")
        self.assertFalse(payload["freshness"]["stale"])
        self.assertIn("小時前", payload["current_price"]["provenance"]["age_text"])

    def test_a_route_whose_newest_price_is_days_old_is_marked_cached(self):
        with database.get_session() as session:
            session.add(make_flight("TPE-ICN-2027-02-02", destination="ICN"))
            add_price(session, "TPE-ICN-2027-02-02", 7000,
                      datetime.now(timezone.utc) - timedelta(days=3))
            session.commit()
        payload = self.client.get("/api/flights/TPE-ICN-2027-02-02/history").json()
        self.assertEqual(payload["freshness"]["state"], "cached")
        self.assertTrue(payload["freshness"]["stale"])

    def test_rows_written_before_provenance_existed_still_serialize(self):
        """Legacy rows have no stored rate; they convert now and say so."""
        with database.get_session() as session:
            session.add(make_flight("TPE-HKG-2027-04-01", destination="HKG"))
            session.add(database.PriceHistory(
                flight_id="TPE-HKG-2027-04-01",
                timestamp=datetime.now(timezone.utc) - timedelta(hours=1),
                best_price=5000, airline="CI",
            ))
            session.commit()
        payload = self.client.get("/api/flights/TPE-HKG-2027-04-01/history").json()
        provenance = payload["current_price"]["provenance"]
        self.assertEqual(provenance["fx_source"], "converted_now")
        self.assertEqual(provenance["source"], "legacy")
        self.assertEqual(payload["current_price"]["best_price"], 5000)


if __name__ == "__main__":
    unittest.main()
