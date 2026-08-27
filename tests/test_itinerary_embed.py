"""每天一張 Google 地圖：Embed API 的 iframe ＋ 一個不用 key 的深連結。

這裡守的是**網址的正確性**，因為它壞掉的方式很特別：iframe 照樣長出來、地圖照樣
顯示，只是畫的是別的路線（少一站、終點錯、place id 半套被整個忽略）。
一張畫錯路線的地圖比沒有地圖更糟 —— 它看起來已經確認過了。

四件事：

  * 沒有 key 就沒有 iframe，**但深連結還在**（它不需要 key）
  * 有住宿的話終點要繞回住宿 —— 一天是在回到床上的時候結束的
  * place id 要嘛全給要嘛不給（Maps URLs API 的規則：個數要對應，半套會被忽略）
  * 站太多時砍中間，起點與終點不准動
"""

import os
import sys
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import settings  # noqa: E402
from maps import embed  # noqa: E402

HOTEL = {"name": "飯店", "lat": 35.00, "lon": 135.76, "place_id": "ChIJ_hotel"}
KIYOMIZU = {"name": "清水寺", "lat": 34.9947, "lon": 135.785, "place_id": "ChIJ_kiyo"}
YASAKA = {"name": "八坂神社", "lat": 35.0037, "lon": 135.7786, "place_id": "ChIJ_yasaka"}
NO_ID = {"name": "手打的點", "lat": 35.01, "lon": 135.77}


class WithoutAKey(unittest.TestCase):
    """**沒有 key 也要有地圖。**

    第一版沒有 key 就回 None，畫面顯示「還沒設定 key」加一張自繪示意圖 ——
    而使用者的回覆是「地圖無法正常顯示，住宿那邊可以，去參考」。他是對的：
    `stays.js` 早就在用不需要 key 的 `output=embed`，而且一直是好的。

    一個要先去開 Google Cloud 專案才會出現的功能，對使用者來說跟沒做一樣。
    """

    def setUp(self):
        self._saved = (os.environ.pop("GOOGLE_MAPS_EMBED_KEY", None),
                       os.environ.pop("GOOGLE_MAPS_API_KEY", None))

    def tearDown(self):
        for name, value in zip(("GOOGLE_MAPS_EMBED_KEY", "GOOGLE_MAPS_API_KEY"), self._saved):
            if value is not None:
                os.environ[name] = value

    def test_there_is_still_a_map(self):
        self.assertFalse(embed.configured())
        urls = embed.day_urls([HOTEL, KIYOMIZU, YASAKA], anchor=HOTEL)
        self.assertEqual(urls["source"], "keyless")
        self.assertIn("output=embed", urls["embed"])
        self.assertIn("saddr=", urls["embed"])

    def test_the_whole_day_is_chained_into_one_route(self):
        """`daddr` 用 `+to:` 串起整天，終點繞回住宿。實測六個座標全部保留。"""
        urls = embed.day_urls([HOTEL, KIYOMIZU, YASAKA], anchor=HOTEL)
        # `parse_qs` 會把 `+` 解成空白（表單編碼的規則），所以這裡切 "to:"。
        # 網址裡留 `+` 是刻意的：實測 Google 這條老路徑吃 `+to:`，六個座標全保留。
        daddr = parse_qs(urlparse(urls["embed"]).query)["daddr"][0]
        legs = [x.strip() for x in daddr.split("to:")]
        self.assertEqual(len(legs), 3)
        self.assertTrue(legs[-1].startswith("35.000000"))   # 回飯店

    def test_each_mode_gets_its_own_dirflg(self):
        """keyless 那條路的參數叫 dirflg，值是 r/w/d/b —— 不是模式名。

        前端因此**不准**對網址做字串手術（改 `&mode=`），那只會在官方那條路上
        看起來正常，而在這條路上靜靜地換不了模式。
        """
        urls = embed.day_urls([HOTEL, KIYOMIZU], anchor=HOTEL)
        flags = {m: parse_qs(urlparse(u).query)["dirflg"][0]
                 for m, u in urls["embeds"].items()}
        self.assertEqual(flags, {"walking": "w", "driving": "d", "bicycling": "b"})

    def test_place_ids_never_reach_the_keyless_url(self):
        """這條老路徑不吃 `place_id:` —— 硬塞會被當成地名搜尋，落在不相干的地方。"""
        urls = embed.day_urls([HOTEL, KIYOMIZU, YASAKA], anchor=HOTEL)
        self.assertNotIn("place_id", urls["embed"])
        for url in urls["embeds"].values():
            self.assertNotIn("place_id", url)

    def test_a_single_stop_is_the_same_shape_as_the_stay_page(self):
        urls = embed.day_urls([KIYOMIZU])
        self.assertIn("output=embed", urls["embed"])
        self.assertIn("q=", urls["embed"])
        self.assertTrue(urls["single"])

    def test_the_deep_link_survives_without_a_key(self):
        """出門當天真的會按的是這一個，而它不需要任何 key。"""
        urls = embed.day_urls([HOTEL, KIYOMIZU, YASAKA], anchor=HOTEL)
        self.assertTrue(urls["link"].startswith("https://www.google.com/maps/dir/"))

    def test_transit_is_not_offered_for_a_multi_stop_day(self):
        """**這是使用者回報的那個 bug。**

        `dirflg=r` 配途經點時，Google 只放圖釘、不畫線（Playwright 開真瀏覽器確認過：
        同一組點換成 `dirflg=d` 會畫出完整的一條）。而畫面上什麼都沒說，
        所以症狀是「只會標注第一個地點」，看起來像我們的地圖壞了。
        """
        urls = embed.day_urls([HOTEL, KIYOMIZU, YASAKA], anchor=HOTEL)
        self.assertNotIn("transit", urls["embeds"])
        self.assertEqual(urls["mode"], "driving")

    def test_but_every_leg_can_still_be_checked_for_transit(self):
        """多站畫不出轉乘，一段一段可以 —— 而「從清水寺怎麼到金閣寺」本來就是
        一段一段問的問題。連結免費、不需要 key。"""
        urls = embed.day_urls([HOTEL, KIYOMIZU, YASAKA], anchor=HOTEL)
        legs = urls["transit_legs"]
        self.assertEqual(len(legs), 3)          # 飯店→清水寺→八坂→飯店
        self.assertEqual(legs[0]["from"], "飯店")
        self.assertEqual(legs[-1]["to"], "飯店")
        for leg in legs:
            self.assertIn("travelmode=transit", leg["url"])

    def test_the_status_does_not_claim_there_is_no_map(self):
        """**畫面上有東西的時候不准說沒有。** 這句話以前寫的是「沒有 key 所以
        沒有地圖」，而那在改成 keyless 之後就變成了謊話。"""
        status = embed.status()
        self.assertFalse(status["configured"])
        self.assertEqual(status["source"], "keyless")
        self.assertNotIn("沒有地圖", status["note"])
        self.assertIn("不需要 key", status["note"])


class WithAKey(unittest.TestCase):
    def setUp(self):
        self._saved = os.environ.get("GOOGLE_MAPS_EMBED_KEY")
        os.environ["GOOGLE_MAPS_EMBED_KEY"] = "TESTKEY"

    def tearDown(self):
        if self._saved is None:
            os.environ.pop("GOOGLE_MAPS_EMBED_KEY", None)
        else:
            os.environ["GOOGLE_MAPS_EMBED_KEY"] = self._saved

    def query(self, url):
        return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}

    def test_the_day_becomes_one_directions_request(self):
        urls = embed.day_urls([HOTEL, KIYOMIZU, YASAKA], anchor=HOTEL)
        q = self.query(urls["embed"])
        self.assertEqual(q["origin"], "place_id:ChIJ_hotel")
        # 終點繞回住宿 —— 排程也是這樣算的（home_by），地圖少畫那一段就對不起來。
        self.assertEqual(q["destination"], "place_id:ChIJ_hotel")
        self.assertEqual(q["waypoints"], "place_id:ChIJ_kiyo|place_id:ChIJ_yasaka")
        # 多站不給大眾運輸 —— 見 MULTI_STOP_MODES 的註解（實測只有圖釘沒有路線）。
        self.assertEqual(q["mode"], "driving")
        self.assertEqual(q["key"], "TESTKEY")

    def test_without_a_hotel_it_ends_at_the_last_stop(self):
        """沒有住宿就不猜終點 —— 猜錯的終點會畫出一段使用者不會走的路。"""
        q = self.query(embed.day_urls([KIYOMIZU, YASAKA, NO_ID])["embed"])
        self.assertEqual(q["origin"], "place_id:ChIJ_kiyo")
        self.assertEqual(q["destination"], "35.010000,135.770000")
        self.assertEqual(q["waypoints"], "place_id:ChIJ_yasaka")

    def test_a_point_without_a_place_id_falls_back_to_coordinates(self):
        q = self.query(embed.day_urls([HOTEL, NO_ID], anchor=HOTEL)["embed"])
        self.assertEqual(q["waypoints"], "35.010000,135.770000")

    def test_an_unknown_mode_does_not_reach_google(self):
        q = self.query(embed.day_urls([HOTEL, KIYOMIZU], anchor=HOTEL,
                                      mode="teleport")["embed"])
        self.assertEqual(q["mode"], embed.MULTI_STOP_DEFAULT)

    def test_place_ids_in_the_deep_link_are_all_or_nothing(self):
        """Maps URLs API 的規則：place id 走自己的參數，而且個數要跟座標對應。
        半套（一個有一個沒有）會讓整組被忽略，所以有缺就一個都不給。"""
        full = self.query(embed.day_urls([HOTEL, KIYOMIZU, YASAKA], anchor=HOTEL)["link"])
        self.assertEqual(full["waypoint_place_ids"], "ChIJ_kiyo|ChIJ_yasaka")
        partial = self.query(embed.day_urls([HOTEL, KIYOMIZU, NO_ID], anchor=HOTEL)["link"])
        self.assertNotIn("waypoint_place_ids", partial)
        # 座標永遠在，所以連結永遠是可用的。
        self.assertIn("waypoints", partial)

    def test_too_many_stops_trims_the_middle(self):
        stops = [dict(KIYOMIZU, name=f"第{i}站", lat=34.9 + i / 100) for i in range(20)]
        urls = embed.day_urls([HOTEL] + stops, anchor=HOTEL)
        q = self.query(urls["embed"])
        self.assertEqual(len(q["waypoints"].split("|")), embed.MAX_WAYPOINTS)
        self.assertGreater(urls["trimmed"], 0)
        self.assertEqual(q["origin"], "place_id:ChIJ_hotel")

    def test_a_key_switches_to_the_official_api(self):
        urls = embed.day_urls([HOTEL, KIYOMIZU], anchor=HOTEL)
        self.assertEqual(urls["source"], "embed_api")
        self.assertIn("/maps/embed/v1/directions", urls["embed"])
        self.assertEqual(set(urls["embeds"]), set(embed.MULTI_STOP_MODES))

    def test_one_stop_becomes_a_place_map_not_nothing(self):
        """一站畫不出路線，但畫得出「這個地方在哪」——而那仍然是使用者要的。

        原本這裡回 None，於是只排了一個點的那幾天整塊地圖無聲消失，
        看起來像功能壞了（實測：那趟京都有 6 天是這樣）。
        """
        urls = embed.day_urls([KIYOMIZU])
        self.assertIn("/maps/embed/v1/place", urls["embed"])
        self.assertIn("q=place_id%3AChIJ_kiyo", urls["embed"])
        # 連結是「看這個地方」，不是「規劃一條從自己到自己的路線」。
        self.assertIn("/maps/search/", urls["link"])
        self.assertTrue(urls["single"])

    def test_a_day_with_nothing_has_no_map(self):
        """空的一天沒有地圖 —— 這個 None 是對的，因為沒有任何地方可以指。"""
        urls = embed.day_urls([])
        self.assertIsNone(urls["embed"])
        self.assertIsNone(urls["link"])

    def test_an_unknown_mode_falls_back_without_a_key_too(self):
        os.environ.pop("GOOGLE_MAPS_EMBED_KEY", None)
        try:
            urls = embed.day_urls([HOTEL, KIYOMIZU], anchor=HOTEL, mode="teleport")
            self.assertIn("dirflg=d", urls["embed"])
        finally:
            os.environ["GOOGLE_MAPS_EMBED_KEY"] = "TESTKEY"

    def test_the_note_warns_that_the_two_clocks_differ(self):
        """兩個時鐘不一樣要講，而且不管走哪一條路都要講。"""
        self.assertIn("即時", embed.status()["clocks"])
        self.assertIn("以地圖為準", embed.status()["clocks"])


if __name__ == "__main__":
    unittest.main()
