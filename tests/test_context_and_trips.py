"""季節脈絡（氣候／活動）、自然語言解析、以及旅程清單的重生成。

三個功能，一個共同的失敗模式：**它們都很容易變成看起來很聰明的胡說**。

  * 氣候：查不到就要說查不到。編一個「東京三月大概 15 度」比留白危險得多，
    因為它讀起來一模一樣。
  * 活動：農曆與伊斯蘭曆的日期每年不同，靜態表格釘不住。釘不住就要標成「約」，
    而不是印一個看起來很確定的日期讓人拿去訂票。
  * 行前清單：重生成必須是更新而不是堆疊。一份改三次就有三份重複項目的清單，
    第四次就不會有人打開了。
"""

import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import climate  # noqa: E402
import events  # noqa: E402
import nlq  # noqa: E402
import trips  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402


class Events(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-ev-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def test_new_year_span_wraps_across_december(self):
        """年末年始是 12/28–1/4，查 1 月的日期也必須找得到。"""
        found = events.during("TYO", "2027-01-01", "2027-01-03")
        names = [e["name"] for e in found]
        self.assertIn("年末年始", names)

    def test_lunar_events_are_marked_approximate(self):
        found = events.during("SEL", "2027-01-25", "2027-02-12")
        lunar = next(e for e in found if "설날" in e["name"])
        self.assertEqual(lunar["precision"], "approx")
        self.assertTrue(lunar["display"].startswith("約 "),
                        "抓不準的日期一定要帶「約」，不能印得像確定的")

    def test_exact_events_carry_no_hedge(self):
        found = events.during("TYO", "2027-04-29", "2027-05-05")
        golden = next(e for e in found if e["name"] == "黃金週")
        self.assertEqual(golden["precision"], "exact")
        self.assertFalse(golden["display"].startswith("約 "))

    def test_airport_closure_outranks_a_festival(self):
        """峇里島 Nyepi 全島靜默、機場關閉 24 小時 —— 這比房價重要得多。"""
        pressure = events.pressure("DPS", "2027-03-15", "2027-03-20")
        self.assertEqual(pressure["tone"], "warn")
        self.assertIn("Nyepi", pressure["label"])

    def test_a_season_worth_going_reads_as_good(self):
        pressure = events.pressure("TYO", "2027-03-25", "2027-03-30")
        self.assertEqual(pressure["tone"], "good")

    def test_quiet_dates_say_nothing_rather_than_padding(self):
        pressure = events.pressure("TYO", "2027-06-03", "2027-06-06")
        self.assertEqual(pressure["level"], "none")
        self.assertEqual(pressure["events"], [])


class Climate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-cl-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def test_no_data_reports_unavailable_rather_than_guessing(self):
        outlook = climate.outlook("TYO", "2027-03-01", "2027-03-05")
        self.assertFalse(outlook["available"])
        self.assertIn("尚未抓過", outlook["reason"])
        self.assertNotIn("°C", outlook["summary"],
                         "沒有資料就不能印出一個溫度")

    def test_curated_risks_work_without_any_fetch(self):
        """颱風季是查表的知識，不需要先抓十年氣溫才說得出來。"""
        outlook = climate.outlook("OKA", "2027-09-01", "2027-09-05")
        labels = [r["label"] for r in outlook["risks"]]
        self.assertIn("颱風季", labels)
        self.assertTrue(all(r.get("source") for r in outlook["risks"]),
                        "每一條風險都要附出處")

    def test_city_risk_beats_country_risk(self):
        risks = climate.risks_for("OKA", {8, 9})
        typhoon = [r for r in risks if r["risk"] == "typhoon"]
        self.assertEqual(len(typhoon), 1, "同一種風險不該同時列出城市版與國家版")
        self.assertEqual(typhoon[0]["scope"], "city")

    def test_sunset_matches_reality(self):
        """東京冬至日落約 16:32，夏至約 19:00。算錯的話行程規劃就整個歪掉。"""
        winter = climate.sunset_local(35.68, 139.69, date(2026, 12, 21), 9)
        summer = climate.sunset_local(35.68, 139.69, date(2026, 6, 21), 9)
        self.assertEqual(winter[:2], "16")
        self.assertEqual(summer[:2], "19")

    def test_polar_night_returns_none_not_a_time(self):
        """特羅姆瑟冬至太陽不升起。回一個假的時間比回 None 危險。"""
        self.assertIsNone(climate.sunset_local(69.65, 18.96, date(2026, 12, 21), 1))


class NaturalLanguage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-nlq-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def test_the_headline_sentence_parses_completely(self):
        parsed = nlq.parse("幫我找十月請一天假、五天內、兩萬五以下、從台北直飛的地方",
                           today=date(2026, 8, 24))
        spec = parsed["spec"]
        self.assertEqual(spec["max_leave"], 1)
        self.assertEqual(spec["nights_max"], 4)
        self.assertEqual(spec["budget_twd"], 25000)
        self.assertEqual(spec["origin"], "TPE")
        self.assertTrue(spec["nonstop_only"])
        self.assertEqual(spec["from_date"][:7], "2026-10")
        self.assertEqual(parsed["mode"], "leave_anywhere")

    def test_every_understood_field_names_the_words_it_came_from(self):
        """看不懂它為什麼這樣解讀的話，使用者只能盲目相信 —— 那不叫確認。"""
        parsed = nlq.parse("明年三月中賞櫻，五天四夜，兩萬以內", today=date(2026, 8, 24))
        self.assertTrue(parsed["understood"])
        for item in parsed["understood"]:
            self.assertTrue(item["matched"], f"{item['field']} 沒說出它來自哪幾個字")
            self.assertIn(item["matched"].strip(), "明年三月中賞櫻，五天四夜，兩萬以內")

    def test_missing_pieces_are_reported_not_invented(self):
        parsed = nlq.parse("預算25000、四天、直飛、想避寒", today=date(2026, 8, 24))
        self.assertNotIn("from_date", parsed["spec"], "沒說時間就不該編一個出來")
        self.assertTrue(any("什麼時候" in m for m in parsed["missing"]))

    def test_city_resolves_to_the_airport_actually_flown(self):
        """「大阪」不會是伊丹 —— 從台北出發的人講大阪是指關西。"""
        parsed = nlq.parse("想去大阪賞楓，四天三夜", today=date(2026, 8, 24))
        self.assertIn(parsed["spec"]["destination"], ("KIX", "OSA"))

    def test_empty_input_is_handled(self):
        parsed = nlq.parse("", today=date(2026, 8, 24))
        self.assertEqual(parsed["spec"], {})
        self.assertEqual(parsed["mode"], "unknown")


class Checklist(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-trip-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def setUp(self):
        self.trip = trips.create("TPE", "NRT", "2027-01-15", "2027-01-20",
                                 name="測試行程", adults=2)

    def tearDown(self):
        trips.delete(self.trip["id"])

    def test_regeneration_updates_rather_than_stacks(self):
        first = trips.checklist(self.trip["id"])
        trips.regenerate_checklist(self.trip["id"])
        trips.regenerate_checklist(self.trip["id"])
        again = trips.checklist(self.trip["id"])
        self.assertEqual(len(first), len(again),
                         "重生成三次不該變成三份清單")
        self.assertEqual(len(again), len({item["key"] for item in again}),
                         "key 必須唯一")

    def test_changing_dates_moves_the_due_dates(self):
        before = {i["key"]: i["due_date"] for i in trips.checklist(self.trip["id"])}
        trips.update(self.trip["id"], depart_date="2027-03-15", return_date="2027-03-20")
        after = {i["key"]: i["due_date"] for i in trips.checklist(self.trip["id"])}
        self.assertNotEqual(before.get("checkin"), after.get("checkin"),
                            "改了出發日，線上報到的提醒日期就必須跟著移動")

    def test_ticked_items_survive_regeneration(self):
        item = next(i for i in trips.checklist(self.trip["id"]) if i["key"] == "checkin")
        trips.set_checklist_done(item["id"], True)
        trips.regenerate_checklist(self.trip["id"])
        after = next(i for i in trips.checklist(self.trip["id"]) if i["key"] == "checkin")
        self.assertTrue(after["done"], "打過勾的項目是做過的事的紀錄，不能被重生成清掉")

    def test_nothing_is_overdue_once_the_trip_is_over(self):
        past = trips.create("TPE", "NRT", "2020-01-10", "2020-01-15")
        self.addCleanup(trips.delete, past["id"])
        self.assertFalse(any(i["overdue"] for i in trips.checklist(past["id"])))

    def test_custom_items_are_not_touched_by_regeneration(self):
        added = trips.add_checklist_item(self.trip["id"], "訂機場接送")
        trips.regenerate_checklist(self.trip["id"])
        keys = {i["key"] for i in trips.checklist(self.trip["id"])}
        self.assertIn(added["key"], keys)

    def test_visa_item_appears_only_where_a_visa_is_needed(self):
        japan = {i["key"] for i in trips.checklist(self.trip["id"])}
        self.assertNotIn("visa", japan, "日本免簽，不該出現「辦簽證」")
        australia = trips.create("TPE", "SYD", "2027-01-15", "2027-01-22")
        try:
            keys = {i["key"] for i in trips.checklist(australia["id"])}
            self.assertIn("visa", keys, "澳洲要 ETA，必須出現在清單上")
        finally:
            trips.delete(australia["id"])

    def test_cost_movement_needs_two_snapshots(self):
        self.assertIsNone(trips.cost_movement(self.trip["id"]),
                          "只有一筆快照時無法說出「變便宜多少」，就不要說")
        trips.snapshot_cost(self.trip["id"])
        movement = trips.cost_movement(self.trip["id"])
        self.assertIsNotNone(movement)
        self.assertIn(movement["direction"], ("up", "down", "flat"))


class OneFlightOneTrip(unittest.TestCase):
    """「排行程」這顆按鈕不准長出第二趟。

    重複的旅程不是小事：兩張卡片長得一模一樣，使用者分不出哪一份排過行程，
    然後對著空的那一份按「幫我排」—— 那正是 2026-08-28 那兩輪各燒掉 150 次
    地點查詢的來源。
    """

    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-onetrip-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def _track(self, destination, depart, back):
        from database import TrackedFlight, get_session
        flight_id = f"TPE-{destination}-{depart}-RT-{back}"
        with get_session() as session:
            session.add(TrackedFlight(
                id=flight_id, origin="TPE", destination=destination,
                date=depart, return_date=back, board="低價地圖"))
            session.commit()
        return flight_id

    def test_pressing_it_twice_gives_the_same_trip(self):
        flight_id = self._track("KIX", "2027-01-29", "2027-02-14")
        first = trips.from_tracked(flight_id)
        second = trips.from_tracked(flight_id)
        self.assertEqual(first["id"], second["id"])

    def test_it_adopts_a_trip_the_user_already_made_by_hand(self):
        """先在「行程規劃」按了建立旅程，再從機票列表按「排行程」——
        那是同一趟，不是兩趟。手工建的那一趟沒有 flight_id，所以順便接上去。"""
        flight_id = self._track("CTS", "2027-03-01", "2027-03-06")
        by_hand = trips.create("TPE", "CTS", "2027-03-01", "2027-03-06")
        from_flight = trips.from_tracked(flight_id)
        self.assertEqual(from_flight["id"], by_hand["id"])
        self.assertEqual(from_flight["flight_id"], flight_id)

    def test_a_different_date_is_a_different_trip(self):
        """同一個目的地、不同日期是兩趟 —— 不准合併。"""
        january = trips.create("TPE", "NGO", "2027-01-29", "2027-02-14")
        flight_id = self._track("NGO", "2027-06-01", "2027-06-05")
        june = trips.from_tracked(flight_id)
        self.assertNotEqual(june["id"], january["id"])


if __name__ == "__main__":
    unittest.main()
