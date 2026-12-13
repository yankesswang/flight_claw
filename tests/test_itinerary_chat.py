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
import itinerary_agent  # noqa: E402
import itinerary_chat  # noqa: E402
import itinerary_versions  # noqa: E402
import routes_shopping  # noqa: E402
import trip_bookings  # noqa: E402
import trip_expenses  # noqa: E402
import trips  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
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

    def test_add_custom_itinerary_item_without_place_id(self):
        res = itinerary_chat.add_custom_itinerary_item(
            self.trip["id"], "跟朋友吃私房料理", day_index=2,
            kind="food", dwell_min=90, note="私人聚會",
        )
        self.assertTrue(res["ok"])
        self.assertIsNone(res["item"]["place_id"])
        self.assertEqual(res["item"]["dwell_min"], 90)
        self.assertEqual(res["item"]["note"], "私人聚會")
        day2_names = [i["name"] for i in res["itinerary"]["days"][1]["items"]]
        self.assertIn("跟朋友吃私房料理", day2_names)

        cand = itinerary_chat.add_custom_itinerary_item(
            self.trip["id"], "備用咖啡館", day_index=None, kind="rest",
        )
        self.assertTrue(cand["ok"])
        cand_names = [i["name"] for i in cand["itinerary"]["candidates"]]
        self.assertIn("備用咖啡館", cand_names)

    def test_optimise_and_revert_itinerary_version(self):
        itinerary_versions.seal(self.trip["id"], force=True)
        v1 = itinerary_versions.list_versions(self.trip["id"])[0]["seq"]

        itinerary_versions.touch(self.trip["id"], "edit")
        # Far-away third stop placed between two close stops on Day 1
        far = itinerary.add_item(
            self.trip["id"], "嵐山竹林", day_index=1, lat=35.0168, lon=135.6713, dwell_min=60,
        )
        opt = itinerary_chat.optimise_itinerary_day(self.trip["id"], 1)
        self.assertTrue(opt["ok"])
        self.assertEqual(len(opt["itinerary"]["days"][0]["items"]), 3)
        itinerary_versions.seal(self.trip["id"])

        preview = itinerary_chat.diff_preview(self.trip["id"], target_seq=v1, day_index=1)
        self.assertEqual(preview["mode"], "revert")
        self.assertEqual([r["id"] for r in preview["will_remove"]], [far["id"]])

        rev = itinerary_chat.revert_itinerary_version(self.trip["id"], v1, day_index=1)
        self.assertTrue(rev["ok"])
        names_after = [i["name"] for i in rev["itinerary"]["days"][0]["items"]]
        self.assertEqual(names_after, ["清水寺", "錦市場"])

    def test_regenerate_day_preview_and_confirmed_execution(self):
        # Preview with confirm=False must NOT mutate DB or call LLM/Google
        preview = itinerary_chat.regenerate_itinerary_day(
            self.trip["id"], 1, preferences="想逛神社", confirm=False,
        )
        self.assertTrue(preview["confirm_required"])
        self.assertFalse(preview["ok"])
        self.assertIn("estimated_api_calls", preview)
        self.assertGreater(preview["estimated_api_calls"]["total"], 0)
        self.assertEqual(len(itinerary.plan(self.trip["id"])["days"][0]["items"]), 2)

        # Lock one item on Day 1 and set a Kyoto area hub so Day 1 reference is in Kyoto
        itinerary.update_item(self.temple["id"], locked=True)
        itinerary.set_area(self.trip["id"], 1, {
            "name": "東山・伏見", "kind": "district",
            "hub": {"name": "京都車站", "lat": 34.9858, "lon": 135.7588},
        })
        fake_hit = {
            "place_id": "ChIJ_Fushimi",
            "name": "伏見稻荷大社",
            "lat": 34.9671,
            "lon": 135.7727,
            "address": "Kyoto",
            "place_like": True,
        }
        orig_llm = itinerary_agent._llm_json
        orig_cfg = itinerary_agent.maps_client.configured
        orig_search = itinerary_agent.maps_places.search
        try:
            itinerary_agent._llm_json = lambda system, user, **kw: {
                "days": [{"day": 1, "places": [{"name": "伏見稻荷大社", "query": "京都 伏見稻荷", "kind": "sight", "dwell_min": 60}]}]
            }
            itinerary_agent.maps_client.configured = lambda: True
            itinerary_agent.maps_places.search = lambda q, **kw: {"places": [fake_hit], "expected_name_found": True}

            regen = itinerary_chat.regenerate_itinerary_day(
                self.trip["id"], 1, preferences="想逛神社", confirm=True,
            )
            self.assertTrue(regen["ok"])
            names = [i["name"] for i in regen["itinerary"]["days"][0]["items"]]
            self.assertIn("清水寺", names)          # locked item kept
            self.assertIn("伏見稻荷大社", names)   # newly generated item added
            self.assertNotIn("錦市場", names)        # unlocked item replaced
        finally:
            itinerary_agent._llm_json = orig_llm
            itinerary_agent.maps_client.configured = orig_cfg
            itinerary_agent.maps_places.search = orig_search

    def test_manage_expense_stay_reservation_and_idempotency(self):
        # client_ref idempotency
        e1 = trip_expenses.add(
            self.trip["id"], title="抹茶", amount=500, currency="TWD",
            category="food", client_ref="offline-uuid-1",
        )
        e2 = trip_expenses.add(
            self.trip["id"], title="抹茶", amount=500, currency="TWD",
            category="food", client_ref="offline-uuid-1",
        )
        self.assertEqual(e1["expense"]["id"], e2["expense"]["id"])
        self.assertTrue(e2.get("deduplicated"))
        self.assertEqual(len(trip_expenses.expenses(self.trip["id"])), 1)

        # manage_trip_expense update & delete
        upd_e = trip_expenses.manage_trip_expense(
            "update", e1["expense"]["id"], amount=650, note="加點甜點",
        )
        self.assertTrue(upd_e["ok"])
        self.assertEqual(upd_e["expense"]["amount"], 650)
        del_e = trip_expenses.manage_trip_expense("delete", e1["expense"]["id"])
        self.assertTrue(del_e["ok"])
        self.assertEqual(trip_expenses.expenses(self.trip["id"]), [])

        # manage_trip_stay update (re-syncs anchors) & delete
        stay = trip_bookings.add_stay(
            self.trip["id"], name="祇園旅館",
            checkin_date="2027-04-10", checkout_date="2027-04-13",
            lat=35.0037, lon=135.7785, price_twd=12000,
        )["stay"]
        self.assertEqual(itinerary.plan(self.trip["id"])["days"][0]["anchor"]["name"], "祇園旅館")
        upd_s = trip_bookings.manage_trip_stay(
            "update", stay["id"], name="烏丸飯店", price_twd=10500,
        )
        self.assertTrue(upd_s["ok"])
        self.assertEqual(itinerary.plan(self.trip["id"])["days"][0]["anchor"]["name"], "烏丸飯店")
        del_s = trip_bookings.manage_trip_stay("delete", stay["id"])
        self.assertTrue(del_s["ok"])
        self.assertIsNone(itinerary.plan(self.trip["id"])["days"][0]["anchor"])

        # manage_trip_reservation update & delete
        res = trip_bookings.add_reservation(
            self.trip["id"], title="HARUKA", kind="train",
            start_at="2027-04-10 14:00", status="pending",
        )["reservation"]
        upd_r = trip_bookings.manage_trip_reservation(
            "update", res["id"], status="confirmed", price_twd=500,
        )
        self.assertTrue(upd_r["ok"])
        self.assertEqual(upd_r["reservation"]["status"], "confirmed")
        del_r = trip_bookings.manage_trip_reservation("delete", res["id"])
        self.assertTrue(del_r["ok"])
        self.assertEqual(trip_bookings.reservations(self.trip["id"]), [])

    def test_domain_local_tool_specs_and_routes(self):
        # Domain-local TOOL_SPECS exist without mutating global agent.TOOL_SCHEMAS
        chat_names = {s["schema"]["function"]["name"] for s in itinerary_chat.TOOL_SPECS}
        self.assertEqual(chat_names, {
            "revert_itinerary_version",
            "optimise_itinerary_day",
            "regenerate_itinerary_day",
            "add_custom_itinerary_item",
        })
        self.assertEqual({s["schema"]["function"]["name"] for s in trip_expenses.TOOL_SPECS}, {"manage_trip_expense"})
        self.assertEqual(
            {s["schema"]["function"]["name"] for s in trip_bookings.TOOL_SPECS},
            {"manage_trip_stay", "manage_trip_reservation"},
        )

        # Router endpoints via FastAPI TestClient
        app = FastAPI()
        app.include_router(routes_shopping.router)
        client = TestClient(app)

        r_custom = client.post(
            f"/api/trips/{self.trip['id']}/itinerary/items/custom",
            json={"name": "私人茶道體驗", "day_index": 2, "kind": "activity", "dwell_min": 60},
        )
        self.assertEqual(r_custom.status_code, 201)
        self.assertEqual(r_custom.json()["item"]["name"], "私人茶道體驗")

        r_regen = client.post(
            f"/api/trips/{self.trip['id']}/itinerary/days/1/regenerate",
            json={"confirm": False},
        )
        self.assertEqual(r_regen.status_code, 200)
        self.assertTrue(r_regen.json()["confirm_required"])

        r_diff = client.post(
            f"/api/trips/{self.trip['id']}/itinerary/diff-preview",
            json={"day_index": 1},
        )
        self.assertEqual(r_diff.status_code, 200)
        self.assertEqual(r_diff.json()["mode"], "regenerate")


if __name__ == "__main__":
    unittest.main()
