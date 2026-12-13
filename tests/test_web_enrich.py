"""景點在地資訊補強：快取讀寫、總開關、摘要解析。

不碰真的 SerpApi／crawl4ai／LLM —— `_search_google`／`_fetch_pages` 直接
monkeypatch 掉，跟 `test_itinerary_agent.py` 假 LLM／假 Places 的做法一樣，
守的是「快取生效之後不再花第二次錢」跟「任何一步失敗都回 None,不拋例外」。
"""

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT / "flightclaw", ROOT / "flightclaw" / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import usage  # noqa: E402
import web_enrich  # noqa: E402
from itinerary_models import WebPlaceTip  # noqa: E402
from database import get_session  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402


def fake_llm(system, user, *, operation="itinerary.json"):
    assert operation == "itinerary.web_summary"
    return {"info": [{"label": "最佳時段", "text": "晚上六點後人潮明顯變少"},
                     {"label": "注意事項", "text": "後門那側排隊比正門短"}],
            "used_sources": [1]}


class EnrichItemTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-webenrich-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def setUp(self):
        self._real = (web_enrich.enabled, web_enrich._search_google, web_enrich._fetch_pages)
        self.search_calls = 0
        web_enrich.enabled = lambda: True
        web_enrich._search_google = self._fake_search
        web_enrich._fetch_pages = self._fake_fetch

    def tearDown(self):
        web_enrich.enabled, web_enrich._search_google, web_enrich._fetch_pages = self._real
        with get_session() as session:
            session.query(WebPlaceTip).delete()
            session.commit()

    def _fake_search(self, query, num=5):
        self.search_calls += 1
        return [{"link": "https://example.com/kiyomizu", "title": "清水寺 完整攻略"}]

    async def _fake_fetch(self, urls):
        return {url: "文章內容：晚上六點後人潮明顯變少，後門那側排隊比正門短。"
                for url in urls}

    def test_cache_miss_then_hit(self):
        result = web_enrich.enrich_item(
            "ChIJ_kiyomizu", "清水寺", "京都市東山區", "京都", llm_json=fake_llm)
        self.assertIsNotNone(result)
        self.assertEqual(result["tips"],
                         [{"label": "最佳時段", "text": "晚上六點後人潮明顯變少"},
                          {"label": "注意事項", "text": "後門那側排隊比正門短"}])
        self.assertEqual(result["sources"], ["https://example.com/kiyomizu"])
        self.assertEqual(self.search_calls, 1)

        # 第二次同一個 place_id：不該再打搜尋，直接吃快取。
        again = web_enrich.enrich_item(
            "ChIJ_kiyomizu", "清水寺", "京都市東山區", "京都", llm_json=fake_llm)
        self.assertEqual(again, result)
        self.assertEqual(self.search_calls, 1, "cache hit 不該再搜尋一次")

    def test_disabled_returns_none_without_any_call(self):
        web_enrich.enabled = lambda: False
        result = web_enrich.enrich_item(
            "ChIJ_disabled", "某景點", None, "京都", llm_json=fake_llm)
        self.assertIsNone(result)
        self.assertEqual(self.search_calls, 0)

    def test_no_search_results_returns_none(self):
        web_enrich._search_google = lambda query, num=5: []
        result = web_enrich.enrich_item(
            "ChIJ_empty", "某景點", None, "京都", llm_json=fake_llm)
        self.assertIsNone(result)

    def test_llm_failure_is_soft(self):
        def boom(system, user, *, operation="itinerary.json"):
            raise RuntimeError("模型掛了")
        result = web_enrich.enrich_item(
            "ChIJ_boom", "某景點", None, "京都", llm_json=boom)
        self.assertIsNone(result)


class SummarizeTipsTests(unittest.TestCase):
    def test_filters_to_used_sources_only(self):
        pages = {"https://a.example": "內容 A", "https://b.example": "內容 B"}

        def llm(system, user, *, operation="itinerary.json"):
            return {"info": [{"label": "最佳時段", "text": "只有 A 有用的一句話"}],
                    "used_sources": [1]}

        out = web_enrich._summarize_tips("某景點", None, "京都", pages, llm_json=llm)
        self.assertEqual(out["tips"], [{"label": "最佳時段", "text": "只有 A 有用的一句話"}])
        self.assertEqual(out["sources"], ["https://a.example"])

    def test_no_tips_when_llm_finds_nothing_useful(self):
        pages = {"https://a.example": "跟這個景點無關的內容"}

        def llm(system, user, *, operation="itinerary.json"):
            return {"info": [], "used_sources": []}

        out = web_enrich._summarize_tips("某景點", None, "京都", pages, llm_json=llm)
        self.assertEqual(out["tips"], [])

    def test_rejects_labels_outside_the_fixed_set(self):
        pages = {"https://a.example": "內容 A"}

        def llm(system, user, *, operation="itinerary.json"):
            return {"info": [{"label": "模型自己編的分類", "text": "不該被收下"},
                             {"label": "最佳時段", "text": "這條合法"}],
                    "used_sources": [1]}

        out = web_enrich._summarize_tips("某景點", None, "京都", pages, llm_json=llm)
        self.assertEqual(out["tips"], [{"label": "最佳時段", "text": "這條合法"}])

    def test_same_label_can_repeat_as_many_times_as_the_model_finds_useful(self):
        # 使用者明講：不該用固定條數卡模型，它判斷有幾件必要的事就該給幾條。
        pages = {"https://a.example": "內容 A"}

        def llm(system, user, *, operation="itinerary.json"):
            return {"info": [{"label": "特色看點", "text": "細節一"},
                             {"label": "特色看點", "text": "細節二"},
                             {"label": "特色看點", "text": "細節三"}],
                    "used_sources": [1]}

        out = web_enrich._summarize_tips("某景點", None, "京都", pages, llm_json=llm)
        self.assertEqual(out["tips"], [{"label": "特色看點", "text": "細節一"},
                                       {"label": "特色看點", "text": "細節二"},
                                       {"label": "特色看點", "text": "細節三"}])

    def test_safety_cap_guards_against_a_runaway_response(self):
        # 不設計上的目標條數，但一個失控的回應（幻覺、被誘導）仍然不該把
        # 一整頁的行程畫面塞爆——這條保險絲平常不該被真的碰到。
        pages = {"https://a.example": "內容 A"}

        def llm(system, user, *, operation="itinerary.json"):
            return {"info": [{"label": "特色看點", "text": f"細節 {i}"} for i in range(30)],
                    "used_sources": [1]}

        out = web_enrich._summarize_tips("某景點", None, "京都", pages, llm_json=llm)
        self.assertEqual(len(out["tips"]), web_enrich._MAX_TIPS_TOTAL)


class SearchTravelWebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-websearch-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def setUp(self):
        self._saved = (
            web_enrich._search_tavily,
            web_enrich._search_brave,
            web_enrich._search_google,
            web_enrich._fetch_pages,
            web_enrich.get_json,
            web_enrich._post_json,
        )

    def tearDown(self):
        (
            web_enrich._search_tavily,
            web_enrich._search_brave,
            web_enrich._search_google,
            web_enrich._fetch_pages,
            web_enrich.get_json,
            web_enrich._post_json,
        ) = self._saved
        with get_session() as session:
            session.query(usage.ApiUsage).delete()
            session.commit()

    def test_test_mode_blocks_live_external_requests(self):
        # Even if keys were set in env, FLIGHTCLAW_TEST_MODE=1 must block live HTTP calls.
        called = {"http": 0}
        web_enrich.get_json = lambda *a, **kw: called.__setitem__("http", called["http"] + 1) or {}
        web_enrich._post_json = lambda *a, **kw: called.__setitem__("http", called["http"] + 1) or {}

        old_tavily = os.environ.get("TAVILY_API_KEY")
        old_serp = os.environ.get("SERPAPI_API_KEY")
        try:
            os.environ["TAVILY_API_KEY"] = "tvly-fake"
            os.environ["SERPAPI_API_KEY"] = "serp-fake"
            out = web_enrich.search_travel_web("JR Pass 價格 2026")
        finally:
            if old_tavily is None:
                os.environ.pop("TAVILY_API_KEY", None)
            else:
                os.environ["TAVILY_API_KEY"] = old_tavily
            if old_serp is None:
                os.environ.pop("SERPAPI_API_KEY", None)
            else:
                os.environ["SERPAPI_API_KEY"] = old_serp

        self.assertEqual(called["http"], 0)
        self.assertEqual(out["results"], [])
        self.assertEqual(out["_refs"], [])
        self.assertTrue(out.get("test_mode_blocked"))

    def test_authority_ranking_and_crawl4ai_excerpt_and_strict_refs(self):
        web_enrich._search_tavily = lambda q, num=5: [
            {
                "title": "部落客遊記分享",
                "url": "https://random-blog.example.com/jr-pass",
                "content": "個人心得",
                "published_date": "2026-01-10",
            },
            {
                "title": "Tabelog 名店指南",
                "url": "https://tabelog.com/tokyo/A1301/rst/",
                "content": "評分 3.85",
                "published_date": "2026-03-01",
            },
            {
                "title": "JR East 官方時刻與票價公告",
                "url": "https://www.jreast.co.jp/multi/pass/",
                "content": "",
                "published_date": "2026-05-12",
            },
        ]
        web_enrich._search_brave = lambda q, num=5: []
        web_enrich._search_google = lambda q, num=5: []

        async def fake_fetch(urls):
            return {
                "https://www.jreast.co.jp/multi/pass/": "官方最新公告：成田特快票價與使用區間說明。",
            }

        web_enrich._fetch_pages = fake_fetch

        out = web_enrich.search_travel_web("JR East 成田特快 2026", max_results=3)
        self.assertTrue(out["ok"])
        self.assertEqual(len(out["results"]), 3)
        # Official rail domain must rank first, then Tabelog, then general blog
        self.assertEqual(out["results"][0]["url"], "https://www.jreast.co.jp/multi/pass/")
        self.assertEqual(out["results"][0]["authority_tier"], "official")
        self.assertIn("成田特快票價", out["results"][0]["snippet"])
        self.assertEqual(out["results"][1]["url"], "https://tabelog.com/tokyo/A1301/rst/")
        self.assertEqual(out["results"][1]["authority_tier"], "trusted_guide")
        self.assertEqual(out["results"][2]["authority_tier"], "general")

        # Strict _refs contract
        self.assertEqual(len(out["_refs"]), 3)
        for ref in out["_refs"]:
            self.assertIn("title", ref)
            self.assertIn("url", ref)
            self.assertIn("published_at", ref)
            self.assertIn("source", ref)
        self.assertEqual(out["_refs"][0]["published_at"], "2026-05-12")
        self.assertEqual(out["_refs"][0]["source"], "jreast.co.jp")

    def test_adapters_record_usage_when_pointing_to_local_mock(self):
        # Localhost endpoints are permitted under test mode, verifying usage.record()
        old_tavily_base = web_enrich.TAVILY_BASE
        old_brave_base = web_enrich.BRAVE_BASE
        old_t_key = os.environ.get("TAVILY_API_KEY")
        old_b_key = os.environ.get("BRAVE_API_KEY")
        try:
            web_enrich.TAVILY_BASE = "http://127.0.0.1:9999/tavily"
            web_enrich.BRAVE_BASE = "http://127.0.0.1:9999/brave"
            os.environ["TAVILY_API_KEY"] = "tvly-local"
            os.environ["BRAVE_API_KEY"] = "brave-local"
            web_enrich._post_json = lambda url, body, headers=None: {
                "results": [{"title": "Local Tavily", "url": "https://gotokyo.org/tc/", "content": "ok"}]
            }
            web_enrich.get_json = lambda url, params=None, headers=None: {
                "web": {"results": [{"title": "Local Brave", "url": "https://jal.co.jp/jp/en/", "description": "ok"}]}
            }

            t_rows = web_enrich._search_tavily("tokyo", num=2)
            b_rows = web_enrich._search_brave("jal", num=2)
            self.assertEqual(len(t_rows), 1)
            self.assertEqual(len(b_rows), 1)

            with get_session() as session:
                rows = session.query(usage.ApiUsage).all()
                vendors = {r.vendor for r in rows}
                self.assertIn("tavily", vendors)
                self.assertIn("brave", vendors)
        finally:
            web_enrich.TAVILY_BASE = old_tavily_base
            web_enrich.BRAVE_BASE = old_brave_base
            if old_t_key is None:
                os.environ.pop("TAVILY_API_KEY", None)
            else:
                os.environ["TAVILY_API_KEY"] = old_t_key
            if old_b_key is None:
                os.environ.pop("BRAVE_API_KEY", None)
            else:
                os.environ["BRAVE_API_KEY"] = old_b_key

    def test_tool_specs_exposed_without_mutating_global_registry(self):
        names = [spec["schema"]["function"]["name"] for spec in web_enrich.TOOL_SPECS]
        self.assertEqual(names, ["search_travel_web"])
        self.assertFalse(web_enrich.TOOL_SPECS[0]["mutating"])
        self.assertIs(web_enrich.TOOL_SPECS[0]["impl"], web_enrich.search_travel_web)


if __name__ == "__main__":
    unittest.main()
