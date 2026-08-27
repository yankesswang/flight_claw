"""吃飯、門口緩衝、回住宿 —— 一天裡真的會花掉時間、而排程器以前當成零的三件事。

以前排出來的一天長這樣：`09:00 清水寺 → 11:00 結束`。畫面上看起來這天只排了一個
點、還空著一整個下午；實際上人是要吃午餐的，而那頓飯連同走過去、排隊、坐下，
很容易就是一個半小時。**少算它們的後果不是「時間不準」，是「這天塞不塞得下」
這個唯一要回答的問題答錯了** —— 使用者照著排滿，到了現場才發現走不完。

下面每一個 case 都對應一種**看起來很正常的行程**：

  * 沒有午餐，於是那天看起來還能再塞兩個點
  * 一家午餐店被排在 10:20（時間上可行，實際上店還沒開始供餐）
  * 在市場待了兩小時之後又留一小時吃飯 —— 同一餐算了兩次
  * 最後一站在山上結束，行程說 18:00 結束，實際上 19:20 才回得到床上
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import itinerary  # noqa: E402
import trips  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402

LAT = 35.0
WEST, MID, EAST = 135.700, 135.710, 135.760


class MealBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-meal-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def make_trip(self, start="09:00", end="21:00"):
        trip = trips.create("TPE", "KIX", "2027-01-15", "2027-01-18", name="測試")
        itinerary.ensure_days(trip["id"])
        itinerary.update_day(trip["id"], 1, window_start=start, window_end=end)
        return trip["id"]

    def slots(self, result):
        return {m["slot"]: m for m in result["meals"]}


class MealsTakeTime(MealBase):
    def test_a_day_without_a_restaurant_still_reserves_lunch(self):
        """沒有指定餐廳不代表那一小時不存在。留一段時間出來，比假裝不用吃誠實。"""
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "早上的", day_index=1, lat=LAT, lon=WEST, dwell_min=90)
        itinerary.add_item(trip_id, "下午的", day_index=1, lat=LAT, lon=EAST, dwell_min=90)

        result = itinerary.schedule_day(trip_id, 1)
        lunch = self.slots(result).get("lunch")
        self.assertIsNotNone(lunch, "12 點多的那一天沒有午餐")
        self.assertGreaterEqual(lunch["start"], "11:30")
        self.assertLessEqual(lunch["start"], "14:00")
        self.assertEqual(result["totals"]["meal_min"], result["budget"]["actual"]["meal_min"])

    def test_the_reserved_meal_pushes_the_rest_of_the_day(self):
        """吃飯的時間要真的從後面的行程扣掉，不然它只是畫面上的裝飾。"""
        trip_id = self.make_trip()
        for name, lon in (("一", WEST), ("二", MID), ("三", EAST)):
            itinerary.add_item(trip_id, name, day_index=1, lat=LAT, lon=lon, dwell_min=120)

        result = itinerary.schedule_day(trip_id, 1)
        lunch = self.slots(result)["lunch"]
        after = [i for i in result["items"] if i["planned_start"] >= lunch["end"]]
        self.assertTrue(after, "午餐之後沒有任何一站，那頓飯沒有被算進時間裡")

    def test_a_short_day_gets_no_dinner(self):
        """一天排到 15:00 就結束，晚餐不該憑空出現在行程上。"""
        trip_id = self.make_trip(end="15:00")
        itinerary.add_item(trip_id, "一", day_index=1, lat=LAT, lon=WEST, dwell_min=60)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertIn("lunch", self.slots(result))
        self.assertNotIn("dinner", self.slots(result))

    def test_a_long_day_gets_dinner_even_when_the_sights_end_early(self):
        """景點逛完不等於那天不用吃晚餐。"""
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "一", day_index=1, lat=LAT, lon=WEST, dwell_min=60)

        result = itinerary.schedule_day(trip_id, 1)
        dinner = self.slots(result).get("dinner")
        self.assertIsNotNone(dinner)
        self.assertGreaterEqual(dinner["start"], "17:30")
        # 但它不算進「幾點逛完」—— 否則每一種順序的分數都會被晚餐拉成一樣。
        self.assertLess(result["totals"]["end_time"], "17:30")

    def test_the_free_time_is_named(self):
        """「這天還空著五個半小時」是「還能再塞一個點嗎」的答案，而它以前不存在。"""
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "一", day_index=1, lat=LAT, lon=WEST, dwell_min=60)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertGreater(result["totals"]["free_min"], 240)


class ARestaurantIsNotJustAnotherStop(MealBase):
    def test_a_lunch_place_is_not_scheduled_at_ten_twenty(self):
        """時間上排得下，實際上店還沒開始供餐 —— 跟排到一家沒開門的店一樣。"""
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "午餐店", day_index=1, lat=LAT, lon=MID,
                           kind="food", dwell_min=60, meal_slot="lunch")
        itinerary.add_item(trip_id, "早上的", day_index=1, lat=LAT, lon=WEST, dwell_min=45)

        result = itinerary.schedule_day(trip_id, 1)
        lunch = next(i for i in result["items"] if i["name"] == "午餐店")
        self.assertGreaterEqual(lunch["planned_start"], "11:30")

    def test_a_named_restaurant_replaces_the_reserved_block(self):
        """有名字的一餐比一段空白有用 —— 但兩個都留就是同一餐算了兩次。"""
        trip_id = self.make_trip(end="15:00")
        itinerary.add_item(trip_id, "午餐店", day_index=1, lat=LAT, lon=MID,
                           kind="food", dwell_min=60, meal_slot="lunch")

        result = itinerary.schedule_day(trip_id, 1)
        self.assertNotIn("lunch", self.slots(result))

    def test_two_hours_in_a_market_counts_as_lunch(self):
        """判準是重疊夠久，不是它叫什麼名字。"""
        trip_id = self.make_trip(end="16:00")
        itinerary.add_item(trip_id, "錦市場", day_index=1, lat=LAT, lon=MID,
                           kind="food", dwell_min=180)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertNotIn("lunch", self.slots(result))

    def test_a_meal_that_cannot_fit_the_window_is_said_out_loud(self):
        """硬塞一頓 21:30 的晚餐，等於默默把使用者設的時間窗改掉。

        所以塞不下的時候不塞，但**要講**：使用者可以把結束時間往後挪，前提是
        他知道有這回事。少了這句話，那一天看起來就只是「沒有安排晚餐」。
        """
        trip_id = self.make_trip(end="19:00")
        itinerary.add_item(trip_id, "整天的", day_index=1, lat=LAT, lon=WEST,
                           dwell_min=480)
        itinerary.add_item(trip_id, "收尾的", day_index=1, lat=LAT, lon=MID,
                           dwell_min=30)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertNotIn("dinner", self.slots(result))
        self.assertTrue([w for w in result["warnings"] if "晚餐" in w],
                        result["warnings"])
        # 午餐則是另一種失敗：整個時段都在同一個景點裡，所以那天只能邊走邊吃 ——
        # 一樣要講，而且不是靠在原地空等兩個半小時來「解決」。
        self.assertTrue([w for w in result["warnings"] if "午餐" in w],
                        result["warnings"])
        self.assertEqual(result["items"][0]["planned_start"], "09:00")


class TheOrderHasToLetYouEat(MealBase):
    """2-opt 搬不動一家餐廳，而那正是這裡最需要的一種移動。

    實測（京都 15 天乾跑）：3 天的午餐被排到 14:40、16:37、16:33，
    **而每一天都只要把那一家往前搬一格就解決了** —— 分數（餐點遲到分鐘數是第二個
    鍵）明明比較好，2-opt 就是走不到那個排列，因為任何一次反轉都會順便打亂其他點。
    所以排序多了一段 or-opt：把單一個點抽出來、插到別的位置。
    """

    def test_a_restaurant_gets_moved_earlier_into_its_window(self):
        trip_id = self.make_trip()
        itinerary.update_day(trip_id, 1, start_anchor_kind="stay",
                             start_anchor_name="飯店",
                             start_anchor_lat=LAT, start_anchor_lon=135.700)
        # 五個景點沿著一條線散開，午餐店在靠近起點的地方 ——
        # 只看移動距離的話它「順路」排在很後面。
        for name, lon in (("景1", 135.712), ("景2", 135.724), ("景3", 135.736),
                          ("景4", 135.748), ("景5", 135.760)):
            itinerary.add_item(trip_id, name, day_index=1, lat=LAT, lon=lon,
                               dwell_min=75)
        itinerary.add_item(trip_id, "午餐店", day_index=1, lat=LAT, lon=135.718,
                           kind="food", dwell_min=60, meal_slot="lunch")

        result = itinerary.schedule_day(trip_id, 1)
        lunch = next(i for i in result["items"] if i["name"] == "午餐店")
        self.assertLessEqual(lunch["planned_start"], "14:00",
                             f"午餐排到 {lunch['planned_start']}，or-opt 沒有把它搬進時段")
        self.assertGreaterEqual(lunch["planned_start"], "11:30")

    def test_a_day_too_full_to_eat_on_time_says_so(self):
        """排太滿的那一天可能真的沒有「準時吃飯又不擠掉東西」的排法。

        那個取捨是使用者的（砍一個點或晚點吃），不是演算法的 —— 但他要先知道
        有這回事。**靜靜排一頓 16:33 的午餐，畫面上看起來跟排得很好完全一樣。**
        """
        trip_id = self.make_trip()
        # 午餐店釘在最遠的一端，而且每個點都很久：怎麼排都吃不到準時的午餐。
        for name, lon in (("久1", 135.70), ("久2", 135.85), ("久3", 135.95)):
            itinerary.add_item(trip_id, name, day_index=1, lat=LAT, lon=lon,
                               dwell_min=200, locked=True)
        itinerary.add_item(trip_id, "午餐店", day_index=1, lat=LAT, lon=136.05,
                           kind="food", dwell_min=60, meal_slot="lunch", locked=True)

        result = itinerary.schedule_day(trip_id, 1)
        lunch = next(i for i in result["items"] if i["name"] == "午餐店")
        if lunch["planned_start"] > "14:00":
            self.assertTrue(
                [w for w in result["warnings"] if "午餐" in w and "超過" in w],
                f"午餐排到 {lunch['planned_start']} 卻沒有講：{result['warnings']}")


class GettingHomeIsPartOfTheDay(MealBase):
    def test_the_ride_home_is_counted(self):
        """行程說 18:00 結束、實際上 19:20 才回得到床上，是兩件不同的事。"""
        trip_id = self.make_trip()
        itinerary.update_day(trip_id, 1, start_anchor_kind="stay",
                             start_anchor_name="飯店",
                             start_anchor_lat=LAT, start_anchor_lon=WEST)
        itinerary.add_item(trip_id, "很遠的", day_index=1, lat=LAT, lon=EAST, dwell_min=60)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertGreater(result["totals"]["return_min"], 0)
        self.assertGreater(result["totals"]["home_by"], result["totals"]["end_time"])
        self.assertTrue(result["totals"]["return_text"])

    def test_getting_home_too_late_is_a_warning(self):
        trip_id = self.make_trip(end="12:00")
        itinerary.update_day(trip_id, 1, start_anchor_kind="stay",
                             start_anchor_name="飯店",
                             start_anchor_lat=LAT, start_anchor_lon=WEST)
        itinerary.add_item(trip_id, "很遠的", day_index=1, lat=LAT, lon=EAST,
                           dwell_min=140, locked=True)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertTrue([w for w in result["warnings"] if "才到得了" in w],
                        result["warnings"])

    def test_no_anchor_means_no_invented_ride_home(self):
        """沒有住宿就不知道要回哪裡 —— 猜一個座標會讓每一天多出一段假的車程。"""
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "一", day_index=1, lat=LAT, lon=WEST, dwell_min=60)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertEqual(result["totals"]["return_min"], 0)
        self.assertIsNone(result["totals"]["return_text"])


class ThePlanKeepsTheNumbers(MealBase):
    def test_a_reloaded_plan_still_knows_about_meals(self):
        """重新整理一次之後，吃飯的時間塊不能消失 —— 它是行程的一部分，
        不是那一次呼叫的副產品（跟 warnings 同一個理由）。"""
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "一", day_index=1, lat=LAT, lon=WEST, dwell_min=120)
        itinerary.schedule_day(trip_id, 1)

        day = itinerary.plan(trip_id)["days"][0]
        self.assertTrue(day["meals"])
        self.assertTrue(day["budget"]["planned"]["suggested_stops"])
        self.assertEqual(day["totals"]["meal_min"],
                         sum(m["minutes"] for m in day["meals"]))


if __name__ == "__main__":
    unittest.main()
