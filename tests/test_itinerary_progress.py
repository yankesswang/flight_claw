"""「幫我排」跑到哪了。

這個功能存在的理由是一句實際的抱怨：那個 POST 要跑兩三分鐘，而畫面上只有一句
「這會花幾十秒」跟一個轉圈圈。**一個卡住的請求跟一個正在做事的請求，轉圈圈長得
一模一樣** —— 使用者沒有辦法決定要不要再等。

下面的 case 守的是三件事，而第三件最容易被寫成「看起來很專業的謊」：

  * 每一步都要有一句給人看的話（不是狀態機的代號）
  * 中斷了要看得出來中斷（不是永遠轉圈圈）
  * **總量還不知道的時候不准給百分比** —— 假的進度條比沒有進度條更糟，
    因為使用者會照著它決定要不要繼續等
"""

import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import itinerary  # noqa: E402
import trips  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402


class Progress(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-prog-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def make_trip(self):
        trip = trips.create("TPE", "KIX", "2027-01-15", "2027-01-18", name="測試")
        itinerary.ensure_days(trip["id"])
        return trip["id"]

    def test_nothing_ran_yet_is_not_an_error(self):
        """開頁時就會問一次 —— 「還沒跑過」不是 404。"""
        self.assertIsNone(itinerary.progress(self.make_trip()))

    def test_no_percent_until_the_total_is_known(self):
        """要排幾個點取決於分區與車程，而那要等第一段跑完才知道。

        在那之前給百分比就是編的。0% 也不行 —— 一條停在 0% 的進度條看起來像壞掉。
        """
        trip_id = self.make_trip()
        itinerary.progress_begin(trip_id, current="正在想這趟該去哪幾個區域")
        state = itinerary.progress(trip_id)
        self.assertEqual(state["status"], "running")
        self.assertTrue(state["active"])
        self.assertIsNone(state["percent"])
        self.assertEqual(state["total"], 0)
        self.assertIn("區域", state["current"])

    def test_the_percent_appears_once_the_work_is_countable(self):
        trip_id = self.make_trip()
        itinerary.progress_begin(trip_id)
        itinerary.progress_set(trip_id, phase="places", total=10, bump=3,
                               current="第 2 天：正在查 東大寺")
        state = itinerary.progress(trip_id)
        self.assertEqual(state["percent"], 30)
        self.assertEqual(state["phase"], "places")
        self.assertIn("東大寺", state["current"])

    def test_going_past_the_estimate_does_not_go_past_99(self):
        """補漏那一輪會超出估計值。衝到 120% 的進度條會讓人以為是別的東西壞了。"""
        trip_id = self.make_trip()
        itinerary.progress_begin(trip_id)
        itinerary.progress_set(trip_id, total=10, bump=14)
        self.assertEqual(itinerary.progress(trip_id)["percent"], 99)

    def test_finishing_reaches_a_hundred(self):
        trip_id = self.make_trip()
        itinerary.progress_begin(trip_id)
        itinerary.progress_set(trip_id, total=10, bump=4)
        itinerary.progress_finish(trip_id, note="排好 42 個地方")
        state = itinerary.progress(trip_id)
        self.assertEqual(state["status"], "done")
        self.assertFalse(state["active"])
        self.assertEqual(state["percent"], 100)
        self.assertIn("42", state["note"])

    def test_a_failure_says_why(self):
        trip_id = self.make_trip()
        itinerary.progress_begin(trip_id)
        itinerary.progress_finish(trip_id, error="LLM 連線失敗")
        state = itinerary.progress(trip_id)
        self.assertEqual(state["status"], "failed")
        self.assertIn("連線", state["error"])

    def test_a_dead_run_shows_as_stale_not_as_running(self):
        """請求死了就沒有人會來更新它 —— 而永遠轉圈圈是最糟的失敗方式。"""
        trip_id = self.make_trip()
        itinerary.progress_begin(trip_id)
        original = itinerary.PROGRESS_STALE_SECONDS
        itinerary.PROGRESS_STALE_SECONDS = 0
        try:
            time.sleep(0.01)
            state = itinerary.progress(trip_id)
        finally:
            itinerary.PROGRESS_STALE_SECONDS = original
        self.assertEqual(state["status"], "stale")
        self.assertFalse(state["active"])

    def test_a_second_run_replaces_the_first(self):
        """一趟一列，覆寫。這裡要回答的是「現在」，不是「上次」。"""
        trip_id = self.make_trip()
        itinerary.progress_begin(trip_id)
        itinerary.progress_set(trip_id, total=10, bump=9)
        itinerary.progress_begin(trip_id, current="第二次")
        state = itinerary.progress(trip_id)
        self.assertEqual(state["done"], 0)
        self.assertEqual(state["current"], "第二次")

    def test_progress_writes_never_break_the_planning(self):
        """進度條壞掉不該讓排行程失敗。沒有那一列的時候 set 是 no-op。"""
        itinerary.progress_set("沒有這個 trip", bump=1, current="x")
        itinerary.progress_finish("沒有這個 trip")

    def test_scheduling_reports_each_day(self):
        """排程是最後也最容易看起來像卡住的一段：十幾次路線矩陣，畫面上不會變。"""
        trip_id = self.make_trip()
        seen = []
        itinerary.schedule_all(trip_id, on_day=lambda i, pos, total: seen.append((i, pos, total)))
        self.assertEqual([s[0] for s in seen], [1, 2, 3, 4])
        self.assertEqual(seen[0][2], 4)

    def test_a_callback_that_raises_does_not_stop_the_scheduling(self):
        trip_id = self.make_trip()

        def boom(index, position, total):
            raise RuntimeError("進度寫壞了")

        result = itinerary.schedule_all(trip_id, on_day=boom)
        self.assertEqual(len(result["days"]), 4)


if __name__ == "__main__":
    unittest.main()
