import importlib.util
import sys
import unittest
from datetime import date
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "track_autumn_foliage.py"
SPEC = importlib.util.spec_from_file_location("track_autumn_foliage", SCRIPT)
track_autumn_foliage = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = track_autumn_foliage
SPEC.loader.exec_module(track_autumn_foliage)


class AutumnFoliageTrackingTests(unittest.TestCase):
    def test_all_itineraries_are_2026_five_to_seven_night_round_trips(self):
        for entries in track_autumn_foliage.FOLIAGE_WINDOWS.values():
            for _airport, _area, _reference_peak, pairs in entries:
                for depart, return_date in pairs:
                    start = date.fromisoformat(depart)
                    end = date.fromisoformat(return_date)
                    self.assertEqual(start.year, 2026)
                    self.assertEqual(end.year, 2026)
                    self.assertGreaterEqual((end - start).days, 5)
                    self.assertLessEqual((end - start).days, 7)

    def test_expected_airports_are_covered(self):
        japan = {entry[0] for entry in track_autumn_foliage.FOLIAGE_WINDOWS["日本"]}
        korea = {entry[0] for entry in track_autumn_foliage.FOLIAGE_WINDOWS["韓國"]}
        self.assertEqual(japan, {"CTS", "SDJ", "NRT", "HND", "NGO", "KIX", "HIJ", "FUK"})
        self.assertEqual(korea, {"PUS", "CJU"})

    def test_tracking_windows_are_broad_enough(self):
        japan_pairs = [pair for entry in track_autumn_foliage.FOLIAGE_WINDOWS["日本"] for pair in entry[3]]
        korea_pairs = [pair for entry in track_autumn_foliage.FOLIAGE_WINDOWS["韓國"] for pair in entry[3]]
        self.assertLessEqual(min(pair[0] for pair in japan_pairs), "2026-10-23")
        self.assertGreaterEqual(max(pair[1] for pair in japan_pairs), "2026-12-18")
        self.assertLessEqual(min(pair[0] for pair in korea_pairs), "2026-10-13")
        self.assertGreaterEqual(max(pair[1] for pair in korea_pairs), "2026-11-15")


if __name__ == "__main__":
    unittest.main()
