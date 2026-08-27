"""找餐廳：給幾家附近評價高的，讓使用者自己選。

**這條路上沒有模型**，而那是它最重要的性質：候選就是搜尋結果本身，所以
「模型編了一家不存在的店」這種失敗在這裡不存在。

下面守的是四件事：

  * 候選一定是餐飲店，一定有座標，一定在走得到的範圍內
  * 排序不能讓「十幾則的 4.9 分」贏過「三千則的 4.3 分」
  * 找的是**吃飯前那一站**附近，不是當天的重心（重心是一個誰也不在的點）
  * 選了之後只重算那一天，而且不重排順序
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import itinerary  # noqa: E402
import itinerary_meals  # noqa: E402
import trips  # noqa: E402
from maps import client, places  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402

LAT, LON = 35.0, 135.77


def shop(name, *, rating=4.3, count=800, price="PRICE_LEVEL_MODERATE",
         types=("restaurant", "food", "point_of_interest"), lat=LAT, lon=LON,
         summary="Google 寫的一句話。"):
    out = {"id": f"ChIJ_{name}", "displayName": {"text": name},
           "formattedAddress": "京都", "types": list(types),
           "location": {"latitude": lat, "longitude": lon},
           "rating": rating, "userRatingCount": count,
           "primaryTypeDisplayName": {"text": "拉麵店"}}
    if price:
        out["priceLevel"] = price
    if summary:
        out["editorialSummary"] = {"text": summary}
    return out


class MealOptions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-mealopt-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def setUp(self):
        self.results = []
        self.queries = []
        self._real = (client.proxy, client.configured)
        client.configured = lambda: True
        client.proxy = self._fake_proxy
        places.client.proxy = self._fake_proxy

    def tearDown(self):
        client.proxy, client.configured = self._real
        places.client.proxy = self._real[0]

    def _fake_proxy(self, method, endpoint, *, body=None, headers=None, query=None):
        if "searchText" in endpoint:
            self.queries.append((body or {}).get("textQuery"))
            return {"places": self.results}
        if "computeRouteMatrix" in endpoint:
            return {"items": []}
        return {}

    def make_day(self):
        trip = trips.create("TPE", "KIX", "2027-01-15", "2027-01-16", name="測試")
        itinerary.ensure_days(trip["id"])
        itinerary.add_item(trip["id"], "八坂神社", day_index=1, lat=LAT, lon=LON,
                           dwell_min=90)
        itinerary.schedule_all(trip["id"])
        return trip["id"]


class WhatComesBack(MealOptions):
    def test_every_candidate_is_a_real_search_result(self):
        """沒有模型 = 不可能編出一家店。這一條是整個設計的理由。"""
        trip_id = self.make_day()
        self.results = [shop("山元麵藏", rating=4.5, count=2317)]

        out = itinerary_meals.options(trip_id)
        lunch = next(m for m in out["meals"] if m["slot"] == "lunch")
        card = lunch["candidates"][0]
        self.assertEqual(card["name"], "山元麵藏")
        self.assertEqual(card["rating"], 4.5)
        self.assertEqual(card["review_count"], 2317)
        self.assertEqual(card["price"]["symbol"], "¥¥")
        self.assertEqual(card["type"], "拉麵店")
        self.assertTrue(card["summary"])

    def test_it_searches_near_the_stop_before_the_meal(self):
        """找的是吃飯前那一站附近 —— 使用者是從那裡走去吃飯的。"""
        trip_id = self.make_day()
        self.results = [shop("店")]
        itinerary_meals.options(trip_id)
        self.assertTrue(any("八坂神社" in q and "午餐" in q for q in self.queries),
                        self.queries)

    def test_the_preference_goes_into_the_query(self):
        trip_id = self.make_day()
        self.results = [shop("店")]
        itinerary_meals.options(trip_id, preferences="在地小吃")
        self.assertTrue(any("在地小吃" in q for q in self.queries), self.queries)

    def test_a_sight_is_not_a_restaurant(self):
        """搜尋「附近午餐」會回到景點。它們不是吃飯的選項。"""
        trip_id = self.make_day()
        self.results = [shop("清水寺", types=("tourist_attraction",
                                            "point_of_interest")),
                        shop("拉麵店")]
        out = itinerary_meals.options(trip_id)
        names = [c["name"] for c in out["meals"][0]["candidates"]]
        self.assertEqual(names, ["拉麵店"])

    def test_somewhere_across_town_is_not_nearby(self):
        """為了一餐跨半個城市，那一餐會把那天拆掉。"""
        trip_id = self.make_day()
        self.results = [shop("很遠的店", lat=35.2, lon=136.0), shop("近的店")]
        out = itinerary_meals.options(trip_id)
        names = [c["name"] for c in out["meals"][0]["candidates"]]
        self.assertEqual(names, ["近的店"])

    def test_a_missing_price_is_not_invented(self):
        trip_id = self.make_day()
        self.results = [shop("沒標價位的", price=None)]
        out = itinerary_meals.options(trip_id)
        self.assertIsNone(out["meals"][0]["candidates"][0]["price"])

    def test_the_basis_line_says_which_numbers_are_googles(self):
        trip_id = self.make_day()
        self.results = [shop("店")]
        out = itinerary_meals.options(trip_id)
        self.assertIn("Google", out["basis"])
        self.assertIn("估算", out["basis"])


class HowItRanks(MealOptions):
    def test_a_few_glowing_reviews_do_not_beat_thousands_of_good_ones(self):
        trip_id = self.make_day()
        self.results = [shop("十幾則的神店", rating=4.9, count=12),
                        shop("三千則的老店", rating=4.3, count=3000)]

        out = itinerary_meals.options(trip_id)
        names = [c["name"] for c in out["meals"][0]["candidates"]]
        self.assertEqual(names[0], "三千則的老店")

    def test_the_raw_numbers_are_still_shown(self):
        """排序是我們的判斷，數字是 Google 的事實 —— 不可以混在一起講。"""
        trip_id = self.make_day()
        self.results = [shop("十幾則的神店", rating=4.9, count=12)]
        card = itinerary_meals.options(trip_id)["meals"][0]["candidates"][0]
        self.assertEqual(card["rating"], 4.9)
        self.assertEqual(card["review_count"], 12)

    def test_closer_wins_when_the_ratings_are_close(self):
        trip_id = self.make_day()
        self.results = [shop("遠一點", rating=4.35, count=900, lat=35.008, lon=135.778),
                        shop("就在旁邊", rating=4.3, count=900)]
        names = [c["name"] for c in itinerary_meals.options(trip_id)["meals"][0]["candidates"]]
        self.assertEqual(names[0], "就在旁邊")


class Picking(MealOptions):
    def test_picking_costs_nothing_and_lands_in_the_window(self):
        trip_id = self.make_day()
        self.results = [shop("山元麵藏")]
        out = itinerary_meals.options(trip_id)
        card = out["meals"][0]["candidates"][0]
        before = len(self.queries)

        result = itinerary_meals.pick(trip_id, 1, "lunch", card["place_id"])
        self.assertEqual(len(self.queries), before, "選一家不該再送一次搜尋")
        item = next(i for i in result["day"]["items"] if i["name"] == "山元麵藏")
        self.assertEqual(item["meal_slot"], "lunch")
        self.assertGreaterEqual(item["planned_start"], "11:30")

    def test_a_lunch_added_late_still_lands_at_lunchtime(self):
        """**實測踩到的**：補進來的午餐被排到 19:24，而那家店 14:00 就打烊。

        原因是重算時間用 `optimise=False`（不准重排使用者的順序），而新加的項目
        排序在最後 —— 於是「不重排順序」正確地把午餐留在晚餐後面。兩個需求都要
        滿足：不動其他項目的相對順序，也不能把午餐放到晚上。
        """
        trip_id = self.make_day()
        # 這一天已經有一個下午的點跟一家晚餐店，午餐是後來才補的。
        itinerary.add_item(trip_id, "下午的點", day_index=1, lat=LAT, lon=LON,
                           dwell_min=90)
        itinerary.add_item(trip_id, "晚餐店", day_index=1, lat=LAT, lon=LON,
                           kind="food", dwell_min=75, meal_slot="dinner")
        itinerary.schedule_day(trip_id, 1, optimise=False)
        before = [i["name"] for i in itinerary.plan(trip_id)["days"][0]["items"]]

        self.results = [shop("午餐店")]
        card = itinerary_meals.options(trip_id, slot="lunch")["meals"][0]["candidates"][0]
        itinerary_meals.pick(trip_id, 1, "lunch", card["place_id"])

        items = itinerary.plan(trip_id)["days"][0]["items"]
        lunch = next(i for i in items if i["name"] == "午餐店")
        self.assertLessEqual(lunch["planned_start"], "14:00",
                             f"午餐排到 {lunch['planned_start']}")
        # 其他項目的相對順序沒有被動過。
        after = [i["name"] for i in items if i["name"] in before]
        self.assertEqual(after, before)

    def test_the_same_restaurant_cannot_land_on_the_day_twice(self):
        """**實測踩到的**：Day 9 的「休憩處 さるや」11:32 已經是那天的一站
        （沒有標餐期），缺晚餐的搜尋又把它排到第一名 —— 同一家店在同一天出現兩次，
        而它看起來完全正常。

        `itinerary_agent._add_one` 早就有這道檢查，這條路徑當初漏了。
        同一個規則有兩個入口而只有一個擋，那個沒擋的遲早會被走到。
        """
        trip_id = self.make_day()
        self.results = [shop("休憩處")]
        card = itinerary_meals.options(trip_id)["meals"][0]["candidates"][0]
        first = itinerary_meals.pick(trip_id, 1, "lunch", card["place_id"])
        self.assertNotIn("error", first)

        again = itinerary_meals.pick(trip_id, 1, "dinner", card["place_id"])
        self.assertIn("已經排過", again.get("error", ""))
        names = [i["name"] for i in itinerary.plan(trip_id)["days"][0]["items"]]
        self.assertEqual(len([n for n in names if n == "休憩處"]), 1)

    def test_picking_something_never_searched_is_refused(self):
        trip_id = self.make_day()
        result = itinerary_meals.pick(trip_id, 1, "lunch", "ChIJ_不在快取裡")
        self.assertIn("快取", result["error"])

    def test_that_meal_is_no_longer_a_gap(self):
        trip_id = self.make_day()
        self.results = [shop("山元麵藏")]
        card = itinerary_meals.options(trip_id)["meals"][0]["candidates"][0]
        itinerary_meals.pick(trip_id, 1, "lunch", card["place_id"])

        after = itinerary_meals.options(trip_id)
        slots = [m["slot"] for m in after["meals"] if m["day_index"] == 1]
        self.assertNotIn("lunch", slots)


if __name__ == "__main__":
    unittest.main()
