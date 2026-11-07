"""景點在地資訊補強：快取讀寫、總開關、摘要解析。

不碰真的 SerpApi／crawl4ai／LLM —— `_search_google`／`_fetch_pages` 直接
monkeypatch 掉，跟 `test_itinerary_agent.py` 假 LLM／假 Places 的做法一樣，
守的是「快取生效之後不再花第二次錢」跟「任何一步失敗都回 None,不拋例外」。
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT / "flightclaw", ROOT / "flightclaw" / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
sys.path.insert(0, str(Path(__file__).resolve().parent))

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


if __name__ == "__main__":
    unittest.main()
