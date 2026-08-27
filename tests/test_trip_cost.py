"""整趟成本：觀測值與估算值不能混在一起，而且改過的值不能飄回估算。

這個模組唯一會造成實際損失的錯誤不是算錯總額，是**讓使用者分不出哪一段是硬的**。
機票 NT$9,588 是有人報過的價；「一天吃三餐大概多少」不是。兩者相加成一個看起來
一樣可信的數字，就是把一個預算工具變成一個會被打臉的猜測。

所以測的是分界線，不是算術。
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import costs  # noqa: E402
import trip_cost  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402


class Provenance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-cost-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def _estimate(self, **kwargs):
        params = dict(origin="TPE", destination="NRT", depart="2027-01-15",
                      return_date="2027-01-19", adults=2, rooms=1, flight_twd=9000)
        params.update(kwargs)
        return trip_cost.estimate(**params)

    def test_flight_is_observed_and_daily_spend_is_not(self):
        result = self._estimate()
        by_key = {line["key"]: line for line in result["lines"]}
        self.assertEqual(by_key["flight"]["basis"], trip_cost.OBSERVED)
        self.assertEqual(by_key["daily"]["basis"], trip_cost.ESTIMATED)
        self.assertEqual(by_key["stay"]["basis"], trip_cost.ESTIMATED,
                         "沒有真實房價時，住宿必須標成估算")

    def test_observed_total_excludes_estimates(self):
        result = self._estimate()
        self.assertEqual(result["observed_twd"], 9000 * 2,
                         "只有機票是觀測到的，已確定金額就只能是那一筆")
        self.assertGreater(result["total"]["high"], result["total"]["low"],
                           "有估算成分的總額必須是區間，不是一個數字")

    def test_estimated_lines_widen_the_band(self):
        """confidence 低的城市要畫得更寬 —— 那是它唯一能誠實表達的方式。"""
        high = costs.city_profile("TYO")
        low = costs.city_profile("VTE")
        self.assertEqual(high["confidence"], "high")
        self.assertEqual(low["confidence"], "low")
        high_band = costs.daily_band(high)
        low_band = costs.daily_band(low)
        spread = lambda b: (b[1] - b[0]) / ((b[0] + b[1]) / 2)
        self.assertGreater(spread(low_band), spread(high_band),
                           "資料較差的城市，區間應該更寬而不是一樣窄")

    def test_override_pins_a_line_and_never_drifts_back(self):
        result = self._estimate(overrides={"stay": 12000})
        stay = next(l for l in result["lines"] if l["key"] == "stay")
        self.assertEqual((stay["low"], stay["mid"], stay["high"]), (12000, 12000, 12000))
        self.assertEqual(stay["basis"], trip_cost.OBSERVED)
        self.assertTrue(stay["overridden"])
        self.assertIn(12000, [l["mid"] for l in result["lines"]])

    def test_missing_city_data_says_so_rather_than_guessing(self):
        result = trip_cost.estimate("TPE", "ZZZ", "2027-01-15", "2027-01-19",
                                    flight_twd=9000)
        self.assertFalse(result["has_city_data"])
        self.assertIn("還沒有當地花費資料", result["summary"])

    def test_lcc_baggage_is_added_to_the_comparison(self):
        """廉航「便宜」的那一段，多半是行李費還沒算進來。"""
        lcc = self._estimate(airline="Tigerair Taiwan")
        fsc = self._estimate(airline="EVA Air")
        self.assertIn("baggage", [l["key"] for l in lcc["lines"]])
        self.assertNotIn("baggage", [l["key"] for l in fsc["lines"]])

    def test_visa_fee_is_fixed_not_estimated(self):
        result = trip_cost.estimate("TPE", "SYD", "2027-01-15", "2027-01-22",
                                    adults=2, flight_twd=20000)
        visa = next(l for l in result["lines"] if l["key"] == "visa")
        self.assertEqual(visa["basis"], trip_cost.FIXED)
        self.assertEqual(visa["low"], visa["high"], "規費是確定金額，不該是區間")


class Comparison(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-cmp-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def test_cheaper_flight_can_lose_on_total(self):
        """這是整個功能存在的理由：機票便宜不代表旅行便宜。"""
        tokyo = trip_cost.estimate("TPE", "NRT", "2027-01-15", "2027-01-20",
                                   adults=2, flight_twd=8000)
        fukuoka = trip_cost.estimate("TPE", "FUK", "2027-01-15", "2027-01-20",
                                     adults=2, flight_twd=9500)
        self.assertLess(tokyo["lines"][0]["mid"], fukuoka["lines"][0]["mid"],
                        "前提：東京機票比較便宜")
        verdict = trip_cost.compare([tokyo, fukuoka])
        self.assertEqual(verdict["winner"], "FUK",
                         "住宿差距大於機票差距時，總成本應該讓福岡勝出")
        self.assertIn("整體便宜約", verdict["verdict"])
        self.assertIn("差距主要在", verdict["verdict"],
                      "結論要說出差在哪一項，不能只丟一個數字")

    def test_single_option_has_no_verdict(self):
        one = trip_cost.estimate("TPE", "NRT", "2027-01-15", "2027-01-20",
                                 flight_twd=8000)
        self.assertIsNone(trip_cost.compare([one])["verdict"])


if __name__ == "__main__":
    unittest.main()
