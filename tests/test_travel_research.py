"""Tests for travel_research: web blog + YouTube crawling, synthesis, caching,
one-click add to itinerary with homework tips, HTTP endpoints, and chat tool registration.
"""

import base64
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import itinerary  # noqa: E402
import routes_itinerary  # noqa: E402
import tool_registry  # noqa: E402
import travel_research  # noqa: E402
import trips  # noqa: E402
from _dbfixture import TempDatabase  # noqa: E402


def _make_client() -> TestClient:
    app = FastAPI()
    app.include_router(routes_itinerary.router)
    return TestClient(app)


class TravelResearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("fc-travel-research-")
        cls.db.start()
        cls.client = _make_client()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def setUp(self):
        self.trip = trips.create("TPE", "KIX", "2027-05-01", "2027-05-04", name="大阪美食行")

    def test_helpers_timestamps_json_and_html(self):
        self.assertEqual(travel_research.parse_timestamp_seconds("03:25"), 205)
        self.assertEqual(travel_research.parse_timestamp_seconds("1:02:10"), 3730)
        self.assertIsNone(travel_research.parse_timestamp_seconds("invalid"))
        self.assertEqual(
            travel_research.youtube_timestamp_url("https://www.youtube.com/watch?v=abc123", "03:25"),
            "https://www.youtube.com/watch?v=abc123&t=205s",
        )

        # Balanced JSON extraction with nested braces & strings
        html_snippet = '<html><script>var ytInitialData = {"a": "{not_a_brace}", "b": [1, {"c": 2}]};</script></html>'
        parsed = travel_research._extract_balanced_json(html_snippet, "var ytInitialData =")
        self.assertEqual(parsed, {"a": "{not_a_brace}", "b": [1, {"c": 2}]})

        # Bing base64 redirect decode
        target = "https://mimigo.tw/osaka-foods/"
        enc = "a1" + base64.urlsafe_b64encode(target.encode()).decode().rstrip("=")
        bing_url = f"https://www.bing.com/ck/a?!&&u={enc}&ntb=1"
        self.assertEqual(travel_research._decode_bing_redirect(bing_url), target)

        # HTML article text extraction strips nav/script/footer and keeps headings + paragraphs
        article_html = """
        <html><body>
          <nav>導覽列不要</nav>
          <article>
            <h1>2026大阪必吃美食清單</h1>
            <h2>1. 美津の大阪燒</h2>
            <p>道頓堀排隊名店，推薦山藥燒與蔥燒，建議避開用餐尖峰。</p>
          </article>
          <footer>版權所有</footer>
        </body></html>
        """
        extracted = travel_research._extract_article_text_from_html(article_html)
        self.assertIn("## 1. 美津の大阪燒", extracted)
        self.assertIn("推薦山藥燒與蔥燒", extracted)
        self.assertNotIn("導覽列不要", extracted)

        # YouTube chapter extraction
        desc = "行程開始\n00:25 📍【DAY1 早餐】木津市場海鮮丼\n04:10 📍美津の大阪燒\n"
        chapters = travel_research._extract_yt_chapters(desc)
        self.assertEqual(len(chapters), 2)
        self.assertEqual(chapters[1]["timestamp"], "04:10")
        self.assertEqual(chapters[1]["seconds"], 250)

        # OSM junk food name filter rejects street / culvert / house-number noise
        from maps import osm as maps_osm
        self.assertFalse(maps_osm.is_valid_food_name("1"))
        self.assertFalse(maps_osm.is_valid_food_name("鳥越明神通り"))
        self.assertFalse(maps_osm.is_valid_food_name("浜町川暗渠"))
        self.assertTrue(maps_osm.is_valid_food_name("銀座 篝 本店"))
        self.assertTrue(maps_osm.is_valid_food_name("MEAT WINERY"))

        # Article image extraction matches heading photo
        img_html = """
        <article>
          <h2>1. 美津の大阪燒</h2>
          <img src="/uploads/mizuno-okonomiyaki.jpg" width="600" alt="美津の大阪燒山藥燒">
          <img src="/assets/logo.png" width="80" alt="site logo">
        </article>
        """
        imgs = travel_research._extract_article_images(img_html, "https://mimigo.tw/osaka-foods/")
        self.assertEqual(len(imgs), 1)
        self.assertEqual(imgs[0]["url"], "https://mimigo.tw/uploads/mizuno-okonomiyaki.jpg")
        self.assertIn("美津の大阪燒", imgs[0]["heading"])

    def test_build_queries(self):
        topic, wq, yq = travel_research._build_queries("大阪", "", area="難波", category="food")
        self.assertIn("大阪", topic)
        self.assertIn("難波", wq)
        self.assertIn("餐廳", wq)
        self.assertIn("vlog", yq)

        # Does not duplicate destination when already present in query
        topic2, wq2, _ = travel_research._build_queries("大阪", "大阪 必吃拉麵", category="food")
        self.assertEqual(wq2.count("大阪"), 1)
        self.assertEqual(topic2, "大阪 必吃拉麵")

    def test_offline_test_mode_guard(self):
        res = travel_research.research_places(trip_id=self.trip["id"], category="food")
        self.assertTrue(res["ok"])
        self.assertEqual(res["spots"], [])
        self.assertEqual(res["web_sources"], [])
        self.assertEqual(res["youtube_sources"], [])
        self.assertTrue(any("FLIGHTCLAW_TEST_MODE" in w for w in res["warnings"]))

    def test_research_pipeline_consensus_cache_and_history(self):
        fake_web = [
            {
                "title": "2026大阪道頓堀必吃15選",
                "url": "https://mimigo.tw/osaka-foods/",
                "domain": "mimigo.tw",
                "snippet": "美津の大阪燒、法善寺橫丁必吃",
                "provider": "duckduckgo",
            }
        ]
        fake_yt = [
            {
                "video_id": "vid12345",
                "title": "大阪自由行3天2夜吃什麼？12間不踩雷美食地圖",
                "channel": "綸 6Journal",
                "views": "觀看次數：74,954次",
                "duration": "15:20",
                "published": "2 個月前",
                "thumbnail": "https://i.ytimg.com/vi/vid12345/hqdefault.jpg",
                "snippet": "實吃推薦",
                "url": "https://www.youtube.com/watch?v=vid12345",
            }
        ]
        fake_yt_detail = {
            **fake_yt[0],
            "description": "00:30 📍美津の大阪燒\n05:10 📍黑門市場鮪魚丼",
            "chapters": [
                {"timestamp": "00:30", "seconds": 30, "label": "📍美津の大阪燒"},
                {"timestamp": "05:10", "seconds": 310, "label": "📍黑門市場鮪魚丼"},
            ],
            "transcript": "",
        }
        fake_llm_output = {
            "overview": "這批攻略與 YT 實吃都一致推薦難波與道頓堀周邊的老字號美食，建議避開正午尖峰。",
            "spots": [
                {
                    "name": "黑門市場",
                    "local_name": "黒門市場",
                    "category": "sight",
                    "area": "日本橋",
                    "summary": "號稱大阪人的廚房，適合早上來逛並吃現烤海鮮。",
                    "highlights": ["現切鮪魚生魚片", "黑門三平海鮮丼"],
                    "tips": ["建議早上 9:30 前到人較少"],
                    "price_hint": "約 ¥1,500–3,000",
                    "tags": ["必逛", "早餐"],
                    "search_query": "大阪 黑門市場",
                    "mentions": [
                        {"ref": "Y1", "quote": "YouTuber 實吃現切鮪魚大讚新鮮", "timestamp": "05:10"},
                    ],
                },
                {
                    "name": "美津の大阪燒",
                    "local_name": "美津の",
                    "category": "food",
                    "area": "道頓堀",
                    "summary": "道頓堀超人氣米其林必比登大阪燒名店。",
                    "highlights": ["100% 山藥燒", "招牌綜合大阪燒"],
                    "tips": ["平日下午離峰去排隊約 20 分鐘", "建議早點抽號碼牌"],
                    "price_hint": "約 ¥1,600",
                    "tags": ["必吃", "排隊名店"],
                    "search_query": "大阪 道頓堀 美津の",
                    "mentions": [
                        {"ref": "W1", "quote": "部落客激推山藥燒口感綿密不膩", "timestamp": None},
                        {"ref": "Y1", "quote": "YT 實吃第一名，外酥內嫩必回訪", "timestamp": "00:30"},
                    ],
                },
                {
                    "name": "幻想不存在的店",
                    "category": "food",
                    "summary": "這筆引用不存在的來源 ref，應被系統濾掉",
                    "highlights": [],
                    "tips": [],
                    "mentions": [{"ref": "W99", "quote": "假的"}],
                },
            ],
        }

        with patch.object(travel_research, "search_web_articles", return_value=fake_web) as m_web, \
             patch.object(travel_research, "fetch_article_content", return_value="## 1. 美津の大阪燒\n超好吃山藥燒"), \
             patch.object(travel_research, "search_youtube_videos", return_value=fake_yt) as m_yt, \
             patch.object(travel_research, "fetch_youtube_detail", return_value=fake_yt_detail), \
             patch.object(travel_research.agent, "complete_json", return_value=fake_llm_output):
            res = travel_research.research_places(
                trip_id=self.trip["id"], query="道頓堀必吃", category="food"
            )

            self.assertTrue(res["ok"])
            self.assertFalse(res["cached"])
            self.assertEqual(res["synthesis_mode"], "llm")
            # Invalid W99 spot filtered out -> 2 valid spots
            self.assertEqual(len(res["spots"]), 2)
            # Cross-source consensus spot ranked first!
            first = res["spots"][0]
            self.assertEqual(first["name"], "美津の大阪燒")
            self.assertEqual(first["mention_count"], 2)
            self.assertTrue(first["cross_source"])
            yt_mention = next(m for m in first["mentions"] if m["source_type"] == "youtube")
            self.assertEqual(yt_mention["url"], "https://www.youtube.com/watch?v=vid12345&t=30s")

            # Second call hits cache without calling search again
            res2 = travel_research.research_places(
                trip_id=self.trip["id"], query="道頓堀必吃", category="food"
            )
            self.assertTrue(res2["cached"])
            self.assertEqual(m_web.call_count, 1)
            self.assertEqual(m_yt.call_count, 1)

            # History endpoint returns saved dossier
            hist = self.client.get(f"/api/trips/{self.trip['id']}/itinerary/research/history")
            self.assertEqual(hist.status_code, 200)
            self.assertEqual(len(hist.json()["history"]), 1)
            self.assertEqual(hist.json()["history"][0]["spot_count"], 2)

    def test_heuristic_fallback_when_llm_fails(self):
        fake_yt = [{
            "video_id": "xyz999",
            "title": "京都美食地圖",
            "channel": "旅人Vlog",
            "views": "10萬",
            "duration": "12:00",
            "published": "1 週前",
            "thumbnail": "",
            "snippet": "",
            "url": "https://www.youtube.com/watch?v=xyz999",
        }]
        fake_yt_detail = {
            **fake_yt[0],
            "description": "01:15 📍豬一拉麵\n05:40 📍中村藤吉宇治本店",
            "chapters": [
                {"timestamp": "01:15", "seconds": 75, "label": "📍豬一拉麵"},
                {"timestamp": "05:40", "seconds": 340, "label": "📍中村藤吉宇治本店"},
            ],
            "transcript": "",
        }
        with patch.object(travel_research, "search_web_articles", return_value=[]), \
             patch.object(travel_research, "search_youtube_videos", return_value=fake_yt), \
             patch.object(travel_research, "fetch_youtube_detail", return_value=fake_yt_detail), \
             patch.object(travel_research.agent, "complete_json", side_effect=RuntimeError("no key")):
            res = travel_research.research_places(
                trip_id=self.trip["id"], query="京都必吃", category="food", refresh=True
            )
        self.assertEqual(res["synthesis_mode"], "heuristic")
        names = [s["name"] for s in res["spots"]]
        self.assertIn("豬一拉麵", names)
        self.assertIn("中村藤吉宇治本店", names)

    def test_add_researched_spot_via_api_preserves_tips_and_sources(self):
        spot = {
            "name": "美津の大阪燒",
            "category": "food",
            "summary": "道頓堀必吃排隊名店。",
            "highlights": ["山藥燒", "綜合大阪燒"],
            "tips": ["建議避開 12:00–13:30 尖峰"],
            "price_hint": "約 ¥1,600",
            "search_query": "大阪 道頓堀 美津の",
            "mentions": [
                {
                    "source_type": "web",
                    "author": "mimigo.tw",
                    "url": "https://mimigo.tw/osaka-foods/",
                    "quote": "山藥燒綿密必點",
                },
                {
                    "source_type": "youtube",
                    "author": "綸 6Journal",
                    "timestamp": "00:30",
                    "url": "https://www.youtube.com/watch?v=vid12345&t=30s",
                    "quote": "實吃第一名",
                },
            ],
        }
        fake_place = {
            "places": [{
                "place_id": "ChIJ_mizuno_test",
                "name": "美津の",
                "address": "大阪市中央區道頓堀1-4-15",
                "lat": 34.6687,
                "lon": 135.5023,
                "place_like": True,
                "hours_json": None,
            }]
        }
        with patch.object(travel_research.maps_client, "configured", return_value=True), \
             patch.object(travel_research.maps_places, "search", return_value=fake_place):
            resp = self.client.post(
                f"/api/trips/{self.trip['id']}/itinerary/research/add",
                json={"spot": spot, "day_index": 1, "meal_slot": "lunch"},
            )
        self.assertEqual(resp.status_code, 201)
        body = resp.json()
        self.assertTrue(body["added"])
        self.assertTrue(body["verified_on_map"])

        plan = itinerary.plan(self.trip["id"])
        day1_items = plan["days"][0]["items"]
        self.assertEqual(len(day1_items), 1)
        item = day1_items[0]
        self.assertEqual(item["name"], "美津の")
        self.assertEqual(item["meal_slot"], "lunch")
        self.assertTrue(item["web_tips"])
        labels = {t["label"] for t in item["web_tips"]}
        self.assertIn("必吃／看點", labels)
        self.assertIn("注意事項", labels)
        self.assertIn("網友推薦", labels)
        self.assertEqual(len(item["web_sources"]), 2)
        self.assertIn("https://www.youtube.com/watch?v=vid12345&t=30s", item["web_sources"])

    def test_chat_tool_registered(self):
        tool_registry.register_wave2_tools()
        names = {s["function"]["name"] for s in tool_registry.TOOL_SCHEMAS}
        self.assertIn("research_travel_spots", names)
        self.assertIn("research_travel_spots", tool_registry.TOOL_IMPLS)
        self.assertTrue(tool_registry.is_read_only("research_travel_spots"))


if __name__ == "__main__":
    unittest.main()
