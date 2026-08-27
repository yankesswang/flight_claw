"""通知與訂票前檢查：兩個「錯了會直接讓人損失」的地方。

通知這一邊，錯誤的方向是**太多**。一則說不出「為什麼是今天」的提醒，代價不是
煩，是使用者學會忽略這個頻道，然後錯過真正重要的那一則。所以測的是它會不會
閉嘴：持平不算新低、破紀錄破太少不算新聞、同一類一天有上限。

訂票前檢查這一邊，錯誤的方向是**漏掉**。轉機 40 分鐘、經美國轉機沒有 ESTA、
兩張分開的票行李不直掛 —— 這些都寫在訂票頁上，只是分散在七個地方沒人會全部
點開。漏一項的代價是趕不上飛機或票直接作廢。
"""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import preflight  # noqa: E402
import signals  # noqa: E402

from _dbfixture import TempDatabase, make_flight  # noqa: E402


class _Flight:
    """最小的 TrackedFlight 替身 —— flight_signals 只讀這幾個欄位。"""

    def __init__(self, target=None, currency="TWD"):
        self.id = "TPE-NRT-2027-01-15"
        self.origin, self.destination = "TPE", "NRT"
        self.date, self.return_date = "2027-01-15", "2027-01-19"
        self.target_price, self.currency = target, currency


def _series(prices, now=None):
    now = now or datetime.now(timezone.utc)
    return [(now - timedelta(days=len(prices) - i), price)
            for i, price in enumerate(prices)]


RULE = {"on_target": True, "on_new_low": True}


class Quiet(unittest.TestCase):
    """通知該閉嘴的時候。"""

    def test_a_tie_is_not_a_new_low(self):
        """同一個低價連續好幾天是常態；每天為此發一則就是最典型的雜訊。"""
        series = _series([12000, 11000, 10000, 10000, 10000, 10000])
        found = signals.flight_signals(_Flight(), series, RULE,
                                       datetime.now(timezone.utc))
        self.assertEqual([s.kind for s in found], [],
                         "價格持平不是新低，不該通知")

    def test_a_trivial_new_low_is_not_news(self):
        series = _series([12000, 11000, 10000, 10000, 9950])
        found = signals.flight_signals(_Flight(), series, RULE,
                                       datetime.now(timezone.utc))
        self.assertEqual([s.kind for s in found], [],
                         f"只低 NT$50，低於 NT${signals.NEW_LOW_MIN_DROP} 門檻，不該通知")

    def test_a_real_new_low_does_fire_with_a_reason(self):
        series = _series([12000, 11000, 10000, 10000, 8500])
        found = signals.flight_signals(_Flight(), series, RULE,
                                       datetime.now(timezone.utc))
        kinds = [s.kind for s in found]
        self.assertIn(signals.NEW_LOW_30D, kinds)
        low = next(s for s in found if s.kind == signals.NEW_LOW_30D)
        self.assertIn("1,500", low.why_now, "要說出比先前低點少了多少")

    def test_every_signal_states_why_now(self):
        """這是這個模組唯一的規則，所以它值得一個測試。"""
        series = _series([12000, 11000, 10000, 10000, 8500])
        found = signals.flight_signals(_Flight(target=9000), series, RULE,
                                       datetime.now(timezone.utc))
        self.assertTrue(found)
        for signal in found:
            self.assertTrue(signal.why_now and signal.why_now.strip(),
                            f"{signal.kind} 沒有說「為什麼現在通知」")
            self.assertIn("為什麼現在通知", signal.as_text())

    def test_three_rises_in_a_row_is_a_trend(self):
        series = _series([8000, 8200, 8600, 9100])
        found = signals.flight_signals(_Flight(), series, RULE,
                                       datetime.now(timezone.utc))
        self.assertIn(signals.RISING, [s.kind for s in found])
        rising = next(s for s in found if s.kind == signals.RISING)
        self.assertIn("1,100", rising.why_now)

    def test_two_rises_is_still_noise(self):
        series = _series([8000, 8200, 8600])
        found = signals.flight_signals(_Flight(), series, RULE,
                                       datetime.now(timezone.utc))
        self.assertNotIn(signals.RISING, [s.kind for s in found])

    def test_target_outranks_new_low(self):
        series = _series([12000, 11000, 10000, 10000, 8500])
        found = signals.flight_signals(_Flight(target=9000), series, RULE,
                                       datetime.now(timezone.utc))
        found.sort(key=lambda s: -signals.RANK[s.kind])
        self.assertEqual(found[0].kind, signals.TARGET,
                         "達到你自己設的價，永遠比「近期最低」重要")


class Caps(unittest.TestCase):
    def test_per_kind_cap_trims_a_flood(self):
        """一次成功的全年掃描會同時讓二十條航線刷新低點。"""
        self.assertLessEqual(signals.PER_KIND_CAP[signals.NEW_LOW_30D], 5)
        for kind, cap in signals.PER_KIND_CAP.items():
            self.assertGreater(cap, 0, f"{kind} 的上限不能是 0，那等於關掉它")


class Preflight(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-pf-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def _keys(self, result):
        return {item["key"] for item in result["items"]}

    def test_dangerous_connection_is_a_warning(self):
        legs = [
            {"airline": "Cathay Pacific", "from": "TPE", "to": "HKG", "dep": "19:40", "arr": "21:45"},
            {"airline": "Cathay Pacific", "from": "HKG", "to": "SGN", "dep": "22:20", "arr": "00:05"},
        ]
        result = preflight.check("TPE", "SGN", "2027-01-15", "2027-01-20", legs=legs)
        tight = next(i for i in result["items"] if i["key"] == "tight_connection")
        self.assertEqual(tight["level"], preflight.WARN, "35 分鐘轉機必須是紅字")

    def test_separate_airlines_flag_self_transfer(self):
        legs = [
            {"airline": "Tigerair Taiwan", "from": "TPE", "to": "HKG", "dep": "09:00", "arr": "11:00"},
            {"airline": "VietJet Air", "from": "HKG", "to": "SGN", "dep": "12:00", "arr": "14:00"},
        ]
        result = preflight.check("TPE", "SGN", "2027-01-15", legs=legs)
        self.assertIn("self_transfer", self._keys(result))

    def test_cross_airport_transfer_is_flagged(self):
        legs = [
            {"airline": "Ryanair", "from": "TPE", "to": "STN", "dep": "09:00", "arr": "17:00"},
            {"airline": "Ryanair", "from": "LGW", "to": "DUB", "dep": "21:00", "arr": "22:30"},
        ]
        result = preflight.check("TPE", "DUB", "2027-01-15", legs=legs)
        self.assertIn("cross_airport", self._keys(result))

    def test_us_transit_requires_esta(self):
        """沒有 ESTA 的人在桃園就會被拒絕登機 —— 清單上最貴的一個錯誤。"""
        legs = [
            {"airline": "United Airlines", "from": "TPE", "to": "SFO", "dep": "18:00", "arr": "13:00"},
            {"airline": "United Airlines", "from": "SFO", "to": "YVR", "dep": "16:00", "arr": "18:30"},
        ]
        result = preflight.check("TPE", "YVR", "2027-01-15", legs=legs)
        transit = next(i for i in result["items"] if i["key"] == "transit_visa")
        self.assertEqual(transit["level"], preflight.WARN)
        self.assertIn("ESTA", transit["title"])

    def test_lcc_without_checked_bag_is_a_caution(self):
        result = preflight.check("TPE", "NRT", "2027-01-15", "2027-01-19",
                                 airline="Peach Aviation", adults=2)
        bag = next(i for i in result["items"] if i["key"] == "baggage")
        self.assertEqual(bag["level"], preflight.CAUTION)
        self.assertIn("不含托運", bag["title"])

    def test_overstaying_visa_free_days_is_a_warning(self):
        """免簽 14 天卻待 20 天，是在櫃檯才會發現的錯誤。"""
        result = preflight.check("TPE", "MNL", "2027-01-01", "2027-01-21")
        self.assertIn("overstay", self._keys(result))

    def test_leg_price_basis_is_declared(self):
        result = preflight.check("TPE", "NRT", "2027-01-15", "2027-01-19",
                                 price_basis="legs")
        basis = next(i for i in result["items"] if i["key"] == "price_basis")
        self.assertIn("兩張單程票", basis["title"])

    def test_clean_itinerary_says_so(self):
        result = preflight.check("TPE", "NRT", "2027-01-15", "2027-01-19",
                                 airline="EVA Air", price_basis="observed")
        self.assertEqual(result["counts"][preflight.WARN], 0)
        self.assertEqual(result["verdict"]["tone"], "ok")

    def test_items_are_sorted_most_serious_first(self):
        legs = [
            {"airline": "Jetstar", "from": "TPE", "to": "NRT", "dep": "01:30", "arr": "06:00"},
            {"airline": "Peach Aviation", "from": "NRT", "to": "CTS", "dep": "06:40", "arr": "08:20"},
        ]
        result = preflight.check("TPE", "CTS", "2027-01-15", "2027-01-19", legs=legs)
        ranks = [item["rank"] for item in result["items"]]
        self.assertEqual(ranks, sorted(ranks, reverse=True))


if __name__ == "__main__":
    unittest.main()
