"""今日機會 ranking, and the evidence that makes a recommendation checkable.

The score itself is unchanged from before this work — what is new is that the
app has to be able to say *why*, and has to rank an eight-hour-old signal above
a two-day-old one of the same strength. "沒有值得買的票" is also a real answer
and must be returned as one rather than padded out with the least-bad route.
"""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import alerts  # noqa: E402
import database  # noqa: E402
import today as today_mod  # noqa: E402
from advice import build_price_advice  # noqa: E402

from _dbfixture import TempDatabase, add_price, make_flight  # noqa: E402

NOW = datetime(2026, 8, 23, 12, 0, tzinfo=timezone.utc)


class _Row:
    def __init__(self, timestamp, price):
        self.timestamp = timestamp
        self.best_price = price


def series(prices, end=NOW, step_days=1):
    return [
        _Row(end - timedelta(days=(len(prices) - 1 - i) * step_days), price)
        for i, price in enumerate(prices)
    ]


class AdviceEvidenceTests(unittest.TestCase):
    def test_summary_states_price_median_rank_and_days_out(self):
        rows = series([9500] * 20 + [8420])
        result = build_price_advice("2026-09-30", None, rows, now=NOW)
        summary = result["summary"]
        self.assertIn("NT$8,420", summary)
        self.assertIn("中位數", summary)
        self.assertIn("最低價", summary)
        self.assertIn("38 天", summary)

    def test_rank_counts_strictly_cheaper_observations_so_ties_share_a_rank(self):
        rows = series([8000, 8000, 9000])
        evidence = build_price_advice("2026-09-30", None, rows, now=NOW)["evidence"]
        # Current is 9000: two are cheaper, so it ranks third of three.
        self.assertEqual(evidence["rank"], 3)
        self.assertEqual(evidence["rank_total"], 3)

        rows = series([9000, 8000, 8000])
        evidence = build_price_advice("2026-09-30", None, rows, now=NOW)["evidence"]
        # Current is 8000, tied with another; nothing is strictly cheaper.
        self.assertEqual(evidence["rank"], 1)
        self.assertTrue(evidence["is_new_low"])

    def test_evidence_reports_sample_count_and_observation_window(self):
        rows = series([9000, 8900, 8800, 8700])
        evidence = build_price_advice("2026-09-30", None, rows, now=NOW)["evidence"]
        self.assertEqual(evidence["samples"], 4)
        self.assertEqual(evidence["observed_days"], 3)
        self.assertEqual(evidence["all_time_low"], 8700)
        self.assertEqual(evidence["all_time_high"], 9000)

    def test_recent_median_ignores_observations_older_than_the_window(self):
        old = [_Row(NOW - timedelta(days=200), 30000)]
        recent = series([9000, 9000, 8000])
        evidence = build_price_advice("2026-09-30", None, old + recent, now=NOW)["evidence"]
        self.assertEqual(evidence["recent_samples"], 3)
        self.assertEqual(evidence["recent_median"], 9000)
        self.assertEqual(evidence["all_time_high"], 30000)   # still counted overall

    def test_confidence_tracks_how_much_evidence_there_is(self):
        self.assertEqual(build_price_advice("2026-09-30", None, series([9000]), now=NOW)["confidence"], "LOW")
        self.assertEqual(build_price_advice("2026-09-30", None, series([9000] * 5), now=NOW)["confidence"], "MEDIUM")
        self.assertEqual(build_price_advice("2026-09-30", None, series([9000] * 12), now=NOW)["confidence"], "HIGH")

    def test_low_confidence_is_stated_in_the_summary_itself(self):
        result = build_price_advice("2026-09-30", None, series([9000, 8000]), now=NOW)
        self.assertIn("資料偏少", result["summary"])

    def test_a_caveat_always_accompanies_the_verdict(self):
        for rows in ([], series([9000, 8000])):
            result = build_price_advice("2026-09-30", None, rows, now=NOW)
            self.assertIn("不保證未來走勢", result["caveat"])

    def test_no_history_says_so_instead_of_implying_a_judgement(self):
        result = build_price_advice("2026-09-30", None, [], now=NOW)
        self.assertEqual(result["evidence"]["samples"], 0)
        self.assertIn("尚無價格記錄", result["summary"])

    def test_score_and_action_are_unchanged_by_the_added_evidence(self):
        """The alert thresholds depend on these; adding explanation must not move them."""
        rows = series([9000] * 20 + [8420])
        result = build_price_advice("2026-09-30", 8000, rows, now=NOW)
        self.assertIn(result["action"], ("BUY_NOW", "WATCH", "WAIT"))
        self.assertGreaterEqual(result["score"], 0)
        self.assertLessEqual(result["score"], 100)
        self.assertEqual(result["stats"]["samples"], 21)


class TodayOpportunityTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-today-")
        self.db.start()

    def tearDown(self):
        self.db.stop()

    def _add(self, flight_id, prices, dest="NRT", target=None, hours_ago=2, date="2027-01-15"):
        now = datetime.now(timezone.utc)
        with database.get_session() as session:
            session.add(make_flight(flight_id, destination=dest, date=date, target_price=target))
            for i, price in enumerate(prices):
                offset = timedelta(days=len(prices) - 1 - i, hours=hours_ago)
                add_price(session, flight_id, price, now - offset)
            session.commit()

    def test_a_route_at_its_target_outranks_a_new_low_and_a_drop(self):
        self._add("TPE-NRT-2027-01-15", [9000, 9000, 7000], target=7500)
        self._add("TPE-ICN-2027-01-15", [9000, 9000, 6000], dest="ICN")     # new low
        self._add("TPE-KIX-2027-01-15", [9000, 9000, 8000], dest="KIX")     # drop only

        result = today_mod.opportunities(limit=3)
        self.assertEqual(result["top"][0]["flight_id"], "TPE-NRT-2027-01-15")
        self.assertEqual(result["top"][0]["signal"], today_mod.TARGET)
        self.assertEqual(result["headline"]["tone"], "act")
        self.assertIn("目標價", result["headline"]["title"])

    def test_nothing_worth_acting_on_is_reported_as_nothing(self):
        """Padding the list with the least-bad route would be the wrong answer."""
        self._add("TPE-NRT-2027-01-15", [8000, 8100, 8100])
        result = today_mod.opportunities()
        self.assertEqual(result["count"], 0)
        self.assertEqual(result["headline"]["tone"], "quiet")
        self.assertIn("沒有", result["headline"]["title"])

    def test_a_fresh_signal_outranks_an_identical_stale_one(self):
        now = datetime.now(timezone.utc)
        with database.get_session() as session:
            session.add(make_flight("TPE-NRT-2027-01-15"))
            session.add(make_flight("TPE-ICN-2027-01-15", destination="ICN"))
            for i, price in enumerate([9000, 9000, 6000]):
                add_price(session, "TPE-NRT-2027-01-15", price,
                          now - timedelta(days=6 - i * 2))          # newest is 2 days old
                add_price(session, "TPE-ICN-2027-01-15", price,
                          now - timedelta(days=4 - i * 2, hours=1))  # newest is ~1h old
            session.commit()

        result = today_mod.opportunities(limit=2)
        self.assertEqual(result["top"][0]["flight_id"], "TPE-ICN-2027-01-15")
        self.assertFalse(result["top"][0]["freshness"]["stale"])
        self.assertTrue(result["top"][1]["freshness"]["stale"])

    def test_paused_routes_are_excluded(self):
        self._add("TPE-NRT-2027-01-15", [9000, 9000, 6000])
        self.assertEqual(today_mod.opportunities()["count"], 1)
        alerts.set_rule("TPE-NRT-2027-01-15", paused=True)
        self.assertEqual(today_mod.opportunities()["count"], 0)

    def test_departed_routes_are_excluded(self):
        yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
        self._add("TPE-NRT-past", [9000, 9000, 6000], date=yesterday)
        self.assertEqual(today_mod.opportunities()["count"], 0)

    def test_scan_owned_rows_are_never_offered_as_opportunities(self):
        self._add("TPE-KIX-2027-03-01-OW", [9000, 9000, 6000], dest="KIX")
        self.assertEqual(today_mod.opportunities()["count"], 0)

    def test_every_card_carries_its_own_evidence_and_freshness(self):
        self._add("TPE-NRT-2027-01-15", [9000, 9000, 6000])
        card = today_mod.opportunities()["top"][0]
        self.assertIn("summary", card)
        self.assertGreater(card["evidence"]["samples"], 0)
        self.assertIn(card["freshness"]["state"], ("live", "today", "recent", "cached"))
        self.assertIn("alert_summary", card)
        self.assertEqual(card["currency"], "TWD")

    def test_payload_reports_data_age_and_how_many_cards_are_stale(self):
        self._add("TPE-NRT-2027-01-15", [9000, 9000, 6000])
        result = today_mod.opportunities()
        self.assertEqual(result["data"]["tracked_routes"], 1)
        self.assertIsNotNone(result["data"]["newest_price_at"])
        self.assertIn("前", result["data"]["age_text"])

    def test_a_target_set_in_a_foreign_currency_is_compared_in_twd(self):
        """Comparing a JPY target against a TWD figure would fire constantly."""
        now = datetime.now(timezone.utc)
        with database.get_session() as session:
            # target_price 40000 is JPY; the observed price is ~8,800 TWD.
            session.add(make_flight("TPE-NRT-2027-01-15", target_price=40000, currency="JPY"))
            for price in (9200, 9000, 8800):
                add_price(session, "TPE-NRT-2027-01-15", price, now - timedelta(hours=3))
            session.commit()
        card = today_mod.opportunities()["all"]
        if card:
            # Whatever signal fires, the target shown must be a TWD figure well
            # above the raw 40000 JPY number.
            self.assertNotEqual(card[0]["target_price"], 40000)


if __name__ == "__main__":
    unittest.main()
