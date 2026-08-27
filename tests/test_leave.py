"""請假最佳化：分組、折算、以及兩個會讓答案完全相反的地方。

這個功能的價值全部押在兩個判斷上，而兩個都不是「排序正確」那麼簡單：

  * **分組**。請 1 天和請 3 天是不同的決策。排成一條長榜的話「請 5 天玩 9 天」
    永遠壓在「請 1 天玩 4 天」上面，而使用者問的是後者。
  * **折算**。把假折成錢之後，最佳解會隨折算率改變 —— 而且應該改變。一天假值
    NT$2,000 的人和值 NT$10,000 的人本來就該得到不同的建議。測試要證明它真的
    會變，否則那個滑桿只是裝飾。
"""

import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import holidays  # noqa: E402
import leave  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402


class DayCalendar(unittest.TestCase):
    """日曆本身：週末、國定連假、個人行事曆的優先序。"""

    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-leave-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def test_weekend_and_holiday(self):
        cal = leave.day_calendar(date(2026, 10, 5), date(2026, 10, 15))
        # 2026-10-09(五)～10-11(日) 是國慶連假（10/10 逢週六，補假移到 10/9）
        self.assertEqual(cal["2026-10-09"]["kind"], leave.HOLIDAY)
        self.assertEqual(cal["2026-10-09"]["name"], "國慶日")
        self.assertEqual(cal["2026-10-05"]["kind"], leave.WORKDAY)
        self.assertEqual(cal["2026-10-17"] if "2026-10-17" in cal else
                         cal["2026-10-11"]["kind"], leave.HOLIDAY)

    def test_personal_busy_blocks_a_window(self):
        blocks = [{"start": "2026-10-09", "end": "2026-10-12",
                   "kind": "busy", "label": "婚禮"}]
        cal = leave.day_calendar(date(2026, 10, 1), date(2026, 10, 31), blocks)
        self.assertTrue(cal["2026-10-10"]["busy"])
        plans = leave._build_plans(cal, date(2026, 10, 1), date(2026, 10, 31),
                                   range(3, 6), None, 3)
        # 沒有任何方案可以橫跨那幾天
        for plan in plans:
            self.assertFalse(plan.depart <= "2026-10-10" <= plan.back,
                             f"{plan.depart}–{plan.back} 跨過了標記為 busy 的日子")

    def test_leave_taken_days_are_free(self):
        """已經請掉的假不該再算一次成本 —— 那筆假已經付出去了。"""
        plain = leave.day_calendar(date(2026, 11, 2), date(2026, 11, 8))
        self.assertEqual(plain["2026-11-03"]["kind"], leave.WORKDAY)
        blocks = [{"start": "2026-11-03", "end": "2026-11-04",
                   "kind": "leave_taken", "label": "已排休"}]
        marked = leave.day_calendar(date(2026, 11, 2), date(2026, 11, 8), blocks)
        self.assertEqual(marked["2026-11-03"]["kind"], leave.LEAVE_TAKEN)
        plans = leave._build_plans(marked, date(2026, 11, 2), date(2026, 11, 8),
                                   range(3, 4), None, 5)
        window = next(p for p in plans if p.depart == "2026-11-02")
        self.assertNotIn("2026-11-03", window.leave_dates)


class Grouping(unittest.TestCase):
    """分組與折算。"""

    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-leave2-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def test_groups_are_keyed_by_leave_days(self):
        result = leave.optimize("TPE", None, "2026-10-01", "2026-10-31",
                                nights_min=3, nights_max=5, max_leave=3)
        keys = [g["leave_days"] for g in result["groups"]]
        self.assertEqual(keys, sorted(keys), "分組必須依請假天數遞增")
        self.assertEqual(len(keys), len(set(keys)), "同一個請假天數不能出現兩組")
        for group in result["groups"]:
            for plan in group["plans"]:
                self.assertEqual(plan["leave_days"], group["leave_days"])

    def test_no_destination_means_no_prices_but_still_answers(self):
        """不給目的地也要有答案 —— 「哪幾天請假最划算」本身就是問題。"""
        result = leave.optimize("TPE", None, "2026-10-01", "2026-10-31")
        self.assertFalse(result["has_prices"])
        self.assertTrue(result["groups"])
        self.assertIsNotNone(result["best"])
        self.assertEqual(result["best"]["basis"], "ratio_only")

    def test_leave_day_value_changes_the_winner(self):
        """滑桿必須真的會改變答案，否則它只是裝飾。"""
        plans = [
            _plan("2026-10-02", "2026-10-05", 4, [], 20000),   # 不請假、貴
            _plan("2026-10-08", "2026-10-11", 4, ["2026-10-08"], 9000),  # 請 1 天、便宜
        ]
        cheap = leave._group(plans, leave_day_value=1000)
        rich = leave._group(plans, leave_day_value=20000)
        self.assertEqual(leave._overall_best(cheap, 1000)["depart"], "2026-10-08",
                         "假很便宜時，應該選便宜票多請一天")
        self.assertEqual(leave._overall_best(rich, 20000)["depart"], "2026-10-02",
                         "假很貴時，應該選不用請假的那個")

    def test_evening_departure_removes_the_departure_day(self):
        result_plain = leave.optimize("TPE", None, "2026-11-02", "2026-11-30",
                                      nights_min=2, nights_max=3, max_leave=1)
        result_evening = leave.optimize("TPE", None, "2026-11-02", "2026-11-30",
                                        nights_min=2, nights_max=3, max_leave=1,
                                        depart_after_work=True)
        self.assertGreater(result_evening["candidates"], result_plain["candidates"],
                           "下班後才飛應該解鎖更多組合")
        flagged = [p for g in result_evening["groups"] for p in g["plans"]
                   if p["requires_evening_flight"]]
        self.assertTrue(flagged, "省下來的那一天必須被標記，不能偷偷算漂亮")

    def test_unpublished_year_is_declared_not_assumed(self):
        """官方還沒公布的年份要說出來。

        「這個月沒有連假」和「還不知道有沒有連假」是兩件不同的事，把後者畫成
        前者等於叫人放棄一個可能存在的假期。
        """
        future = max(holidays.PUBLISHED_YEARS) + 2
        confidence = leave.calendar_confidence(date(future, 3, 1), date(future, 3, 31))
        self.assertFalse(confidence["complete"])
        self.assertIn(str(future), confidence["note"])

    def test_group_keeps_the_longest_plan_visible(self):
        """標題說「最多可以玩 N 天」，那個方案就不能被價格排序截掉。"""
        result = leave.optimize("TPE", None, "2026-09-20", "2026-11-05",
                                nights_min=2, nights_max=6, max_leave=3,
                                limit_per_group=1)
        for group in result["groups"]:
            shown = max(p["days"] for p in group["plans"])
            self.assertEqual(shown, group["max_days"],
                             f"{group['title']} 的標題提到 {group['max_days']} 天，"
                             "清單裡卻看不到那個方案")


def _plan(depart, back, days, leave_dates, price):
    plan = leave.Plan(depart, back, days, days - 1, leave_dates, [],
                      {"twd": price}, False, False)
    return plan


if __name__ == "__main__":
    unittest.main()
