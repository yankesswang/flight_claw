import importlib.util
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "scan_fullyear.py"
SPEC = importlib.util.spec_from_file_location("scan_fullyear", SCRIPT)
scan_fullyear = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = scan_fullyear
SPEC.loader.exec_module(scan_fullyear)

# scan_fullyear puts flightclaw/ on sys.path, so these resolve after exec_module.
import airports  # noqa: E402
import database  # noqa: E402
import settings  # noqa: E402

# Destination scope now lives in the airports table instead of module constants.
# init_db() is idempotent; it creates and seeds the table on a fresh checkout.
database.init_db()


class VacationRankingTests(unittest.TestCase):
    def test_global_scope_contains_japan_korea_and_other_regions(self):
        japan = airports.resolve("日本", scan_default=True)
        korea = airports.resolve("韓國", scan_default=True)
        everywhere = airports.codes(scan_default=True)
        self.assertEqual(len(japan), 17)
        self.assertEqual(len(korea), 3)
        self.assertEqual(len(set(japan) | set(korea)), 20)
        self.assertGreater(len(everywhere), 20)
        self.assertIn("LHR", everywhere)
        self.assertIn("SYD", everywhere)
        self.assertEqual(scan_fullyear.TRIP_DURATIONS, [9, 10, 11, 12])

    def test_scan_scope_is_unchanged_by_the_airports_table(self):
        """The table knows more airports than the scan should suddenly pick up."""
        self.assertEqual(len(airports.codes(scan_default=True)), 98)
        self.assertGreater(len(airports.codes()), 98)
        # --region used to read a dict literal; these are the counts it produced.
        for region, expected in {
            "東北亞": 20, "東南亞": 20, "南亞中東": 10, "北美": 7,
            "大洋洲": 4, "歐洲": 21, "中南美洲": 9, "非洲": 7,
        }.items():
            with self.subTest(region=region):
                self.assertEqual(len(airports.resolve(region, scan_default=True)), expected)

    def test_build_results_requires_requested_long_trip_duration(self):
        # Fixtures below are keyed on the home origin, so pin it rather than
        # relying on the default staying TPE.
        observed = datetime(2026, 8, 2, 0, 0)
        prices = {
            ("TPE", "NRT", "2027-01-29"): (5000, "TWD", None, observed),
            ("NRT", "TPE", "2027-02-07"): (6000, "TWD", None, observed),
            ("NRT", "TPE", "2027-02-01"): (3000, "TWD", None, observed),
        }

        with patch.object(settings, "home_origin", return_value="TPE"):
            results = scan_fullyear._build_vacation_results(prices, ["NRT"], [9, 10, 11, 12])

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["nights"], 9)
        self.assertEqual(results[0]["total_twd"], 11000)

    def test_ranking_keeps_only_cheapest_result_per_destination(self):
        results = [
            {"dest": "NRT", "total_twd": 12000},
            {"dest": "NRT", "total_twd": 13000},
            {"dest": "KIX", "total_twd": 14000},
        ]

        selected = scan_fullyear._best_per_destination(results, top_n=10)

        self.assertEqual([item["dest"] for item in selected], ["NRT", "KIX"])
        self.assertEqual(selected[0]["total_twd"], 12000)

    @patch.object(scan_fullyear.time, "sleep")
    @patch.object(scan_fullyear, "_validate_round_trip")
    def test_validated_board_is_resorted_by_bookable_round_trip_price(self, validate, _sleep):
        validate.side_effect = [
            {
                "dest": "NRT", "depart": "2027-01-29", "return": "2027-02-07",
                "nights": 9, "validated": True, "validated_twd": 20000,
                "validated_airline": "A",
            },
            {
                "dest": "KIX", "depart": "2027-01-31", "return": "2027-02-12",
                "nights": 12, "validated": True, "validated_twd": 18000,
                "validated_airline": "B",
            },
        ]
        candidates = [
            {"dest": "NRT", "depart": "2027-01-29", "return": "2027-02-07", "nights": 9},
            {"dest": "KIX", "depart": "2027-01-31", "return": "2027-02-12", "nights": 12},
        ]

        with patch("builtins.print"):
            results = scan_fullyear._print_validated_candidates("日本", candidates, validate_top=10)

        self.assertEqual([item["dest"] for item in results], ["KIX", "NRT"])


class ScanQuoteProvenanceTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(SCRIPT.parents[1] / "tests"))
        from _dbfixture import TempDatabase
        self.db = TempDatabase()
        self.db.start()

    def tearDown(self):
        self.db.stop()

    def test_scan_quotes_are_visible_to_watch_dashboard(self):
        import watches
        from datetime import timedelta, timezone
        watches.save_watch(watches.WatchSpec(name="四國", countries=["韓國"]))
        travel_date = (datetime.now(timezone.utc) + timedelta(days=30)).date().isoformat()
        with database.get_session() as session:
            for price in [4500, 4000]:
                scan_fullyear.upsert_result(session, "TPE", "ICN", travel_date, price, None, "TWD")
            row = session.query(database.PriceHistory).order_by(database.PriceHistory.id.desc()).first()
            self.assertEqual((row.currency, row.price_twd, row.fx_rate, row.fx_source, row.source),
                             ("TWD", 4000, 1, "identity", "rolling_scan"))
        group = watches.dashboard()['watches'][0]
        self.assertEqual(group['fresh_count'], 1)
        self.assertEqual(group['cards'][0]['price_twd'], 4000)

    def test_missing_currency_does_not_invent_twd_evidence(self):
        with database.get_session() as session:
            scan_fullyear.upsert_result(session, "TPE", "ICN", "2027-01-15", 4000, None, None)
            row = session.query(database.PriceHistory).one()
            self.assertIsNone(row.currency)
            self.assertIsNone(row.price_twd)


if __name__ == "__main__":
    unittest.main()
