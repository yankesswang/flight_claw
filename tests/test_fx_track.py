"""匯率追蹤：分布算得對，而且不會被自己的按鈕污染。

這個功能的全部價值是「現在這個匯率在近一年裡站在哪」，所以能出錯的地方只有三種，
每一種都在下面有對應的測試：

  * 分布被自己灌水 —— 同一天重抓十次就變成十筆觀測，百分位是按出來的
  * 數字算錯 —— 百分位、排名、跟預算金額的換算
  * 該安靜的時候在吵 —— 同一件事天天通知，等於訓練使用者忽略這個頻道

全部離線：沒有任何一個測試會打 Yahoo，抓取一律以假資料替換。
"""

import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fx_track  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402

PAIR = "JPY/TWD"


def _ramp(days: int, start: float, step: float, end_date: date | None = None):
    """一段由高到低（step 為負）或由低到高的日序列，最後一天是 end_date。"""
    end_date = end_date or date(2026, 8, 25)
    return [
        ((end_date - timedelta(days=days - 1 - i)).isoformat(), start + step * i)
        for i in range(days)
    ]


class _Sent:
    """Stand-in for an alert_log row（notify.last_alert 回傳的形狀）。"""

    def __init__(self, tier, price):
        self.tier = tier
        self.price = price


class HistoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-fx-")
        self.db.start()

    def tearDown(self):
        self.db.stop()

    def test_same_day_twice_is_one_row(self):
        """手動按十次刷新不能變成十筆觀測 —— 否則百分位是自己按出來的。"""
        fx_track.upsert_rate(PAIR, "2026-08-25", 0.1980, "yahoo")
        fx_track.upsert_rate(PAIR, "2026-08-25", 0.1975, "yahoo")
        rows = fx_track.series(PAIR)
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["rate"], 0.1975)

    def test_backfill_only_fills_gaps(self):
        """回填不覆寫已經記下的觀測：今天那一列是今天真的抓到的即時價。"""
        fx_track.upsert_rate(PAIR, "2026-08-25", 0.1978, "yahoo")
        stats = fx_track.record_series(
            PAIR, [("2026-08-24", 0.1990), ("2026-08-25", 0.2100)], "yahoo_backfill",
        )
        self.assertEqual(stats, {"created": 1, "updated": 0, "skipped": 1})
        latest = fx_track.latest_point(PAIR)
        self.assertAlmostEqual(latest["rate"], 0.1978)
        self.assertEqual(latest["source"], "yahoo")

    def test_series_window_is_calendar_days(self):
        fx_track.record_series(PAIR, _ramp(40, 0.20, -0.0001), "yahoo_backfill")
        recent = fx_track.series(PAIR, days=10, now=datetime(2026, 8, 25, tzinfo=timezone.utc))
        self.assertTrue(all(row["date"] >= "2026-08-15" for row in recent))
        self.assertLessEqual(len(recent), 11)

    def test_downsample_keeps_the_right_hand_end(self):
        """圖的右端就是「現在」。抽樣把它抽掉的話，整張圖就在說謊。"""
        rows = [{"date": f"d{i}", "rate": i} for i in range(500)]
        sampled = fx_track.downsample(rows, max_points=50)
        self.assertLessEqual(len(sampled), 51)
        self.assertIs(sampled[-1], rows[-1])
        self.assertIs(sampled[0], rows[0])


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-fx-")
        self.db.start()
        self.now = datetime(2026, 8, 25, 12, 0, tzinfo=timezone.utc)

    def tearDown(self):
        self.db.stop()

    def test_percentile_and_rank_agree(self):
        """由高到低的 200 天，今天就是最低 —— 百分位 0.5%、排名第 1。"""
        fx_track.record_series(PAIR, _ramp(200, 0.2200, -0.0001), "yahoo_backfill")
        result = fx_track.analyze(PAIR, now=self.now)
        self.assertEqual(result["rank"], 1)
        self.assertAlmostEqual(result["percentile"], 0.5)
        self.assertEqual(result["cheaper_than_pct"], 99.5)
        self.assertEqual(result["action"], "CHEAP")
        self.assertEqual(result["confidence"], "HIGH")

    def test_expensive_end_of_the_range_says_wait(self):
        fx_track.record_series(PAIR, _ramp(200, 0.1900, +0.0001), "yahoo_backfill")
        result = fx_track.analyze(PAIR, now=self.now)
        self.assertEqual(result["action"], "EXPENSIVE")
        self.assertEqual(result["rank"], 200)

    def test_budget_turns_percent_into_money(self):
        """「比中位數低 1.8%」說服不了人；「省 NT$3,120」可以。"""
        fx_track.record_series(PAIR, _ramp(101, 0.2100, -0.0001), "yahoo_backfill")
        result = fx_track.analyze(PAIR, budget_amount=200000, now=self.now)
        # 中位數 0.2050、現價 0.2000 → 20 萬日圓差 (0.2050-0.2000)*200000 = 1000
        self.assertAlmostEqual(result["stats"]["median"], 0.2050, places=6)
        self.assertEqual(result["budget"]["vs_median"], 1000)
        self.assertEqual(result["budget"]["quote_now"], 40000)
        self.assertEqual(result["budget"]["per_1pct"], 400)
        self.assertIn("省 NT$1,000", result["summary"])

    def test_change_windows_use_the_nearest_earlier_day(self):
        """匯率沒有週末。7 天前沒報價時要取更早的那一筆，而不是回報「沒有」。"""
        fx_track.record_series(PAIR, [
            ("2026-08-10", 0.2000),
            ("2026-08-25", 0.1900),
        ], "yahoo_backfill")
        result = fx_track.analyze(PAIR, now=self.now)
        self.assertEqual(result["changes"]["d7"]["from_date"], "2026-08-10")
        self.assertAlmostEqual(result["changes"]["d7"]["pct"], -5.0)

    def test_target_that_never_happened_is_flagged(self):
        """訂在近一年沒出現過的價位，是「永遠不會通知」的另一種寫法。"""
        fx_track.record_series(PAIR, _ramp(100, 0.2100, -0.0001), "yahoo_backfill")
        result = fx_track.analyze(PAIR, target_rate=0.1500, now=self.now)
        self.assertFalse(result["target"]["hit"])
        self.assertFalse(result["target"]["seen_in_window"])

    def test_stale_history_says_so(self):
        fx_track.upsert_rate(PAIR, "2026-08-01", 0.1980, "yahoo")
        result = fx_track.analyze(PAIR, now=self.now)
        self.assertTrue(result["stale"])
        self.assertEqual(result["age_days"], 24)
        self.assertIn("沒更新", result["summary"])

    def test_no_history_does_not_pretend(self):
        result = fx_track.analyze(PAIR, now=self.now)
        self.assertEqual(result["action"], "UNKNOWN")
        self.assertEqual(result["samples"], 0)
        self.assertIsNone(result["current"])

    def test_thin_history_reports_low_confidence(self):
        fx_track.record_series(PAIR, _ramp(9, 0.2000, -0.0001), "yahoo_backfill")
        result = fx_track.analyze(PAIR, now=self.now)
        self.assertEqual(result["confidence"], "LOW")
        self.assertIn("還不夠下結論", result["verdict_note"])


class TrackedListTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-fx-")
        self.db.start()

    def tearDown(self):
        self.db.stop()

    def test_migration_seeds_a_usable_starting_set(self):
        """空白的匯率頁答不了任何問題，所以預設就有幾組貨幣在追。"""
        pairs = {row["pair"] for row in fx_track.list_tracked()}
        self.assertIn("JPY/TWD", pairs)
        self.assertIn("USD/TWD", pairs)

    def test_add_is_idempotent_and_defaults_the_quote(self):
        first = fx_track.add_tracked("THB", backfill_range=None)
        second = fx_track.add_tracked("THB", backfill_range=None)
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(first["pair"], "THB/TWD")

    def test_same_currency_both_sides_is_rejected(self):
        with self.assertRaises(ValueError):
            fx_track.add_tracked("TWD", "TWD", backfill_range=None)

    def test_zero_means_off_not_zero(self):
        """target_rate=0 會讓「低於目標價」永遠不成立，看起來就像壞掉。"""
        fx_track.add_tracked("THB", backfill_range=None)
        updated = fx_track.update_tracked("THB/TWD", target_rate=0.9, on_drop_pct=1.5)
        self.assertEqual(updated["target_rate"], 0.9)
        cleared = fx_track.update_tracked("THB/TWD", target_rate=0, on_drop_pct=0)
        self.assertIsNone(cleared["target_rate"])
        self.assertIsNone(cleared["on_drop_pct"])

    def test_remove_keeps_history_by_default(self):
        """移除的是追蹤，不是這組貨幣曾經發生過的事。"""
        fx_track.add_tracked("THB", backfill_range=None)
        fx_track.upsert_rate("THB/TWD", "2026-08-25", 0.9, "yahoo")
        fx_track.remove_tracked("THB/TWD")
        self.assertIsNone(fx_track.get_tracked("THB/TWD"))
        self.assertEqual(fx_track.sample_count("THB/TWD"), 1)

        fx_track.add_tracked("THB", backfill_range=None)
        fx_track.remove_tracked("THB/TWD", drop_history=True)
        self.assertEqual(fx_track.sample_count("THB/TWD"), 0)

    def test_pair_parsing_accepts_the_url_form(self):
        self.assertEqual(fx_track.parse_pair("jpy-twd"), ("JPY", "TWD"))
        with self.assertRaises(ValueError):
            fx_track.parse_pair("JPY")


class CaptureTests(unittest.TestCase):
    """抓取一律離線：沒有任何測試會真的打 Yahoo。"""

    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-fx-")
        self.db.start()
        self._yahoo = fx_track.fetch_yahoo_series
        self._rates = fx_track.fx.rates

    def tearDown(self):
        fx_track.fetch_yahoo_series = self._yahoo
        fx_track.fx.rates = self._rates
        self.db.stop()

    def test_capture_writes_todays_row_from_yahoo(self):
        fx_track.fetch_yahoo_series = lambda base, quote, range_: {
            "symbol": "JPYTWD=X", "points": [("2026-08-24", 0.1990)],
            "latest": 0.1978, "latest_date": "2026-08-25",
        }
        result = fx_track.capture(PAIR)
        self.assertEqual(result["source"], "yahoo")
        self.assertAlmostEqual(fx_track.latest_point(PAIR)["rate"], 0.1978)
        # 順手補回來的那一天也在，且不是今天那一列
        self.assertEqual(fx_track.sample_count(PAIR), 2)

    def test_cross_rate_takes_over_when_yahoo_fails(self):
        """冷門貨幣對抓不到時，給得出當下的數字，但必須標記成不同的成色。"""
        def boom(*_args, **_kwargs):
            raise OSError("offline")

        fx_track.fetch_yahoo_series = boom
        fx_track.fx.rates = lambda: {"JPY": 0.2, "TWD": 1.0}
        result = fx_track.capture(PAIR, now=datetime(2026, 8, 25, tzinfo=timezone.utc))
        self.assertTrue(result["ok"])
        self.assertEqual(result["source"], "cross")
        self.assertEqual(result["fallback_reason"], "offline")
        self.assertEqual(fx_track.latest_point(PAIR)["source"], "cross")

    def test_capture_reports_failure_rather_than_inventing(self):
        def boom(*_args, **_kwargs):
            raise OSError("offline")

        fx_track.fetch_yahoo_series = boom
        fx_track.fx.rates = lambda: {}
        result = fx_track.capture("XYZ/TWD")
        self.assertFalse(result["ok"])
        self.assertEqual(fx_track.sample_count("XYZ/TWD"), 0)

    def test_yahoo_dates_come_from_the_exchange_not_the_host(self):
        """用本機時區解讀 Yahoo 的時間戳，在台北會整段推後一天。"""
        payload = {
            "chart": {"result": [{
                "meta": {"gmtoffset": 3600, "regularMarketPrice": 0.1978,
                         "regularMarketTime": 1787677652},
                # 1787616000 = 2026-08-25 00:00 UTC；+1h 之後仍是 08-25
                "timestamp": [1787616000],
                "indicators": {"quote": [{"close": [0.1975]}]},
            }]}
        }
        real_http = fx_track._http_json
        fx_track._http_json = lambda url, timeout=12: payload
        try:
            series = fx_track.fetch_yahoo_series("JPY", "TWD", "5d")
        finally:
            fx_track._http_json = real_http
        self.assertEqual(series["points"][0][0], "2026-08-25")
        self.assertAlmostEqual(series["latest"], 0.1978)


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-fx-")
        self.db.start()
        self.now = datetime(2026, 8, 25, tzinfo=timezone.utc)
        fx_track.record_series(PAIR, _ramp(200, 0.2200, -0.0001), "yahoo_backfill")
        self.analysis = fx_track.analyze(PAIR, now=self.now)
        self.tracked = {
            "pair": PAIR, "base": "JPY", "quote": "TWD",
            "target_rate": 0.2100, "on_target": True, "on_cheap_pct": 10.0,
            "on_new_low": False, "on_drop_pct": None, "max_per_day": 1,
            "paused": False, "budget_amount": None,
        }

    def tearDown(self):
        self.db.stop()

    def test_target_hit_fires_and_says_why(self):
        decision = fx_track.evaluate(self.tracked, self.analysis, sent_today=0, last_sent=None)
        self.assertTrue(decision.fire)
        self.assertEqual(decision.tier, fx_track.TIER_TARGET)
        self.assertIn("目標", decision.reason)

    def test_cheap_band_fires_without_a_target(self):
        tracked = {**self.tracked, "target_rate": None}
        decision = fx_track.evaluate(tracked, self.analysis, sent_today=0, last_sent=None)
        self.assertTrue(decision.fire)
        self.assertEqual(decision.tier, fx_track.TIER_CHEAP)

    def test_thin_history_does_not_fire_the_band(self):
        """十筆資料算出來的「近一年最低 10%」是巧合，不是訊號。"""
        self.db.stop()
        self.db = TempDatabase(prefix="flightclaw-fx-")
        self.db.start()
        fx_track.record_series(PAIR, _ramp(8, 0.2100, -0.0001), "yahoo_backfill")
        thin = fx_track.analyze(PAIR, now=self.now)
        tracked = {**self.tracked, "target_rate": None}
        decision = fx_track.evaluate(tracked, thin, sent_today=0, last_sent=None)
        self.assertFalse(decision.fire)

    def test_repeat_without_improvement_stays_quiet(self):
        """連續兩週低於目標價的貨幣天天吵，就是訓練你忽略這個頻道。"""
        previous = _Sent(fx_track.TIER_TARGET, self.analysis["current"])
        decision = fx_track.evaluate(self.tracked, self.analysis, sent_today=0,
                                     last_sent=previous)
        self.assertFalse(decision.fire)
        self.assertIn("不重複", decision.reason)

    def test_a_fresh_low_speaks_up_again(self):
        previous = _Sent(fx_track.TIER_TARGET, self.analysis["current"] + 0.001)
        decision = fx_track.evaluate(self.tracked, self.analysis, sent_today=0,
                                     last_sent=previous)
        self.assertTrue(decision.fire)
        self.assertIn("再低", decision.tag)

    def test_daily_cap_and_pause_are_separate_brakes(self):
        capped = fx_track.evaluate(self.tracked, self.analysis, sent_today=1, last_sent=None)
        self.assertFalse(capped.fire)
        self.assertIn("上限", capped.reason)

        paused = fx_track.evaluate({**self.tracked, "paused": True}, self.analysis,
                                   sent_today=0, last_sent=None)
        self.assertFalse(paused.fire)
        self.assertIn("暫停", paused.reason)

    def test_stale_data_never_triggers_a_notification(self):
        """三週前的匯率不能拿來叫人現在去換錢。"""
        stale = {**self.analysis, "stale": True, "age_days": 21}
        decision = fx_track.evaluate(self.tracked, stale, sent_today=0, last_sent=None)
        self.assertFalse(decision.fire)
        self.assertIn("沒更新", decision.reason)

    def test_drop_threshold_needs_a_previous_rate(self):
        tracked = {**self.tracked, "target_rate": None, "on_cheap_pct": None,
                   "on_drop_pct": 0.5}
        current = self.analysis["current"]
        quiet = fx_track.evaluate(tracked, self.analysis, prev_rate=current * 1.001,
                                  sent_today=0, last_sent=None)
        self.assertFalse(quiet.fire)
        loud = fx_track.evaluate(tracked, self.analysis, prev_rate=current * 1.02,
                                 sent_today=0, last_sent=None)
        self.assertTrue(loud.fire)
        self.assertEqual(loud.tier, fx_track.TIER_DROP)


class ConvertTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-fx-")
        self.db.start()
        self._rates = fx_track.fx.rates
        fx_track.fx.rates = lambda: {"JPY": 0.2, "TWD": 1.0, "USD": 32.0}

    def tearDown(self):
        fx_track.fx.rates = self._rates
        self.db.stop()

    def test_same_currency_is_identity(self):
        result = fx_track.convert(1000, "TWD", "TWD")
        self.assertEqual(result["converted"], 1000)
        self.assertEqual(result["source"], "identity")

    def test_conversion_carries_the_position_not_just_the_number(self):
        """跟換算網站的差別就在這裡：它同時回答「現在換划不划算」。"""
        today_utc = datetime.now(timezone.utc).date()
        fx_track.record_series(
            PAIR, _ramp(120, 0.2100, -0.0001, end_date=today_utc), "yahoo_backfill",
        )
        result = fx_track.convert(200000, "JPY", "TWD")
        self.assertIsNotNone(result["analysis"])
        self.assertEqual(result["analysis"]["rank"], 1)
        self.assertEqual(result["analysis"]["budget"]["amount"], 200000)

    def test_board_skips_the_home_currency(self):
        rows = fx_track.board("TWD")["rows"]
        self.assertTrue(rows)
        self.assertNotIn("TWD", [row["base"] for row in rows])

    def test_board_reuses_the_tracked_rate_instead_of_a_second_number(self):
        """卡片寫 0.1979、下面的表寫 0.2002，看起來不像兩個來源，像算錯了。"""
        now = datetime(2026, 8, 25, tzinfo=timezone.utc)
        fx_track.upsert_rate(PAIR, "2026-08-25", 0.1979, "yahoo")
        rows = {row["base"]: row for row in fx_track.board("TWD", now=now)["rows"]}
        self.assertAlmostEqual(rows["JPY"]["rate"], 0.1979)
        self.assertEqual(rows["JPY"]["source"], "yahoo")
        # 沒有歷史的貨幣仍然給得出數字，但標成 cross，UI 會說明差異。
        self.assertEqual(rows["USD"]["source"], "cross")
        self.assertAlmostEqual(rows["USD"]["rate"], 32.0)

    def test_board_ignores_a_stale_stored_rate(self):
        """三週前的收盤價不比今天的牌價更值得信 —— 過期就退回牌價。"""
        now = datetime(2026, 8, 25, tzinfo=timezone.utc)
        fx_track.upsert_rate(PAIR, "2026-08-01", 0.2500, "yahoo")
        rows = {row["base"]: row for row in fx_track.board("TWD", now=now)["rows"]}
        self.assertEqual(rows["JPY"]["source"], "cross")
        self.assertAlmostEqual(rows["JPY"]["rate"], 0.2)


if __name__ == "__main__":
    unittest.main()
