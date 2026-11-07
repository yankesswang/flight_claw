"""Conversation and direct UI edits must converge on the same itinerary rows."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent  # noqa: E402
import itinerary  # noqa: E402
import itinerary_chat  # noqa: E402
import trips  # noqa: E402
from _dbfixture import TempDatabase  # noqa: E402


class ItineraryChatTools(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-itinerary-chat-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def setUp(self):
        self.trip = trips.create("TPE", "KIX", "2027-04-10", "2027-04-13", name="京都春天")
        itinerary.ensure_days(self.trip["id"])
        self.temple = itinerary.add_item(
            self.trip["id"], "清水寺", day_index=1, lat=34.9949, lon=135.785,
            dwell_min=60,
        )
        self.market = itinerary.add_item(
            self.trip["id"], "錦市場", day_index=1, lat=35.005, lon=135.765,
            dwell_min=75,
        )
        itinerary.schedule_day(self.trip["id"], 1, optimise=False)

    def tearDown(self):
        trips.delete(self.trip["id"])

    def test_read_tool_returns_compact_ids_and_times(self):
        result = itinerary_chat.get_itinerary(self.trip["id"])
        day = result["days"][0]
        self.assertEqual([row["name"] for row in day["items"]], ["清水寺", "錦市場"])
        self.assertEqual(day["items"][0]["id"], self.temple["id"])
        self.assertTrue(day["items"][0]["planned_start"])
        self.assertNotIn("legs", day)

    def test_move_and_edit_reschedules_both_days(self):
        result = itinerary_chat.edit_itinerary_item(
            self.trip["id"], "move", item_id=self.temple["id"],
            target_day=2, position=1, dwell_min=90, note="想看日落", locked=True,
        )
        self.assertTrue(result["ok"])
        day2 = result["itinerary"]["days"][1]
        self.assertEqual(day2["items"][0]["name"], "清水寺")
        self.assertEqual(day2["items"][0]["dwell_min"], 90)
        self.assertEqual(day2["items"][0]["note"], "想看日落")
        self.assertTrue(day2["items"][0]["locked"])
        self.assertTrue(day2["items"][0]["planned_start"])

    def test_ambiguous_name_is_not_guessed(self):
        itinerary.add_item(self.trip["id"], "清水寺夜間參拜", day_index=2,
                           lat=34.995, lon=135.786)
        result = itinerary_chat.edit_itinerary_item(
            self.trip["id"], "delete", item_name="清水寺")
        # Exact match wins safely even when a longer substring also exists.
        self.assertTrue(result["ok"])
        itinerary.add_item(self.trip["id"], "清水寺本堂", day_index=1,
                           lat=34.995, lon=135.786)
        result = itinerary_chat.edit_itinerary_item(
            self.trip["id"], "delete", item_name="清水寺")
        self.assertIn("多個項目", result["error"])

    def test_day_window_validation_and_reschedule(self):
        bad = itinerary_chat.update_itinerary_day(
            self.trip["id"], 1, window_start="20:00", window_end="09:00")
        self.assertIn("開始時間", bad["error"])
        good = itinerary_chat.update_itinerary_day(
            self.trip["id"], 1, window_start="10:30", window_end="19:00", pace="relaxed")
        self.assertTrue(good["ok"])
        day = good["itinerary"]["days"][0]
        self.assertEqual(day["window_start"], "10:30")
        self.assertEqual(day["pace"], "relaxed")

    def test_agent_exposes_itinerary_tools_as_mutations(self):
        names = {row["function"]["name"] for row in agent.TOOL_SCHEMAS}
        self.assertTrue({
            "list_itineraries", "get_itinerary", "edit_itinerary_item",
            "update_itinerary_day", "add_itinerary_place",
        }.issubset(names))
        self.assertIn("edit_itinerary_item", agent._MUTATING_TOOLS)


if __name__ == "__main__":
    unittest.main()
