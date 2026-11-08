"""多段住宿與訂位。

每一個 case 都對應一種**畫面看起來正常、其實錯了**的失敗：

  * 換到京都之後，每天早上還從大阪出門 —— 每一段都有分鐘數，只是全部算錯起點
  * 換飯店那天晚上「回住宿」算回早上退房的那間
  * 使用者自己指定的起點被同步蓋掉
  * 刪掉的住宿被舊欄位「搬回來」
  * 兩段住宿的免費取消期限只提醒得到一個
  * 舊客戶端（iOS App）只會送 stay_name，送了之後什麼都沒變
"""

import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import itinerary  # noqa: E402
import signals  # noqa: E402
import trip_bookings  # noqa: E402
import trips  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402

# 合成座標：大阪、京都兩間飯店相距約 40 公里，京都那間旁邊 500 公尺有一個點。
OSAKA = (34.700, 135.500)
KYOTO = (34.990, 135.760)
NEAR_KYOTO = (34.990, 135.7655)


class BookingsBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-bookings-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def make_trip(self, depart="2027-01-15", back="2027-01-20"):
        trip = trips.create("TPE", "KIX", depart, back, name="關西")
        self.addCleanup(trips.delete, trip["id"])
        return trip["id"]

    def osaka_then_kyoto(self, trip_id):
        """大阪三晚（15/16/17）→ 京都兩晚（18/19），20 號回國。"""
        osaka = trip_bookings.add_stay(
            trip_id, name="大阪飯店", checkin_date="2027-01-15", checkout_date="2027-01-18",
            lat=OSAKA[0], lon=OSAKA[1], price_twd=12000, free_cancel_until="2027-01-10")
        kyoto = trip_bookings.add_stay(
            trip_id, name="京都旅館", checkin_date="2027-01-18", checkout_date="2027-01-20",
            lat=KYOTO[0], lon=KYOTO[1], price_twd=9000, free_cancel_until="2027-01-12")
        return osaka["stay"], kyoto["stay"]

    def day(self, trip_id, index):
        return next(d for d in itinerary.plan(trip_id)["days"] if d["day_index"] == index)


class Anchors(BookingsBase):
    def test_each_day_starts_from_last_nights_stay(self):
        trip_id = self.make_trip()
        self.osaka_then_kyoto(trip_id)
        starts = {d["day_index"]: (d["anchor"] or {}).get("name")
                  for d in itinerary.plan(trip_id)["days"]}
        # 抵達日沒有前一晚，從當晚入住的那間出發。
        self.assertEqual(starts[1], "大阪飯店")
        self.assertEqual(starts[3], "大阪飯店")
        # 18 號早上還在大阪退房 —— 前一晚睡在大阪。
        self.assertEqual(starts[4], "大阪飯店")
        self.assertEqual(starts[5], "京都旅館", "換到京都之後，早上就該從京都出門")
        self.assertEqual(starts[6], "京都旅館", "回國那天早上從最後一晚的住處出發")

    def test_moving_day_returns_to_the_new_stay(self):
        trip_id = self.make_trip()
        self.osaka_then_kyoto(trip_id)
        self.assertEqual((self.day(trip_id, 4)["end_anchor"] or {}).get("name"), "京都旅館")
        self.assertIsNone(self.day(trip_id, 3)["end_anchor"], "沒換飯店的那天晚上回起點")
        self.assertIsNone(self.day(trip_id, 6)["end_anchor"])

    def test_return_leg_is_measured_to_the_evening_stay(self):
        """換飯店那天，最後一站在京都旁邊：回程應該是走幾分鐘，不是回大阪的一小時。"""
        trip_id = self.make_trip()
        self.osaka_then_kyoto(trip_id)
        itinerary.add_item(trip_id, "京都車站附近", day_index=4,
                           lat=NEAR_KYOTO[0], lon=NEAR_KYOTO[1], dwell_min=30)
        moving = itinerary.schedule_day(trip_id, 4)
        itinerary.add_item(trip_id, "京都車站附近", day_index=3,
                           lat=NEAR_KYOTO[0], lon=NEAR_KYOTO[1], dwell_min=30)
        staying = itinerary.schedule_day(trip_id, 3)
        self.assertLess(moving["totals"]["return_min"], 20)
        self.assertGreater(staying["totals"]["return_min"],
                           moving["totals"]["return_min"] * 3,
                           "沒換飯店的那天要回大阪，回程必須明顯比較長")

    def test_custom_anchor_is_left_alone(self):
        trip_id = self.make_trip()
        itinerary.ensure_days(trip_id)
        itinerary.update_day(trip_id, 2, start_anchor_kind="custom",
                             start_anchor_name="朋友家", start_anchor_lat=34.6,
                             start_anchor_lon=135.4)
        self.osaka_then_kyoto(trip_id)
        self.assertEqual(self.day(trip_id, 2)["anchor"]["name"], "朋友家")

    def test_deleting_a_stay_releases_its_days(self):
        trip_id = self.make_trip()
        _, kyoto = self.osaka_then_kyoto(trip_id)
        result = trip_bookings.delete_stay(kyoto["id"])
        self.assertIn(5, result["anchors_changed"])
        self.assertIsNone(self.day(trip_id, 5)["anchor"],
                          "不住的飯店不能留著當起點")
        self.assertIsNone(self.day(trip_id, 4)["end_anchor"])

    def test_unlocated_stay_does_not_anchor(self):
        trip_id = self.make_trip()
        trip_bookings.add_stay(trip_id, name="還沒定位的飯店",
                               checkin_date="2027-01-15", checkout_date="2027-01-20")
        self.assertIsNone(self.day(trip_id, 2)["anchor"])

    def test_unlocated_last_night_does_not_borrow_tonights_hotel(self):
        """前一晚住在沒定位的地方：早上沒有起點，不是從今晚才入住的飯店出門。"""
        trip_id = self.make_trip()
        trip_bookings.add_stay(trip_id, name="沒定位的大阪", checkin_date="2027-01-15",
                               checkout_date="2027-01-18")
        trip_bookings.add_stay(trip_id, name="京都旅館", checkin_date="2027-01-18",
                               checkout_date="2027-01-20", lat=KYOTO[0], lon=KYOTO[1])
        self.assertIsNone(self.day(trip_id, 4)["anchor"], "18 號早上人還在大阪")
        self.assertEqual(self.day(trip_id, 5)["anchor"]["name"], "京都旅館")

    def test_shifting_trip_dates_resyncs(self):
        trip_id = self.make_trip()
        self.osaka_then_kyoto(trip_id)
        trips.update(trip_id, depart_date="2027-01-16", return_date="2027-01-20")
        # 晚一天出發，換飯店那天（18 號）從第 4 天變成第 3 天 —— 終點要跟著日期走，
        # 不是留在原本的第 4 天。
        self.assertEqual(self.day(trip_id, 3)["date"], "2027-01-18")
        self.assertEqual((self.day(trip_id, 3)["end_anchor"] or {}).get("name"), "京都旅館")


class Summary(BookingsBase):
    def test_trip_fields_mirror_the_stays(self):
        trip_id = self.make_trip()
        self.osaka_then_kyoto(trip_id)
        trip = trips.get(trip_id)
        self.assertEqual(trip["stay_name"], "大阪飯店 → 京都旅館")
        self.assertEqual(trip["booked_stay_twd"], 21000)

    def test_unpriced_stays_leave_the_total_empty(self):
        trip_id = self.make_trip()
        trip_bookings.add_stay(trip_id, name="A", checkin_date="2027-01-15",
                               checkout_date="2027-01-20")
        self.assertIsNone(trips.get(trip_id)["booked_stay_twd"], "沒填金額不是 0 元")

    def test_legacy_stay_name_becomes_a_stay(self):
        trip_id = self.make_trip()
        trips.update(trip_id, stay_name="舊的飯店", stay_free_cancel_until="2027-01-05")
        rows = trip_bookings.stays(trip_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "舊的飯店")
        self.assertEqual((rows[0]["checkin_date"], rows[0]["checkout_date"]),
                         ("2027-01-15", "2027-01-20"))
        # 只有一段時，舊客戶端改名字要改到那一段上。
        trips.update(trip_id, stay_name="改過的飯店")
        self.assertEqual([s["name"] for s in trip_bookings.stays(trip_id)], ["改過的飯店"])

    def test_deleted_stay_is_not_resurrected(self):
        trip_id = self.make_trip()
        trips.update(trip_id, stay_name="舊的飯店")
        only = trip_bookings.stays(trip_id)[0]
        trip_bookings.delete_stay(only["id"])
        self.assertEqual(trip_bookings.stays(trip_id), [])
        self.assertIsNone(trips.get(trip_id)["stay_name"])

    def test_legacy_patch_does_not_guess_between_two_stays(self):
        trip_id = self.make_trip()
        self.osaka_then_kyoto(trip_id)
        trips.update(trip_id, stay_name="哪一間？")
        self.assertEqual([s["name"] for s in trip_bookings.stays(trip_id)],
                         ["大阪飯店", "京都旅館"])
        self.assertEqual(trips.get(trip_id)["stay_name"], "大阪飯店 → 京都旅館")

    def test_coverage_reports_gaps_and_overlaps(self):
        trip_id = self.make_trip()
        trip_bookings.add_stay(trip_id, name="A", checkin_date="2027-01-15",
                               checkout_date="2027-01-17")
        trip_bookings.add_stay(trip_id, name="B", checkin_date="2027-01-16",
                               checkout_date="2027-01-18")
        cov = trip_bookings.coverage(trip_id)
        self.assertEqual(cov["nights"], 5)
        self.assertEqual(cov["gaps"], ["2027-01-18", "2027-01-19"])
        self.assertEqual([o["date"] for o in cov["overlaps"]], ["2027-01-16"])

    def test_invalid_stays_are_refused(self):
        trip_id = self.make_trip()
        self.assertIn("error", trip_bookings.add_stay(
            trip_id, name="X", checkin_date="2027-01-18", checkout_date="2027-01-18"))
        self.assertIn("error", trip_bookings.add_stay(
            trip_id, name="", checkin_date="2027-01-15", checkout_date="2027-01-16"))
        self.assertIn("error", trip_bookings.add_stay(
            trip_id, name="X", checkin_date="2027-01-15", checkout_date="2027-01-16", lat=1.0))


class Checklist(BookingsBase):
    def test_each_stay_has_its_own_cancel_deadline(self):
        trip_id = self.make_trip()
        osaka, kyoto = self.osaka_then_kyoto(trip_id)
        keys = {i["key"]: i for i in trips.checklist(trip_id)}
        self.assertIn(f"stay_cancel_{osaka['id']}", keys)
        self.assertIn(f"stay_cancel_{kyoto['id']}", keys)
        self.assertNotIn("stay_cancel", keys, "舊的單一期限項目要被取代，不是並存")
        self.assertEqual(keys[f"stay_cancel_{kyoto['id']}"]["due_date"], "2027-01-11")

    def test_gap_item_only_once_something_is_booked(self):
        trip_id = self.make_trip()
        self.assertNotIn("stay_gap", {i["key"] for i in trips.checklist(trip_id)})
        trip_bookings.add_stay(trip_id, name="A", checkin_date="2027-01-15",
                               checkout_date="2027-01-18")
        gap = next(i for i in trips.checklist(trip_id) if i["key"] == "stay_gap")
        self.assertIn("2 晚", gap["label"])

    def test_pending_reservation_item_clears_when_confirmed(self):
        trip_id = self.make_trip()
        res = trip_bookings.add_reservation(
            trip_id, title="嵐山小火車", kind="train", start_at="2027-01-19 10:02",
            status="pending")["reservation"]
        key = f"reservation_confirm_{res['id']}"
        self.assertIn(key, {i["key"] for i in trips.checklist(trip_id)})
        trip_bookings.update_reservation(res["id"], status="confirmed")
        self.assertNotIn(key, {i["key"] for i in trips.checklist(trip_id)})


class Timeline(BookingsBase):
    def test_bookings_land_on_their_day_in_time_order(self):
        trip_id = self.make_trip()
        self.osaka_then_kyoto(trip_id)
        trips.update(trip_id, outbound_dep="2027-01-15 09:20", outbound_arr="2027-01-15 13:00")
        trip_bookings.add_reservation(trip_id, title="懷石晚餐", kind="restaurant",
                                      start_at="2027-01-18 19:00", location="祇園")
        trip_bookings.add_reservation(trip_id, title="新幹線", kind="train",
                                      start_at="2027-01-18 10:15",
                                      from_name="新大阪", to_name="京都")
        trip_bookings.add_reservation(trip_id, title="取消的", kind="activity",
                                      start_at="2027-01-18 12:00", status="cancelled")
        moving = self.day(trip_id, 4)
        # 沒填時間的退房排在早上、入住排在下午 —— 不是全部堆到 19:00 的晚餐後面。
        self.assertEqual([b["title"] for b in moving["bookings"]],
                         ["退房 大阪飯店", "新幹線", "入住 京都旅館", "懷石晚餐"])
        self.assertIsNone(moving["bookings"][0]["time"], "排序位置不能變成畫面上的時間")
        arrival = self.day(trip_id, 1)
        self.assertEqual(arrival["bookings"][0]["type"], "flight")
        self.assertEqual(arrival["bookings"][0]["time"], "09:20")

    def test_reservation_validation(self):
        trip_id = self.make_trip()
        self.assertIn("error", trip_bookings.add_reservation(trip_id, title="", kind="train"))
        self.assertIn("error", trip_bookings.add_reservation(trip_id, title="X", kind="rocket"))
        self.assertIn("error", trip_bookings.add_reservation(
            trip_id, title="X", start_at="2027-01-18 10:00", end_at="2027-01-18 09:00"))


class Signals(BookingsBase):
    def test_every_stay_deadline_can_signal(self):
        today = date.today()
        depart = today + timedelta(days=20)
        trip_id = self.make_trip(depart.isoformat(), (depart + timedelta(days=4)).isoformat())
        trip_bookings.add_stay(
            trip_id, name="A", checkin_date=depart.isoformat(),
            checkout_date=(depart + timedelta(days=2)).isoformat(),
            free_cancel_until=(today + timedelta(days=1)).isoformat())
        trip_bookings.add_stay(
            trip_id, name="B", checkin_date=(depart + timedelta(days=2)).isoformat(),
            checkout_date=(depart + timedelta(days=4)).isoformat(),
            free_cancel_until=(today + timedelta(days=2)).isoformat())
        out = signals.trip_signals(trips.get(trip_id), today)
        titles = [s.title for s in out if s.kind == signals.STAY_DEADLINE]
        self.assertEqual(len(titles), 2, "兩段住宿、兩個期限，兩則都要出現")
        self.assertTrue(any("「A」" in t for t in titles))


class Purge(BookingsBase):
    def test_deleting_the_trip_removes_its_bookings(self):
        trip = trips.create("TPE", "KIX", "2027-01-15", "2027-01-20")
        self.osaka_then_kyoto(trip["id"])
        trip_bookings.add_reservation(trip["id"], title="X")
        trips.delete(trip["id"])
        self.assertEqual(trip_bookings.stays(trip["id"]), [])
        self.assertEqual(trip_bookings.reservations(trip["id"]), [])


if __name__ == "__main__":
    unittest.main()
