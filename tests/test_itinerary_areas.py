"""這趟旅程的形狀：哪幾天在基地、哪幾天出遠門。

這個模組是為了一個真的發生過的失敗而存在的：**一趟京都十五天的行程，排出來
十五天全部在京都市內**，每天兩個點、十一點多就結束。每一天單獨看都對 —— 清水寺、
金閣寺、伏見稻荷都是京都該去的地方。錯在沒有任何一段程式站在整趟的高度看過它。

所以下面每一個 case 對應的都是一種**看起來很正常的行程**：

  * 十五天沒有一天離開基地 —— 而市區的東西第五天就逛完了
  * 一天來回四小時車程只為了在當地待兩小時 —— 那天的真相是「在車上」
  * 連兩天各坐三小時車 —— 第三天沒有人起得來
  * 抵達日排了一整天 —— 那天的行程其實是機場
  * 同一份輸入排出不同的結果 —— 使用者沒辦法問「為什麼是第 7 天」
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import itinerary  # noqa: E402
import itinerary_areas  # noqa: E402


def days(count, *, start="09:00", end="21:00"):
    return [{"day_index": i, "date": f"2026-09-{8 + i:02d}",
             "window_start": start, "window_end": end}
            for i in range(1, count + 1)]


DISTRICTS = [{"name": "東山", "query": "京都 清水寺"},
             {"name": "洛中", "query": "京都 錦市場"},
             {"name": "嵐山", "query": "京都 嵐山"}]
NEAR = {"name": "宇治", "query": "宇治 平等院", "one_way_min": 28, "basis": "google"}
MID = {"name": "奈良", "query": "奈良 近鐵奈良站", "one_way_min": 47, "basis": "google"}
FAR = {"name": "姬路", "query": "姬路城", "one_way_min": 105, "basis": "google"}


class LongTripsLeaveTheCity(unittest.TestCase):
    def test_fifteen_days_in_one_city_get_day_trips(self):
        result = itinerary_areas.allocate(days(15), DISTRICTS, [NEAR, MID, FAR])
        away = [d for d in result["days"] if d["kind"] == "excursion"]
        self.assertTrue(away, "十五天一天都沒出去，就是原本那個 bug")
        self.assertGreaterEqual(len(away), 3)

    def test_never_more_than_the_streak_of_base_days_in_a_row(self):
        """連續待在同一個城市的上限，就是這個模組的存在理由。

        「候選夠多的時候」是前提 —— 候選用完了就只能待在市區，那不是排錯，
        是真的沒有地方可以去（而那件事會出現在 notes 裡）。
        """
        pool = [NEAR, MID, FAR, dict(MID, name="大阪", one_way_min=38),
                dict(NEAR, name="伏見稻荷周邊", one_way_min=20)]
        result = itinerary_areas.allocate(days(15), DISTRICTS, pool)
        streak = 0
        for day in result["days"]:
            streak = 0 if day["kind"] == "excursion" else streak + 1
            self.assertLessEqual(streak, itinerary_areas.BASE_STREAK_MAX + 1,
                                 f"第 {day['day_index']} 天為止連續待在市區太多天")

    def test_a_short_trip_stays_put(self):
        """三天的行程不該把一天丟給車程 —— 短天數的基地城市本來就逛不完。"""
        result = itinerary_areas.allocate(days(3), DISTRICTS, [MID, FAR])
        self.assertEqual([d["kind"] for d in result["days"]],
                         ["district", "district", "district"])

    def test_the_first_and_last_day_never_go_far(self):
        result = itinerary_areas.allocate(days(9), DISTRICTS, [NEAR, MID])
        self.assertEqual(result["days"][0]["kind"], "district")
        self.assertEqual(result["days"][-1]["kind"], "district")

    def test_the_near_ones_come_first(self):
        """前幾天還在認路，第二天就坐兩小時車去陌生的地方，回程那班車最容易錯過。"""
        result = itinerary_areas.allocate(days(15), DISTRICTS, [FAR, MID, NEAR])
        away = [d["area"]["one_way_min"] for d in result["days"]
                if d["kind"] == "excursion"]
        self.assertEqual(away, sorted(away))

    def test_same_input_same_plan(self):
        """使用者要問得出「為什麼是第 7 天」，而每次重整都換答案的東西問不出來。"""
        first = itinerary_areas.allocate(days(12), DISTRICTS, [NEAR, MID, FAR])
        second = itinerary_areas.allocate(days(12), DISTRICTS, [NEAR, MID, FAR])
        self.assertEqual([(d["day_index"], d["area"]["name"]) for d in first["days"]],
                         [(d["day_index"], d["area"]["name"]) for d in second["days"]])


class ItSaysWhySomethingIsNotThere(unittest.TestCase):
    def test_too_far_for_a_day_trip_is_rejected_with_a_reason(self):
        """使用者說「我想去天橋立」而它沒出現時，要有一句他可以反駁的話。"""
        result = itinerary_areas.allocate(
            days(12), DISTRICTS,
            [{"name": "天橋立", "one_way_min": 200, "basis": "google"}])
        self.assertEqual(len(result["skipped"]), 1)
        self.assertIn("住一晚", result["skipped"][0]["reason"])

    def test_a_short_window_cannot_absorb_the_ride(self):
        result = itinerary_areas.allocate(
            days(12, start="10:00", end="17:00"), DISTRICTS, [FAR])
        self.assertEqual([d["kind"] for d in result["days"]], ["district"] * 12)
        self.assertTrue(result["skipped"])
        self.assertIn("分鐘在當地", result["skipped"][0]["reason"])

    def test_no_travel_time_means_no_decision(self):
        """車程查不到就不排 —— 用模型說的數字排，是拿一個編出來的數字決定一整天。"""
        result = itinerary_areas.allocate(days(12), DISTRICTS,
                                          [{"name": "某處", "est_one_way_min": 40}])
        self.assertIn("查不到車程", result["skipped"][0]["reason"])

    def test_what_did_not_fit_is_still_listed(self):
        many = [dict(MID, name=f"遠處{i}") for i in range(9)]
        result = itinerary_areas.allocate(days(9), DISTRICTS, many)
        self.assertTrue(any("天數排不下" in s["reason"] for s in result["skipped"]))


class TheBudgetFollowsTheRide(unittest.TestCase):
    def test_a_day_trip_gets_fewer_stops(self):
        result = itinerary_areas.allocate(days(15), DISTRICTS, [FAR, MID, NEAR])
        home = next(d for d in result["days"] if d["kind"] == "district")
        away = max((d for d in result["days"] if d["kind"] == "excursion"),
                   key=lambda d: d["area"]["one_way_min"])
        self.assertLess(away["budget"]["suggested_stops"],
                        home["budget"]["suggested_stops"],
                        "來回兩小時車程卻排一樣多的點，就是那天走不完的原因")

    def test_the_airport_days_are_shorter(self):
        result = itinerary_areas.allocate(days(9), DISTRICTS, [MID])
        first, middle = result["days"][0], result["days"][1]
        self.assertLess(first["budget"]["suggested_stops"],
                        middle["budget"]["suggested_stops"])
        self.assertTrue(first["reasons"])

    def test_every_day_has_meals_in_its_budget(self):
        result = itinerary_areas.allocate(days(5), DISTRICTS, [])
        for day in result["days"]:
            labels = [m["label"] for m in day["budget"]["meals"]]
            self.assertIn("午餐", labels, f"第 {day['day_index']} 天沒有算吃飯的時間")

    def test_districts_do_not_repeat_back_to_back(self):
        result = itinerary_areas.allocate(days(8), DISTRICTS, [])
        names = [d["area"]["name"] for d in result["days"]]
        for a, b in zip(names, names[1:]):
            self.assertNotEqual(a, b, f"連兩天排同一區（{a}）")


class ItUsesTheSchedulerBudget(unittest.TestCase):
    def test_the_budget_comes_from_the_same_function_the_scheduler_uses(self):
        """預算與排程用同一份計算。兩份會分歧，而分歧的那天沒有人看得出來。"""
        result = itinerary_areas.allocate(days(4), DISTRICTS, [])
        direct = itinerary.day_budget("09:00", "21:00", one_way_min=0, pace=None,
                                      overhead_min=itinerary_areas.AIRPORT_DAY_COST_MIN)
        self.assertEqual(result["days"][0]["budget"]["on_site_min"],
                         direct["on_site_min"])


if __name__ == "__main__":
    unittest.main()
