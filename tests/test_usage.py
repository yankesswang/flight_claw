"""API 花費帳本 —— 記得對，而且記得是「誰」花的。

這個檔案守的是四件會讓儀表板變成一個好看的謊的事：

  * **歸戶被蓋掉。** AI 助理呼叫住宿搜尋時，那次 SerpApi 必須算在對話頭上。
    如果 `scan.search` 用 `attribute()` 而不是 `default_attribute()`，助理的
    花費會永遠是 0，而畫面上不會有任何異常。
  * **計價基準記錯。** Composio 按「一次工具執行」收費，不是按矩陣裡的 element
    數。拿 element 去乘單價會把行程規劃灌水好幾倍（實測 $11.7 vs $2.1）——
    數字看起來一樣精確，只是錯的。
  * **失敗的呼叫不記帳。** 被限流的那次一樣要付錢，漏掉就等於少報。
  * **記帳把主流程弄死。** 帳本壞掉最多是少一列，絕不能讓查價失敗。

一次真的付費呼叫都不會送出去：vendor 的 transport 全部換成假的。
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import usage  # noqa: E402
# maps.models 要在 TempDatabase 建表之前被 import，create_all 才看得到
# maps_call_log —— 這正是 api.py 那行 `from .maps import models` 在做的事。
from maps import routes as maps_routes  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402


class UsageLedgerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-usage-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def setUp(self):
        from database import get_session
        with get_session() as session:
            session.query(usage.ApiUsage).delete()
            session.commit()

    # ---------- 歸戶 ----------

    def test_actor_comes_from_context(self):
        with usage.attribute("itinerary", "trip-abc"):
            usage.record("composio_maps", "places:searchText")
        rows = usage.summary(30)["by_actor"]
        self.assertEqual([r["actor"] for r in rows], ["itinerary"])
        self.assertEqual(usage.summary(30)["recent"][0]["subject"], "trip-abc")

    def test_no_context_is_unknown_not_a_guess(self):
        usage.record("composio_maps", "places:searchText")
        self.assertEqual(usage.summary(30)["by_actor"][0]["actor"], "unknown")

    def test_inner_attribution_wins(self):
        """巢狀時內層贏：規劃頁裡跑的行程生成算 itinerary，不算 plan。"""
        with usage.attribute("plan"):
            with usage.attribute("itinerary", "trip-1"):
                usage.record("openai", "itinerary.json", model="gpt-4o-mini",
                             input_tokens=1000, output_tokens=100)
        self.assertEqual(usage.summary(30)["by_actor"][0]["actor"], "itinerary")

    def test_default_attribution_never_overwrites_a_real_caller(self):
        """這是整份帳本最容易寫錯的一條。

        `scan.search()` 同時被住宿頁與 AI 助理呼叫。從助理來的那次必須留在
        `chat` 名下 —— 被蓋成 `stay_search` 的話，助理看起來就永遠不花錢。
        """
        with usage.attribute("chat", "session-9"):
            with usage.default_attribute("stay_search", "KIX"):
                usage.record("serpapi", "google_hotels")
        row = usage.summary(30)["recent"][0]
        self.assertEqual(row["actor"], "chat")
        self.assertEqual(row["subject"], "session-9")

    def test_default_attribution_applies_when_nobody_claimed_it(self):
        with usage.default_attribute("stay_search", "KIX"):
            usage.record("serpapi", "google_hotels")
        row = usage.summary(30)["recent"][0]
        self.assertEqual(row["actor"], "stay_search")
        self.assertEqual(row["subject"], "KIX")

    def test_context_is_restored_after_the_block(self):
        with usage.attribute("chat"):
            pass
        self.assertEqual(usage.current_actor(), "unknown")

    # ---------- 計價 ----------

    def test_composio_bills_per_call_not_per_element(self):
        """一次查 25 個 element 跟查 1 個，Composio 的帳單是同一個數字。"""
        one = usage.row_cost("composio_maps", None, 1, 0, 0)
        many = usage.row_cost("composio_maps", None, 25, 0, 0)
        self.assertEqual(one, many)
        self.assertGreater(one, 0)

    def test_llm_cost_uses_tokens(self):
        cost = usage.row_cost("openai", "gpt-4o-mini", 1, 1_000_000, 1_000_000)
        self.assertAlmostEqual(cost, 0.15 + 0.60, places=6)

    def test_unknown_model_costs_zero_and_is_reported_as_a_gap(self):
        """寧可少報，也不要編一個數字 —— 但少報的部分要說出來。"""
        usage.record("openai", "chat.completions", model="some-model-we-do-not-price",
                     input_tokens=5000, output_tokens=500)
        summary = usage.summary(30)
        self.assertEqual(summary["totals"]["usd"], 0.0)
        self.assertEqual([g["vendor"] for g in summary["unpriced"]], ["openai"])

    def test_price_override_recomputes_history(self):
        """改單價會回溯重算：存的是用量，金額是讀取時才算的。"""
        import os
        usage.record("serpapi", "google_hotels")
        before = usage.summary(30)["totals"]["usd"]
        os.environ["FLIGHTCLAW_PRICE_SERPAPI_SEARCH"] = "0.030"
        try:
            after = usage.summary(30)["totals"]["usd"]
        finally:
            del os.environ["FLIGHTCLAW_PRICE_SERPAPI_SEARCH"]
        self.assertAlmostEqual(after, before * 2, places=6)

    # ---------- 匯總 ----------

    def test_failed_calls_are_still_billed_and_counted(self):
        with usage.attribute("stay_scan", "KIX"):
            usage.record("serpapi", "google_hotels", ok=False, error="quota exceeded")
        summary = usage.summary(30)
        self.assertEqual(summary["totals"]["failed"], 1)
        self.assertGreater(summary["totals"]["usd"], 0)

    def test_automated_actors_are_flagged_for_the_ui(self):
        """排程自己跑掉的錢跟你按出來的錢，畫面上必須分得開。"""
        with usage.attribute("stay_scan", "KIX"):
            usage.record("serpapi", "google_hotels")
        with usage.attribute("chat"):
            usage.record("openai", "chat.completions", model="gpt-4o-mini",
                         input_tokens=100, output_tokens=10)
        flags = {a["actor"]: a["automated"] for a in usage.summary(30)["by_actor"]}
        self.assertTrue(flags["stay_scan"])
        self.assertFalse(flags["chat"])

    def test_shares_add_up(self):
        for actor in ("chat", "itinerary", "stay_scan"):
            with usage.attribute(actor):
                usage.record("serpapi", "google_hotels")
        summary = usage.summary(30)
        self.assertAlmostEqual(sum(a["share"] for a in summary["by_actor"]), 1.0, places=2)

    def test_vendor_filter_scopes_every_table_consistently(self):
        """UI 目前只算 LLM 的錢（vendors=openai）。過濾必須在後端做：
        總額、歸戶、每日都從同一批列算，前端自己挑列五張表會加總不起來。"""
        with usage.attribute("chat"):
            usage.record("openai", "chat.completions", model="gpt-4o-mini",
                         input_tokens=1_000_000, output_tokens=0)
        with usage.attribute("stay_scan", "KIX"):
            usage.record("serpapi", "google_hotels")
        scoped = usage.summary(30, vendors=["openai"])
        self.assertEqual([v["vendor"] for v in scoped["by_vendor"]], ["openai"])
        self.assertEqual([a["actor"] for a in scoped["by_actor"]], ["chat"])
        self.assertAlmostEqual(scoped["totals"]["usd"], 0.15, places=6)
        self.assertEqual({r["vendor"] for r in scoped["recent"]}, {"openai"})
        # 沒帶 vendors 時照舊全算 —— 別的呼叫端不受影響。
        self.assertGreater(usage.summary(30)["totals"]["usd"], scoped["totals"]["usd"])

    def test_operations_are_split_within_one_vendor(self):
        """排行程跟聊天都是 OpenAI，但貴的程度差很多 —— 混在一起就白記了。"""
        with usage.attribute("chat"):
            usage.record("openai", "chat.completions", model="gpt-4o-mini",
                         input_tokens=100, output_tokens=10)
        with usage.attribute("itinerary"):
            usage.record("openai", "itinerary.json", model="gpt-4o-mini",
                         input_tokens=9000, output_tokens=900)
        ops = {o["operation"] for o in usage.summary(30)["by_operation"]}
        self.assertEqual(ops, {"chat.completions", "itinerary.json"})

    # ---------- 韌性 ----------

    def test_recording_never_raises(self):
        """帳本壞掉最多少一列，不可以讓查價失敗。"""
        from database import get_session as real_get_session
        usage.get_session = lambda: (_ for _ in ()).throw(RuntimeError("db gone"))
        try:
            usage.record("serpapi", "google_hotels")   # 不可以噴例外
        finally:
            usage.get_session = real_get_session


class VendorInstrumentationTest(unittest.TestCase):
    """vendor client 真的有記帳 —— 而且帳歸在呼叫脈絡上。"""

    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-usage-vendor-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def setUp(self):
        from database import get_session
        with get_session() as session:
            session.query(usage.ApiUsage).delete()
            session.commit()

    def test_maps_call_writes_both_ledgers(self):
        with usage.attribute("itinerary", "trip-7"):
            maps_routes._log("computeRouteMatrix", 12, "trip-7")
        row = usage.summary(30)["recent"][0]
        self.assertEqual(row["vendor"], "composio_maps")
        self.assertEqual(row["actor"], "itinerary")
        self.assertEqual(row["units"], 12)          # element 數留著給人看
        self.assertEqual(row["usd"], usage.unit_price("composio_maps"))  # 但只收一次錢

    def test_serpapi_failure_is_recorded(self):
        from stays import serpapi as serpapi_mod
        provider = serpapi_mod.SerpApiProvider()
        provider._key = lambda: "test-key"
        serpapi_mod.get_json = lambda *a, **k: {"error": "Your account has run out of searches"}
        with usage.attribute("stay_scan", "KIX"):
            with self.assertRaises(Exception):
                provider._fetch("KIX", "2026-10-01", 2, 2, "TWD")
        row = usage.summary(30)["recent"][0]
        self.assertEqual(row["vendor"], "serpapi")
        self.assertEqual(row["actor"], "stay_scan")
        self.assertFalse(row["ok"])

    def test_agent_cost_logging_reaches_the_ledger(self):
        import agent
        agent.model_name = lambda: "gpt-4o-mini"
        with usage.attribute("itinerary", "trip-3"):
            agent._log_cost(1000, 200, 1, operation="itinerary.json")
        row = usage.summary(30)["recent"][0]
        self.assertEqual(row["vendor"], "openai")
        self.assertEqual(row["operation"], "itinerary.json")
        self.assertEqual(row["actor"], "itinerary")
        self.assertEqual(row["input_tokens"], 1000)


if __name__ == "__main__":
    unittest.main()
