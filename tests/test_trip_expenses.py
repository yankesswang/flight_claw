"""實際花費帳本。

每一個 case 都對應一種「數字看起來對、其實錯了」的失敗：

  * 住宿改了金額，帳本還是舊的（因為被複製了一份）
  * 一個月後重新換匯，整趟花費自己變了
  * 分帳少算一個人、或把沒記付款人的那筆算進某個人頭上
  * 預估的「當地花費」拿去跟「吃」一項比，永遠顯示超支
  * 拿掉同行者之後，他付的那幾筆靜靜消失在分帳裡
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fx  # noqa: E402
import trip_bookings  # noqa: E402
import trip_expenses  # noqa: E402
import trips  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402


def fake_convert(price, currency):
    rate = {"TWD": 1.0, "JPY": 0.21}[(currency or "TWD").upper()]
    return fx.Conversion(round(price * rate), price, currency, rate,
                         "identity" if rate == 1.0 else "live", 0)


class LedgerBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-ledger-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def setUp(self):
        patcher = mock.patch.object(fx, "convert", side_effect=fake_convert)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_trip(self, travelers=None):
        trip = trips.create("TPE", "KIX", "2027-01-15", "2027-01-20", name="關西", adults=2)
        self.addCleanup(trips.delete, trip["id"])
        if travelers:
            trip_expenses.set_travelers(trip["id"], travelers)
        return trip["id"]

    def summary(self, trip_id, cost=None):
        return trip_expenses.summary(trip_id, cost=cost or {"lines": [], "total": {"mid": 0}})


class Recording(LedgerBase):
    def test_foreign_amount_is_frozen_in_twd(self):
        trip_id = self.make_trip()
        row = trip_expenses.add(trip_id, title="一蘭", amount=1000, currency="jpy",
                                category="food", spent_on="2027-01-16")["expense"]
        self.assertEqual((row["currency"], row["amount_twd"], row["fx_rate"]), ("JPY", 210, 0.21))
        # 匯率之後變了：已經記的那筆不能跟著變。
        with mock.patch.object(fx, "convert", side_effect=lambda p, c: fx.Conversion(
                round(p * 0.3), p, c, 0.3, "live", 0)):
            trip_expenses.update(row["id"], note="好吃")
            self.assertEqual(trip_expenses.expenses(trip_id)[0]["amount_twd"], 210)
            # 編輯表單會把沒改的金額、幣別整個送回來 —— 那不算改。
            trip_expenses.update(row["id"], note="很好吃", amount=1000, currency="JPY")
            self.assertEqual(trip_expenses.expenses(trip_id)[0]["amount_twd"], 210)
            # 改了金額才重算。
            again = trip_expenses.update(row["id"], amount=2000)["expense"]
            self.assertEqual(again["amount_twd"], 600)

    def test_card_statement_twd_wins(self):
        trip_id = self.make_trip()
        row = trip_expenses.add(trip_id, title="藥妝", amount=10000, currency="JPY",
                                category="shopping", amount_twd=2150)["expense"]
        self.assertEqual(row["amount_twd"], 2150)
        self.assertEqual(row["fx_source"], "manual")

    def test_invalid_rows_are_refused(self):
        trip_id = self.make_trip(["A", "B"])
        self.assertIn("error", trip_expenses.add(trip_id, title="", amount=1))
        self.assertIn("error", trip_expenses.add(trip_id, title="x", amount=0))
        self.assertIn("error", trip_expenses.add(trip_id, title="x", amount=1, category="rocket"))
        self.assertIn("error", trip_expenses.add(trip_id, title="x", amount=1, paid_by="C"))
        self.assertIn("error", trip_expenses.add(trip_id, title="x", amount=1, split=["A", "Z"]))


class Booked(LedgerBase):
    def test_booked_items_are_read_live_not_copied(self):
        trip_id = self.make_trip()
        trips.update(trip_id, booked_flight_twd=8000)
        stay = trip_bookings.add_stay(trip_id, name="大阪飯店", checkin_date="2027-01-15",
                                      checkout_date="2027-01-20", price_twd=15000)["stay"]
        trip_bookings.add_reservation(trip_id, title="新幹線", kind="train", price_twd=1500)
        trip_bookings.add_reservation(trip_id, title="取消的", kind="activity",
                                      price_twd=999, status="cancelled")
        s = self.summary(trip_id)
        self.assertEqual(s["booked_twd"], 8000 * 2 + 15000 + 1500, "機票是每人價 × 人數；取消的不算")
        trip_bookings.update_stay(stay["id"], price_twd=12000)
        self.assertEqual(self.summary(trip_id)["booked_twd"], 16000 + 12000 + 1500)

    def test_plan_groups_compare_like_with_like(self):
        trip_id = self.make_trip()
        trip_expenses.add(trip_id, title="拉麵", amount=300, category="food")
        trip_expenses.add(trip_id, title="地鐵", amount=200, category="transport")
        trip_bookings.add_reservation(trip_id, title="懷石", kind="restaurant", price_twd=500)
        cost = {"lines": [{"key": "daily", "mid": 900}, {"key": "flight", "mid": 9000},
                          {"key": "baggage", "mid": 1000}], "total": {"mid": 10900}}
        plan = {p["key"]: p for p in self.summary(trip_id, cost)["plan"]}
        self.assertEqual(plan["daily"]["actual"], 1000, "吃、交通、餐廳訂位一起跟 daily 比")
        self.assertEqual(plan["daily"]["delta"], 100)
        self.assertEqual(plan["flight"]["planned"], 10000, "行李費算在機票那一組")
        self.assertNotIn("stay", plan, "兩邊都是 0 的分組不列")


class Splitting(LedgerBase):
    def test_settlement_and_transfers(self):
        trip_id = self.make_trip(["A", "B", "C"])
        trip_expenses.add(trip_id, title="晚餐", amount=3000, category="food", paid_by="A")
        trip_expenses.add(trip_id, title="計程車", amount=600, category="transport",
                          paid_by="B", split=["A", "B"])
        trip_expenses.add(trip_id, title="沒記誰付", amount=999, category="other")
        s = self.summary(trip_id)["settlement"]
        bal = {b["name"]: b["net"] for b in s["balances"]}
        # A 付 3000、分攤 1000 + 300 → +1700；B 付 600、分攤 1000 + 300 → -700；C -1000
        self.assertEqual(bal, {"A": 1700, "B": -700, "C": -1000})
        self.assertEqual(s["skipped"], 1, "沒記付款人的那筆不進分帳，但要講出來")
        self.assertEqual(sum(t["amount"] for t in s["transfers"]), 1700)
        self.assertTrue(all(t["to"] == "A" for t in s["transfers"]))

    def test_one_traveler_has_no_settlement(self):
        trip_id = self.make_trip(["只有我"])
        self.assertIsNone(self.summary(trip_id)["settlement"])

    def test_cannot_drop_a_traveler_who_has_rows(self):
        trip_id = self.make_trip(["A", "B"])
        trip_expenses.add(trip_id, title="x", amount=100, paid_by="B")
        self.assertIn("error", trip_expenses.set_travelers(trip_id, ["A"]))
        self.assertEqual(trip_expenses.set_travelers(trip_id, ["A", "B", " B ", "C"])["travelers"],
                         ["A", "B", "C"], "去空白、去重")


class Lifecycle(LedgerBase):
    def test_deleting_the_trip_removes_the_ledger(self):
        trip = trips.create("TPE", "KIX", "2027-01-15", "2027-01-20")
        trip_expenses.add(trip["id"], title="x", amount=1)
        trips.delete(trip["id"])
        self.assertEqual(trip_expenses.expenses(trip["id"]), [])

    def test_dashboard_carries_the_ledger(self):
        trip_id = self.make_trip(["A", "B"])
        trip_expenses.add(trip_id, title="x", amount=100, spent_on="2027-01-16")
        dash = trips.dashboard(trip_id)
        self.assertEqual(dash["ledger"]["spent_twd"], 100)
        self.assertEqual(dash["trip"]["travelers"], ["A", "B"])
        self.assertEqual(dash["ledger"]["by_day"], [{"date": "2027-01-16", "twd": 100}])


if __name__ == "__main__":
    unittest.main()
