"""行事曆匯出（.ics）。

會出錯而且看不出來的地方：

  * 中文照字元折行，切壞一個字，整份檔案在 iOS 匯入失敗
  * UID 每次不同，訂閱的行事曆每天多一份同樣的航班
  * 時間套了時區，人到日本之後整份往前推一小時
  * 一筆日期打錯，寫出 DTSTART:None，整份匯入失敗
  * 取消的訂位、做完的待辦還留在行事曆上
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import itinerary  # noqa: E402
import trip_bookings  # noqa: E402
import trip_calendar  # noqa: E402
import trips  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402


def unfold(ics: str) -> list[str]:
    return ics.replace("\r\n ", "").split("\r\n")


def events(ics: str) -> list[dict]:
    out, current = [], None
    for line in unfold(ics):
        if line == "BEGIN:VEVENT":
            current = {}
        elif line == "END:VEVENT":
            out.append(current)
            current = None
        elif current is not None and ":" in line:
            key, value = line.split(":", 1)
            current[key] = value
    return out


class CalendarTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-ics-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def make_trip(self):
        trip = trips.create("TPE", "KIX", "2027-01-15", "2027-01-18", name="關西, 冬天; 測試")
        self.addCleanup(trips.delete, trip["id"])
        trips.update(trip["id"], outbound_dep="2027-01-15 09:20", outbound_arr="2027-01-15 13:00",
                     inbound_dep="2027-01-18 14:00", inbound_arr="2027-01-18 16:10", pnr="ABC123")
        return trip["id"]

    def test_structure_and_floating_times(self):
        trip_id = self.make_trip()
        ics = trip_calendar.trip_ics(trip_id)
        self.assertTrue(ics.startswith("BEGIN:VCALENDAR\r\n"))
        self.assertTrue(ics.endswith("END:VCALENDAR\r\n"))
        flight = next(e for e in events(ics) if e["UID"].endswith("-flight-outbound@flightclaw"))
        self.assertEqual(flight["DTSTART"], "20270115T092000", "沒有 Z、沒有 TZID：當地牆上時間")
        self.assertEqual(flight["DTEND"], "20270115T130000")
        self.assertIn("ABC123", flight["DESCRIPTION"])

    def test_text_is_escaped(self):
        trip_id = self.make_trip()
        whole = next(e for e in events(trip_calendar.trip_ics(trip_id))
                     if e["UID"].endswith("-trip@flightclaw"))
        self.assertIn("關西\\, 冬天\\; 測試", whole["SUMMARY"])
        self.assertEqual(whole["DTSTART;VALUE=DATE"], "20270115")
        self.assertEqual(whole["DTEND;VALUE=DATE"], "20270119", "全天事件的結束日是不含的那天")

    def test_lines_fold_by_bytes_without_splitting_characters(self):
        trip_id = self.make_trip()
        trip_bookings.add_reservation(trip_id, title="非常長的訂位名稱" * 12, kind="activity",
                                      start_at="2027-01-16 10:00")
        raw = trip_calendar.trip_ics(trip_id).encode("utf-8")
        for line in raw.split(b"\r\n"):
            self.assertLessEqual(len(line), 75)
            line.decode("utf-8")  # 切壞一個中文字的話這裡會丟例外
        title = next(e for e in events(trip_calendar.trip_ics(trip_id))
                     if "-res-" in e["UID"])["SUMMARY"]
        self.assertEqual(title, "非常長的訂位名稱" * 12)

    def test_uids_are_stable_across_exports(self):
        trip_id = self.make_trip()
        trip_bookings.add_stay(trip_id, name="飯店", checkin_date="2027-01-15",
                               checkout_date="2027-01-18")
        first = {e["UID"] for e in events(trip_calendar.trip_ics(trip_id))}
        second = {e["UID"] for e in events(trip_calendar.trip_ics(trip_id))}
        self.assertEqual(first, second)

    def test_stays_reservations_items_and_todos(self):
        trip_id = self.make_trip()
        trip_bookings.add_stay(trip_id, name="京都旅館", checkin_date="2027-01-16",
                               checkout_date="2027-01-18", confirmation="BK9")
        trip_bookings.add_reservation(trip_id, title="新幹線", kind="train",
                                      start_at="2027-01-16 10:15", end_at="2027-01-16 10:30",
                                      status="pending")
        trip_bookings.add_reservation(trip_id, title="取消的", start_at="2027-01-16 12:00",
                                      status="cancelled")
        trip_bookings.add_reservation(trip_id, title="只有日期", start_at="2027-01-17")
        itinerary.ensure_days(trip_id)
        itinerary.add_item(trip_id, "清水寺", day_index=2, lat=34.99, lon=135.78, dwell_min=60)
        itinerary.schedule_day(trip_id, 2)
        evs = events(trip_calendar.trip_ics(trip_id))
        by_summary = {e["SUMMARY"]: e for e in evs}
        stay = by_summary["🏨 京都旅館"]
        self.assertEqual((stay["DTSTART;VALUE=DATE"], stay["DTEND;VALUE=DATE"]),
                         ("20270116", "20270118"))
        self.assertIn("BK9", stay["DESCRIPTION"])
        self.assertIn("新幹線（待確認）", by_summary)
        self.assertNotIn("取消的", by_summary)
        self.assertEqual(by_summary["只有日期"]["DTSTART;VALUE=DATE"], "20270117")
        self.assertTrue(by_summary["清水寺"]["DTSTART"].startswith("20270116T"))
        self.assertTrue(any(s.startswith("☐ ") for s in by_summary), "沒做的待辦要在")

        no_extras = events(trip_calendar.trip_ics(trip_id, items=False, todos=False))
        summaries = {e["SUMMARY"] for e in no_extras}
        self.assertNotIn("清水寺", summaries)
        self.assertFalse(any(s.startswith("☐ ") for s in summaries))

    def test_done_todos_are_left_out(self):
        trip_id = self.make_trip()
        task = trips.add_checklist_item(trip_id, "訂機場接送", due_date="2027-01-10")
        trips.set_checklist_done(task["id"], True)
        summaries = {e["SUMMARY"] for e in events(trip_calendar.trip_ics(trip_id))}
        self.assertNotIn("☐ 訂機場接送", summaries)

    def test_broken_dates_are_skipped_not_written(self):
        trip_id = self.make_trip()
        trips.update(trip_id, inbound_dep="下午兩點")
        ics = trip_calendar.trip_ics(trip_id)
        self.assertNotIn("None", ics)
        self.assertFalse(any(e["UID"].endswith("-flight-inbound@flightclaw") for e in events(ics)))

    def test_missing_trip(self):
        self.assertIsNone(trip_calendar.trip_ics("nope"))

    def test_all_trips_feed_contains_each_trip(self):
        a = self.make_trip()
        b = self.make_trip()
        uids = {e["UID"] for e in events(trip_calendar.all_trips_ics())}
        self.assertIn(f"{a}-trip@flightclaw", uids)
        self.assertIn(f"{b}-trip@flightclaw", uids)


if __name__ == "__main__":
    unittest.main()
