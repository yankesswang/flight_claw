"""這一天缺哪一餐。

起點是一句回報：「沒有幫我找吃飯的選項」。而他看的那一份是新演算法之前排的 ——
23 個點裡只有兩個是餐廳、而且沒有標餐期，所以連「這一餐已經有著落了」排程都
判斷不出來。

「缺不缺」跟「去哪裡找」是兩件事，這裡守的是前者（後者在
`test_itinerary_meal_options.py`）：

  * 已經有東西蓋住那個時段的，不算缺 —— 他自己排的市場就是他的午餐，
    **即使那一筆沒有標餐期**（舊行程都沒有）
  * 時間窗裡沒有那一餐的，不算缺（排到 15:00 的一天不缺晚餐）
  * 還沒排東西的那一天缺的不是餐廳，是整天
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import itinerary  # noqa: E402
import itinerary_agent  # noqa: E402
import itinerary_meals  # noqa: E402
import trips  # noqa: E402
from maps import client, places  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402

LAT, LON = 35.0, 135.77


def place_payload(name, lat=LAT, lon=LON):
    return {"id": f"ChIJ_{name}", "displayName": {"text": name},
            "formattedAddress": "京都", "types": ["restaurant", "point_of_interest",
                                                 "establishment"],
            "location": {"latitude": lat, "longitude": lon}}


class MealFill(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-mealfill-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def setUp(self):
        self.proposal = {"days": []}
        self.results = {}
        self._real = (itinerary_agent._llm_json, client.proxy, client.configured)
        itinerary_agent._llm_json = lambda system, user: self.proposal
        client.configured = lambda: True
        client.proxy = self._fake_proxy
        places.client.proxy = self._fake_proxy

    def tearDown(self):
        itinerary_agent._llm_json, client.proxy, client.configured = self._real
        places.client.proxy = self._real[1]

    def _fake_proxy(self, method, endpoint, *, body=None, headers=None, query=None):
        if "searchText" in endpoint:
            hit = self.results.get((body or {}).get("textQuery"))
            return {"places": [hit] if hit else []}
        if "computeRouteMatrix" in endpoint:
            return {"items": []}
        return {}

    def make_trip(self, window=("09:00", "21:00")):
        trip = trips.create("TPE", "KIX", "2027-01-15", "2027-01-16", name="測試")
        itinerary.ensure_days(trip["id"])
        for index in (1, 2):
            itinerary.update_day(trip["id"], index,
                                 window_start=window[0], window_end=window[1])
        return trip["id"]


class WhatCountsAsAGap(MealFill):
    def test_a_day_of_sights_is_missing_both_meals(self):
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "清水寺", day_index=1, lat=LAT, lon=LON, dwell_min=90)
        itinerary.schedule_all(trip_id)

        gap = next(g for g in itinerary_agent.meal_gaps(trip_id) if g["day_index"] == 1)
        self.assertEqual([m["slot"] for m in gap["missing"]], ["lunch", "dinner"])
        self.assertIn("清水寺", gap["stops"])

    def test_an_empty_day_is_not_a_gap(self):
        """還沒排東西的那一天缺的不是餐廳，是整天 —— 補餐廳解決不了它。"""
        trip_id = self.make_trip()
        self.assertEqual(itinerary_agent.meal_gaps(trip_id), [])

    def test_a_short_day_does_not_lack_dinner(self):
        """判準跟排程器一致：時段要真的落在時間窗裡才算缺。"""
        trip_id = self.make_trip(window=("09:00", "15:00"))
        itinerary.add_item(trip_id, "清水寺", day_index=1, lat=LAT, lon=LON, dwell_min=60)
        itinerary.schedule_all(trip_id)

        gap = next(g for g in itinerary_agent.meal_gaps(trip_id) if g["day_index"] == 1)
        self.assertEqual([m["slot"] for m in gap["missing"]], ["lunch"])

    def test_a_market_the_user_added_himself_counts_as_lunch(self):
        """他自己排的「錦市場 11:00–13:00」就是他的午餐，不該再塞一家店給他 ——
        即使那一筆沒有標餐期（新演算法之前排的東西都沒有）。"""
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "錦市場", day_index=1, lat=LAT, lon=LON,
                           kind="food", dwell_min=180)
        itinerary.schedule_all(trip_id)

        gap = next(g for g in itinerary_agent.meal_gaps(trip_id) if g["day_index"] == 1)
        self.assertEqual([m["slot"] for m in gap["missing"]], ["dinner"])


class Breakfast(unittest.TestCase):
    """早餐是**可以有**，不是預設有。

    使用者要的是「早餐也可以排咖啡廳」，不是每一天被塞一頓 45 分鐘的早飯 ——
    後者會把整份行程往後推、每天少一個點，而他沒有要那個。
    所以判準交給那一天的開始時間：他把一天調到 08:45 以前，就是他要早起。
    """

    def test_a_nine_oclock_day_has_no_breakfast(self):
        slots = [m["slot"] for m in itinerary.meal_slots_in(
            itinerary._to_min("09:00", 0), itinerary._to_min("21:00", 0))]
        self.assertEqual(slots, ["lunch", "dinner"])

    def test_an_early_day_does(self):
        slots = [m["slot"] for m in itinerary.meal_slots_in(
            itinerary._to_min("08:00", 0), itinerary._to_min("21:00", 0))]
        self.assertEqual(slots, ["breakfast", "lunch", "dinner"])

    def test_the_boundary_is_where_a_whole_breakfast_still_fits(self):
        """45 分鐘吃得完才算 —— 08:45 剛好，09:00 就只剩 30 分鐘。"""
        for start, expected in (("08:45", True), ("08:46", False)):
            slots = [m["slot"] for m in itinerary.meal_slots_in(
                itinerary._to_min(start, 0), itinerary._to_min("21:00", 0))]
            self.assertEqual("breakfast" in slots, expected, start)

    def test_breakfast_looks_for_a_cafe_not_a_hotel_buffet(self):
        """搜「早餐」在日本回的是連鎖店與飯店自助餐。要的是咖啡廳。"""
        meal = next(m for m in itinerary.MEAL_SLOTS if m["slot"] == "breakfast")
        query = itinerary_meals._query({"name": "大阪 梅田站"}, meal, "")
        self.assertIn("咖啡廳", query)

    def test_breakfast_is_looked_for_near_where_you_wake_up(self):
        """07:30 的時候人還在住宿，不在第一站 ——
        拿第一站當落點會找到一家要先搭車才到得了的咖啡廳。"""
        day = {
            "anchor": {"name": "飯店", "lat": 34.70, "lon": 135.50},
            "items": [{"name": "遠一點的景點", "lat": 34.90, "lon": 135.80,
                       "planned_start": "09:30", "planned_end": "11:00"}],
        }
        meal = dict(next(m for m in itinerary.MEAL_SLOTS if m["slot"] == "breakfast"),
                    start_min=itinerary._to_min("07:30", 0))
        anchor = itinerary_meals._anchor_for(day, meal)
        self.assertEqual(anchor["name"], "飯店")

    def test_lunch_still_starts_from_the_stop_before_it(self):
        """而午餐的落點仍然是吃飯前的最後一站 —— 那條沒有被改掉。"""
        day = {
            "anchor": {"name": "飯店", "lat": 34.70, "lon": 135.50},
            "items": [{"name": "上午那一站", "lat": 34.99, "lon": 135.78,
                       "planned_start": "09:30", "planned_end": "11:00"}],
        }
        meal = dict(next(m for m in itinerary.MEAL_SLOTS if m["slot"] == "lunch"),
                    start_min=itinerary._to_min("11:30", 0))
        self.assertEqual(itinerary_meals._anchor_for(day, meal)["name"], "上午那一站")


if __name__ == "__main__":
    unittest.main()
