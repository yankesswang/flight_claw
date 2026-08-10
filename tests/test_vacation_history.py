"""Tests for the 春節 vacation price-history reconstruction in flightclaw/api.py.

A vacation combo has no tracked_flights row of its own, so its history is
rebuilt by aligning two one-way legs day by day. These cover the alignment and
the guards around it; none of them touch the database.
"""

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException

FLIGHTCLAW = Path(__file__).resolve().parents[1] / "flightclaw"
sys.path.insert(0, str(FLIGHTCLAW))
sys.path.insert(0, str(FLIGHTCLAW / "scripts"))

import api  # noqa: E402


class AlignLegHistoryTests(unittest.TestCase):
    def test_days_scanned_on_both_legs_are_summed(self):
        points = api._align_leg_history(
            {"2026-07-01": 5000, "2026-07-02": 5200},
            {"2026-07-01": 6000, "2026-07-02": 5900},
        )

        self.assertEqual([p["date"] for p in points], ["2026-07-01", "2026-07-02"])
        self.assertEqual([p["total_twd"] for p in points], [11000, 11100])
        self.assertFalse(any(p["carried"] for p in points))

    def test_missing_leg_day_carries_the_last_known_price_forward(self):
        points = api._align_leg_history(
            {"2026-07-01": 5000, "2026-07-03": 5400},
            {"2026-07-01": 6000, "2026-07-02": 6100},
        )

        by_date = {p["date"]: p for p in points}
        # 07-02 has no outbound scan, so 07-01's 5000 is reused and flagged.
        self.assertEqual(by_date["2026-07-02"]["total_twd"], 11100)
        self.assertTrue(by_date["2026-07-02"]["carried"])
        self.assertEqual(by_date["2026-07-02"]["out_observed"], "2026-07-01")
        # 07-03 reuses the return leg instead.
        self.assertEqual(by_date["2026-07-03"]["total_twd"], 11500)
        self.assertTrue(by_date["2026-07-03"]["carried"])

    def test_legs_further_apart_than_the_stale_window_are_not_paired(self):
        points = api._align_leg_history(
            {"2026-06-01": 5000},
            {"2026-08-01": 6000},
        )

        # Adding an August return to a June outbound would invent a total that
        # was never observed.
        self.assertEqual(points, [])

    def test_pairing_resumes_once_both_legs_are_fresh_again(self):
        points = api._align_leg_history(
            {"2026-06-01": 5000, "2026-08-01": 5100},
            {"2026-08-02": 6000},
        )

        self.assertEqual([p["date"] for p in points], ["2026-08-02"])
        self.assertEqual(points[0]["total_twd"], 11100)

    def test_a_leg_with_no_history_yields_no_points(self):
        self.assertEqual(api._align_leg_history({"2026-07-01": 5000}, {}), [])
        self.assertEqual(api._align_leg_history({}, {}), [])

    def test_days_before_the_second_leg_appears_are_skipped(self):
        points = api._align_leg_history(
            {"2026-07-01": 5000, "2026-07-02": 5000, "2026-07-03": 5000},
            {"2026-07-03": 6000},
        )

        self.assertEqual([p["date"] for p in points], ["2026-07-03"])


class OutlierGuardTests(unittest.TestCase):
    def test_early_broken_scan_day_is_dropped(self):
        # The real 2026-04-19 run recorded NT$270k for a leg that has sat near
        # NT$5.8k on every run since.
        days = {
            "2026-04-19": 270247,
            "2026-05-20": 5799,
            "2026-05-21": 5799,
            "2026-05-22": 5810,
            "2026-05-23": 5799,
            "2026-05-24": 5900,
        }

        cleaned = api._drop_price_outliers(days)

        self.assertNotIn("2026-04-19", cleaned)
        self.assertEqual(len(cleaned), 5)

    def test_ordinary_peak_season_spike_is_kept(self):
        days = {
            "2026-05-20": 5799,
            "2026-05-21": 5799,
            "2026-05-22": 9500,
            "2026-05-23": 12000,
            "2026-05-24": 5900,
        }

        self.assertEqual(api._drop_price_outliers(days), days)

    def test_short_series_is_left_alone(self):
        # Too few points for a median to mean anything.
        days = {"2026-04-19": 270247, "2026-05-20": 5799}
        self.assertEqual(api._drop_price_outliers(days), days)


class ParseCombosTests(unittest.TestCase):
    def test_parses_and_deduplicates(self):
        combos = api._parse_vacation_combos(
            "nrt:2027-01-31:2027-02-09, KIX:2027-02-04:2027-02-14 ,NRT:2027-01-31:2027-02-09"
        )

        self.assertEqual(combos, [
            ("NRT", "2027-01-31", "2027-02-09"),
            ("KIX", "2027-02-04", "2027-02-14"),
        ])

    def test_caps_the_number_of_combos(self):
        raw = ",".join(
            f"{dest}:2027-01-{d:02d}:2027-02-20"
            for dest in ("NRT", "KIX")
            for d in range(1, 32)
        )
        self.assertGreater(raw.count(","), api._VACATION_HISTORY_MAX_COMBOS)
        self.assertEqual(
            len(api._parse_vacation_combos(raw)), api._VACATION_HISTORY_MAX_COMBOS
        )

    def test_rejects_malformed_input(self):
        for raw in ("NRT-2027-01-31", "NRT:2027-01-31", "NRT:not-a-date:2027-02-09", "", " , "):
            with self.subTest(raw=raw), self.assertRaises(HTTPException):
                api._parse_vacation_combos(raw)

    def test_rejects_a_return_that_is_not_after_departure(self):
        with self.assertRaises(HTTPException):
            api._parse_vacation_combos("NRT:2027-02-09:2027-01-31")
        with self.assertRaises(HTTPException):
            api._parse_vacation_combos("NRT:2027-02-09:2027-02-09")


class ScanDayTests(unittest.TestCase):
    def test_late_utc_evening_belongs_to_the_next_taipei_day(self):
        # 2026-07-01 17:00 UTC is 2026-07-02 01:00 in Taipei, which is when the
        # nightly scan actually runs.
        self.assertEqual(api._scan_day(datetime(2026, 7, 1, 17, 0)), "2026-07-02")

    def test_naive_and_aware_timestamps_agree(self):
        naive = datetime(2026, 7, 1, 17, 0)
        aware = datetime(2026, 7, 1, 17, 0, tzinfo=timezone.utc)
        self.assertEqual(api._scan_day(naive), api._scan_day(aware))


if __name__ == "__main__":
    unittest.main()
