"""當地行程的排程器。

這個模組存在的理由是「排程不能交給 LLM」，所以它的正確性沒有第二道防線 ——
模型不會在旁邊看著它排錯。下面每一個 case 都對應一種**排錯了但畫面看起來很正常**
的失敗：

  * 順序排得比使用者自己排還差 —— 那還不如不要排
  * 同一份輸入每次排出不同結果 —— 使用者沒辦法拿它跟同行的人討論
  * 塞不下的東西悄悄不見 —— 他會以為自己沒加進去，然後再加一次
  * 一個三小時的行程順帶犧牲後面那個二十分鐘的 —— 連坐，而且沒有理由
  * 釘住的項目被移走 —— 釘住的意思就是不准移走
  * 排到公休日 —— 資料裡明明就有營業時間
  * 沒有座標的點被丟掉 —— 使用者手打的東西不該因為缺經緯度就消失
"""

import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import itinerary  # noqa: E402
import trips  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402

# 同緯度上的三個點，經度差換算成公尺約 912 / 4558。用合成座標而不是真地標，
# 是為了讓「哪個順序比較短」在斷言裡是算得出來的，不是我覺得的。
LAT = 35.0
WEST, MID, EAST = 135.700, 135.710, 135.760


class SchedulerBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-itin-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def make_trip(self, depart="2027-01-15", back="2027-01-18"):
        trip = trips.create("TPE", "KIX", depart, back, name="測試")
        itinerary.ensure_days(trip["id"])
        return trip["id"]

    def weekday_of(self, trip_id, day_index=1):
        plan = itinerary.plan(trip_id)
        day = next(d for d in plan["days"] if d["day_index"] == day_index)
        return date.fromisoformat(day["date"]).weekday()


class Days(SchedulerBase):
    def test_days_come_from_trip_dates(self):
        trip_id = self.make_trip("2027-01-15", "2027-01-18")
        plan = itinerary.plan(trip_id)
        self.assertEqual([d["day_index"] for d in plan["days"]], [1, 2, 3, 4])
        self.assertEqual(plan["days"][0]["date"], "2027-01-15")
        self.assertEqual(plan["days"][-1]["date"], "2027-01-18")

    def test_shortening_the_trip_releases_items_instead_of_deleting_them(self):
        """行程縮短時，第 4 天的點退回候選池。

        刪掉是最糟的選項：使用者改回程日的時候想的是機票，不是「順便把我查過的
        地方清掉」。退回候選池他還看得到，也還拖得回來。
        """
        trip_id = self.make_trip("2027-01-15", "2027-01-18")
        itinerary.add_item(trip_id, "第四天的點", day_index=4, lat=LAT, lon=WEST)

        trips.update(trip_id, return_date="2027-01-16")

        plan = itinerary.plan(trip_id)
        self.assertEqual([d["day_index"] for d in plan["days"]], [1, 2])
        names = [c["name"] for c in plan["candidates"]]
        self.assertIn("第四天的點", names)


class Ordering(SchedulerBase):
    def test_geographic_order_beats_input_order(self):
        """輸入 西→東→中，排完要變成 西→中→東。

        沒有起點錨的時候，使用者排最前面的那個是固定起點（那是他拖過去的），
        後面的才重排。
        """
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "西", day_index=1, lat=LAT, lon=WEST, dwell_min=30)
        itinerary.add_item(trip_id, "東", day_index=1, lat=LAT, lon=EAST, dwell_min=30)
        itinerary.add_item(trip_id, "中", day_index=1, lat=LAT, lon=MID, dwell_min=30)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertEqual([i["name"] for i in result["items"]], ["西", "中", "東"])

    def test_same_input_orders_the_same_way_twice(self):
        trip_id = self.make_trip()
        for name, lon in (("A", WEST), ("B", EAST), ("C", MID)):
            itinerary.add_item(trip_id, name, day_index=1, lat=LAT, lon=lon, dwell_min=20)

        first = [i["name"] for i in itinerary.schedule_day(trip_id, 1)["items"]]
        second = [i["name"] for i in itinerary.schedule_day(trip_id, 1)["items"]]
        self.assertEqual(first, second)

    def test_anchor_decides_the_starting_point(self):
        """起點錨（住宿）在東邊時，整天要從東往西走，不是照輸入順序。"""
        trip_id = self.make_trip()
        itinerary.update_day(trip_id, 1, start_anchor_kind="stay",
                             start_anchor_name="飯店", start_anchor_lat=LAT,
                             start_anchor_lon=EAST)
        itinerary.add_item(trip_id, "西", day_index=1, lat=LAT, lon=WEST, dwell_min=30)
        itinerary.add_item(trip_id, "中", day_index=1, lat=LAT, lon=MID, dwell_min=30)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertEqual([i["name"] for i in result["items"]], ["中", "西"])
        # 第一段是從錨點出發的，所以它沒有 from_item_id。
        self.assertIsNotNone(result["items"][0]["leg_in"])


class ManualOrder(SchedulerBase):
    def test_dragging_an_order_is_not_optimised_away(self):
        """拖拉排序之後重算時間，順序要照使用者拖的。

        這是最容易寫成假功能的一條路徑：拖 → 存 → 重算 → 重算順手最佳化 →
        彈回去。使用者會拖第二次、第三次，然後不再用這個功能。
        """
        trip_id = self.make_trip()
        west = itinerary.add_item(trip_id, "西", day_index=1, lat=LAT, lon=WEST, dwell_min=20)
        east = itinerary.add_item(trip_id, "東", day_index=1, lat=LAT, lon=EAST, dwell_min=20)
        mid = itinerary.add_item(trip_id, "中", day_index=1, lat=LAT, lon=MID, dwell_min=20)

        # 地理最佳解是 西→中→東，但使用者硬要 西→東→中。
        wanted = [west["id"], east["id"], mid["id"]]
        itinerary.reorder_day(trip_id, 1, wanted)
        result = itinerary.schedule_day(trip_id, 1, optimise=False)
        self.assertEqual([i["name"] for i in result["items"]], ["西", "東", "中"])

        # 時間還是有重算的 —— 順序被尊重不代表數字可以是舊的。
        self.assertEqual(result["items"][0]["planned_start"], "09:00")
        self.assertIsNotNone(result["items"][1]["leg_in"])

        # 他自己按「照地理位置重排」才會被最佳化。
        optimised = itinerary.schedule_day(trip_id, 1, optimise=True)
        self.assertEqual([i["name"] for i in optimised["items"]], ["西", "中", "東"])


class OrderingRespectsOpeningHours(SchedulerBase):
    """排序要看的是「幾點結束」，不是「移動幾分鐘」。

    實測大阪第二天：只看移動排出 飯店→梅田空中庭園→大阪城，而梅田 09:30 才開、
    大阪城 09:00 就開 —— 先去了還沒開門的那家，在門口站 16 分鐘。八天累積 78 分。
    等開門的時間跟坐在車上的時間，對使用者來說一樣是時間。
    """

    def test_it_visits_the_open_one_first(self):
        trip_id = self.make_trip()
        weekday = self.weekday_of(trip_id, 1)
        itinerary.update_day(trip_id, 1, window_start="09:00", window_end="21:00",
                             start_anchor_kind="stay", start_anchor_name="飯店",
                             start_anchor_lat=LAT, start_anchor_lon=WEST)
        # 「晚開的」比較近，「早開的」比較遠 —— 只看移動一定先去晚開的那個。
        itinerary.add_item(
            trip_id, "晚開的", day_index=1, lat=LAT, lon=MID, dwell_min=60,
            hours_json='{"periods": {"%d": [["11:00", "20:00"]]}}' % weekday)
        itinerary.add_item(
            trip_id, "早開的", day_index=1, lat=LAT, lon=EAST, dwell_min=60,
            hours_json='{"periods": {"%d": [["09:00", "20:00"]]}}' % weekday)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertEqual([i["name"] for i in result["items"]], ["早開的", "晚開的"])
        # 先去早開的那家，等待就被吃掉在路上了。
        self.assertLess(result["totals"]["wait_min"], 60)

    def test_a_long_wait_is_said_out_loud(self):
        """排序避不掉的等待要講出來 —— 通常是「這天開始得太早」，而那是使用者
        改一下時間窗就能解決的事，前提是他知道有這回事。"""
        trip_id = self.make_trip()
        weekday = self.weekday_of(trip_id, 1)
        itinerary.update_day(trip_id, 1, window_start="09:00", window_end="21:00")
        itinerary.add_item(
            trip_id, "十一點才開", day_index=1, lat=LAT, lon=WEST, dwell_min=60,
            hours_json='{"periods": {"%d": [["11:00", "20:00"]]}}' % weekday)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertEqual(result["totals"]["wait_min"], 120)
        self.assertTrue(any("等開門" in w for w in result["warnings"]))


class Packing(SchedulerBase):
    def _tight_day(self, trip_id):
        itinerary.update_day(trip_id, 1, window_start="09:00", window_end="12:00")

    def test_travel_and_dwell_accumulate_into_real_times(self):
        trip_id = self.make_trip()
        itinerary.update_day(trip_id, 1, window_start="09:00", window_end="21:00")
        itinerary.add_item(trip_id, "第一站", day_index=1, lat=LAT, lon=WEST, dwell_min=60)
        itinerary.add_item(trip_id, "第二站", day_index=1, lat=LAT, lon=MID, dwell_min=45)

        result = itinerary.schedule_day(trip_id, 1)
        first, second = result["items"]
        self.assertEqual(first["planned_start"], "09:00")
        self.assertEqual(first["planned_end"], "10:00")
        # 912 公尺 × 1.35 繞路 ÷ 80 公尺/分 ≈ 15 分，加上每一段 10 分鐘的門口時間
        # （找入口、買票、上廁所），所以第二站 10:25 到。
        #
        # **leg 上的數字沒有被動過** —— 緩衝是另外累加的。改進 leg 的分鐘數會讓
        # 「Google 說 15 分」變成一個沒有人查得出來源的 25 分。
        self.assertEqual(second["planned_start"], "10:25")
        self.assertEqual(second["planned_end"], "11:10")
        self.assertEqual(second["leg_in"]["travel_mode"], "WALK")
        self.assertEqual(second["leg_in"]["basis"], "estimated")
        self.assertEqual(second["leg_in"]["duration_text"], "15 分")
        self.assertEqual(result["totals"]["slack_min"], itinerary.TRANSITION_MIN)

    def test_a_long_item_does_not_take_the_short_one_after_it_down(self):
        """跳過，不是截斷。

        直覺的做法是「超過時間窗就把後面全部砍掉」。但那讓第 2 個五小時的行程
        順帶犧牲第 3 個三十分鐘的 —— 使用者對後者的期待，沒有任何理由被前者連坐。
        """
        trip_id = self.make_trip()
        self._tight_day(trip_id)
        itinerary.add_item(trip_id, "短A", day_index=1, lat=LAT, lon=WEST, dwell_min=30)
        itinerary.add_item(trip_id, "長B", day_index=1, lat=LAT, lon=MID, dwell_min=300)
        itinerary.add_item(trip_id, "短C", day_index=1, lat=LAT, lon=EAST, dwell_min=30)

        result = itinerary.schedule_day(trip_id, 1)
        placed = [i["name"] for i in result["items"]]
        dropped = [i["name"] for i in result["overflow"]]

        self.assertIn("短A", placed)
        self.assertIn("短C", placed)          # ← 這一行就是這個 case 的全部理由
        self.assertEqual(dropped, ["長B"])
        self.assertIn("超過", result["overflow"][0]["reason"])

    def test_overflow_is_kept_not_deleted(self):
        trip_id = self.make_trip()
        self._tight_day(trip_id)
        itinerary.add_item(trip_id, "塞不下", day_index=1, lat=LAT, lon=WEST, dwell_min=600)
        itinerary.schedule_day(trip_id, 1)

        plan = itinerary.plan(trip_id)
        day = plan["days"][0]
        self.assertEqual([i["name"] for i in day["overflow"]], ["塞不下"])

    def test_locked_item_survives_a_day_it_does_not_fit_in(self):
        """釘住 = 不准移走。塞不下就說這天會超時，而不是把它踢掉。"""
        trip_id = self.make_trip()
        self._tight_day(trip_id)
        itinerary.add_item(trip_id, "非去不可", day_index=1, lat=LAT, lon=WEST,
                           dwell_min=600, locked=True)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertEqual([i["name"] for i in result["items"]], ["非去不可"])
        self.assertTrue(result["totals"]["over_window"])
        self.assertTrue(any("超過" in w for w in result["warnings"]))


class OpeningHours(SchedulerBase):
    def test_closed_that_weekday_goes_to_overflow_with_a_reason(self):
        trip_id = self.make_trip()
        weekday = self.weekday_of(trip_id, 1)
        itinerary.add_item(trip_id, "公休的店", day_index=1, lat=LAT, lon=WEST,
                           hours_json='{"closed_weekdays": [%d]}' % weekday)
        itinerary.add_item(trip_id, "有開的店", day_index=1, lat=LAT, lon=MID)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertEqual([i["name"] for i in result["items"]], ["有開的店"])
        self.assertEqual(result["overflow"][0]["name"], "公休的店")
        self.assertIn("公休", result["overflow"][0]["reason"])
        self.assertIn("Google", result["overflow"][0]["reason"],
                      "依據要講出來 —— 判斷錯時使用者才有機會反駁")

    def test_arriving_before_opening_waits_instead_of_pretending(self):
        trip_id = self.make_trip()
        weekday = self.weekday_of(trip_id, 1)
        itinerary.update_day(trip_id, 1, window_start="09:00", window_end="21:00")
        itinerary.add_item(
            trip_id, "十點才開", day_index=1, lat=LAT, lon=WEST, dwell_min=60,
            hours_json='{"periods": {"%d": [["10:00", "17:00"]]}}' % weekday)

        result = itinerary.schedule_day(trip_id, 1)
        item = result["items"][0]
        self.assertEqual(item["planned_start"], "10:00")
        self.assertEqual(item["wait_min"], 60)

    def test_a_place_that_cannot_finish_before_closing_goes_to_overflow(self):
        trip_id = self.make_trip()
        weekday = self.weekday_of(trip_id, 1)
        itinerary.update_day(trip_id, 1, window_start="15:00", window_end="21:00")
        itinerary.add_item(
            trip_id, "四點關門", day_index=1, lat=LAT, lon=WEST, dwell_min=90,
            hours_json='{"periods": {"%d": [["09:00", "16:00"]]}}' % weekday)

        result = itinerary.schedule_day(trip_id, 1)

        self.assertEqual(result["items"], [])
        self.assertEqual(result["overflow"][0]["name"], "四點關門")
        self.assertIn("營業時間", result["overflow"][0]["reason"])

    def test_unknown_hours_are_marked_not_assumed(self):
        """沒有營業時間資料時照排，但那一項要標「未知」。

        假設它開著會讓人白跑，假設它關著會刪掉人家想去的地方。兩邊都不能猜。
        """
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "不知道幾點開", day_index=1, lat=LAT, lon=WEST)
        result = itinerary.schedule_day(trip_id, 1)
        self.assertTrue(result["items"][0]["hours_unknown"])


class ReasonsSurviveAReload(SchedulerBase):
    """排程說出來的話要落地，不能只活在那一次呼叫的回傳值裡。

    只回傳不儲存的話，使用者重新整理一次，公休、超時、沒有座標全部消失 ——
    而畫面看起來完全正常，只是不再解釋任何事。一個排到公休日的行程，靜靜地
    長得跟排得很好的行程一模一樣。
    """

    def test_overflow_reason_is_still_there_after_reload(self):
        trip_id = self.make_trip()
        itinerary.update_day(trip_id, 1, window_start="09:00", window_end="12:00")
        itinerary.add_item(trip_id, "太久了", day_index=1, lat=LAT, lon=WEST, dwell_min=600)
        itinerary.schedule_day(trip_id, 1)

        reloaded = itinerary.plan(trip_id)["days"][0]
        self.assertEqual(reloaded["overflow"][0]["name"], "太久了")
        self.assertIn("超過", reloaded["overflow"][0]["reason"])

    def test_day_warnings_are_still_there_after_reload(self):
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "沒座標", day_index=1)
        itinerary.schedule_day(trip_id, 1)

        reloaded = itinerary.plan(trip_id)["days"][0]
        self.assertTrue(any("沒有座標" in w for w in reloaded["warnings"]))
        self.assertTrue(reloaded["items"][0]["unroutable"])

    def test_wait_survives_a_reload(self):
        trip_id = self.make_trip()
        weekday = self.weekday_of(trip_id, 1)
        itinerary.add_item(
            trip_id, "十點才開", day_index=1, lat=LAT, lon=WEST, dwell_min=60,
            hours_json='{"periods": {"%d": [["10:00", "17:00"]]}}' % weekday)
        itinerary.schedule_day(trip_id, 1)

        reloaded = itinerary.plan(trip_id)["days"][0]
        self.assertEqual(reloaded["items"][0]["wait_min"], 60)


class MissingCoordinates(SchedulerBase):
    def test_an_item_without_coordinates_is_kept_and_flagged(self):
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "有座標", day_index=1, lat=LAT, lon=WEST)
        itinerary.add_item(trip_id, "手打的，沒座標", day_index=1)

        result = itinerary.schedule_day(trip_id, 1)
        names = [i["name"] for i in result["items"]]
        self.assertIn("手打的，沒座標", names)
        unrouted = next(i for i in result["items"] if i["name"] == "手打的，沒座標")
        self.assertTrue(unrouted["unroutable"])
        self.assertIsNone(unrouted["planned_start"])
        self.assertTrue(any("沒有座標" in w for w in result["warnings"]))


class RichDescriptions(SchedulerBase):
    def test_every_item_has_a_practical_visit_tip_even_without_google_copy(self):
        trip_id = self.make_trip()
        created = itinerary.add_item(
            trip_id, "手動加入的景點", day_index=1,
            kind="sight", lat=LAT, lon=WEST, dwell_min=90)

        self.assertNotIn("summary", created)
        self.assertIn("1 小時 30 分", created["visit_tip"])
        self.assertIn("主要參觀動線", created["visit_tip"])

    def test_food_tip_mentions_the_meal_slot_and_queue_buffer(self):
        trip_id = self.make_trip()
        created = itinerary.add_item(
            trip_id, "午餐店", day_index=1, kind="food", meal_slot="lunch",
            lat=LAT, lon=WEST, dwell_min=60)

        self.assertIn("午餐預留 1 小時", created["visit_tip"])
        self.assertIn("候位", created["visit_tip"])


class Estimates(SchedulerBase):
    def test_long_hops_stop_pretending_you_walk(self):
        """5.5 公里不是用走的。分界的位置比精度重要 —— 要的就是這個分界。"""
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "起點", day_index=1, lat=LAT, lon=WEST, dwell_min=10)
        itinerary.add_item(trip_id, "很遠", day_index=1, lat=LAT, lon=EAST, dwell_min=10)

        result = itinerary.schedule_day(trip_id, 1)
        leg = result["items"][1]["leg_in"]
        self.assertEqual(leg["travel_mode"], "TRANSIT")
        self.assertIn("公里", leg["distance_text"])

    def test_every_leg_says_it_is_an_estimate(self):
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "A", day_index=1, lat=LAT, lon=WEST)
        itinerary.add_item(trip_id, "B", day_index=1, lat=LAT, lon=MID)
        itinerary.schedule_day(trip_id, 1)

        plan = itinerary.plan(trip_id)
        legs = plan["days"][0]["legs"]
        self.assertTrue(legs)
        self.assertTrue(all(leg["estimated"] for leg in legs))
        self.assertIn("估算", plan["basis_note"])


def _itinerary_rows(trip_id: str) -> dict:
    """這個 trip_id 在四張當地行程表上還剩幾列。"""
    from database import get_session
    from itinerary_models import (ItineraryDay, ItineraryItem, ItineraryJob,
                                  ItineraryLeg)
    with get_session() as session:
        return {label: session.query(model).filter(
                    model.trip_id == trip_id).count()
                for label, model in (("days", ItineraryDay), ("items", ItineraryItem),
                                     ("legs", ItineraryLeg), ("jobs", ItineraryJob))}


class DeletingATripTakesTheItineraryWithIt(unittest.TestCase):
    """外鍵上寫著 ON DELETE CASCADE，但 SQLite 沒開 foreign_keys —— 那句話是裝飾。

    這個 DB 裡已經躺著三趟被刪掉的旅程留下的 35 天、131 個項目、111 段路線：
    查不到、刪不掉、也不會有人發現。
    """

    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-purge-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def test_no_rows_are_left_behind(self):
        trip = trips.create("TPE", "MNL", "2026-11-05", "2026-11-07")
        itinerary.ensure_days(trip["id"])
        itinerary.add_item(trip["id"], "某個地方", day_index=1,
                           lat=14.5896, lon=120.9750)
        itinerary.schedule_all(trip["id"])
        self.assertTrue(itinerary.plan(trip["id"])["days"])

        self.assertTrue(trips.delete(trip["id"]))
        # 直接數資料列 —— `plan()` 在旅程不存在時回 None，那句話問不出
        # 「有沒有留下垃圾」，而留下垃圾正是這裡要守的東西。
        self.assertEqual(_itinerary_rows(trip["id"]),
                         {"days": 0, "items": 0, "legs": 0, "jobs": 0})

    def test_it_only_takes_its_own(self):
        keep = trips.create("TPE", "KIX", "2026-12-01", "2026-12-05")
        gone = trips.create("TPE", "NRT", "2026-12-01", "2026-12-05")
        for trip_id in (keep["id"], gone["id"]):
            itinerary.ensure_days(trip_id)
            itinerary.add_item(trip_id, "地方", day_index=1, lat=35.0, lon=135.0)

        trips.delete(gone["id"])
        self.assertTrue(itinerary.plan(keep["id"])["days"])
        self.assertEqual(len(itinerary.plan(keep["id"])["days"][0]["items"]), 1)


if __name__ == "__main__":
    unittest.main()
