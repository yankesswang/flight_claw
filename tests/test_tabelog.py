"""食べログ：日本人真正在看的那個分數，以及「這家在賣什麼」。

它是**加分項，不是相依** —— 所以這裡守的第一件事是「壞掉的時候不會拖垮找餐廳」。

其餘守的是抓回來的東西對不對：

  * 排行頁的解析（分數／人數／類別／預算／那句特色）
  * 區域對照：對不上小區要退到大區，而不是硬湊一個 —— 湊錯了會給出一份完全在
    別的地方的名單，而它看起來跟對的一模一樣
  * 名字配對只用來加分：配不上不會讓任何候選消失
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import database  # noqa: E402
import itinerary_models  # noqa: E402
import tabelog  # noqa: E402
import trip_models  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402

_DB = TempDatabase("flightclaw-tabelog-")


def setUpModule():
    # 快取是存在 DB 裡的，所以測試要用自己的那一份 —— 不然開發機上跑過一次真的
    # 抓取之後，測試就會拿到真實資料，然後在別人的機器上失敗。
    _DB.start()


def tearDownModule():
    _DB.stop()

# 真的排行頁的形狀（欄位順序與 class 名照抄，內容縮短）。
LIST_HTML = """
<li class="list-rst js-rst">
  <div class="list-rst__award-badge"><span><i>うどん WEST 百名店 2025 選出店</i></span></div>
  <h3 class="list-rst__rst-name">
    <a class="list-rst__rst-name-target cpy-rst-name"
       href="https://tabelog.com/kyoto/A2601/A260601/26001234/">本格手打うどん 大河</a>
  </h3>
  <div class="list-rst__area-genre cpy-area-genre"> 稲荷駅 480m / うどん、天ぷら </div>
  <div class="list-rst__pr"><p class="list-rst__pr-title cpy-pr-title">
    牛肉ととろろ昆布のうどんが名物。</p></div>
  <p class="c-rating list-rst__rating-total"><span class="c-rating__val list-rst__rating-val">3.73</span></p>
  <p class="list-rst__rvw-count"><em class="list-rst__rvw-count-num cpy-review-count">906</em>人</p>
  <span class="c-rating-v3__time--dinner"></span><span class="c-rating-v3__val">￥2,000～￥2,999</span>
  <span class="c-rating-v3__time--lunch"></span><span class="c-rating-v3__val">￥1,000～￥1,999</span>
</li>
"""


class Parsing(unittest.TestCase):
    def test_a_ranking_row_becomes_every_field_the_card_needs(self):
        row = tabelog._parse_list(LIST_HTML)[0]
        self.assertEqual(row["name"], "本格手打うどん 大河")
        self.assertEqual(row["score"], 3.73)
        self.assertEqual(row["review_count"], 906)
        self.assertEqual(row["genre"], "うどん、天ぷら")
        self.assertEqual(row["station"], "稲荷駅 480m")
        # 「什麼好吃」那一句 —— **食べログ 上寫的**，不是誰生成的。
        self.assertEqual(row["pr"], "牛肉ととろろ昆布のうどんが名物。")
        self.assertEqual(row["budget_dinner"], "￥2,000～￥2,999")
        self.assertEqual(row["budget_lunch"], "￥1,000～￥1,999")
        self.assertEqual(row["budget_min"], 1000)
        self.assertIn("百名店", row["awards"][0])

    def test_a_page_with_nothing_is_not_a_crash(self):
        self.assertEqual(tabelog._parse_list("<html><body>沒有店</body></html>"), [])


class Prefectures(unittest.TestCase):
    def test_it_knows_the_japanese_cities_we_fly_to(self):
        self.assertEqual(tabelog.prefecture_of("京都"), "kyoto")
        self.assertEqual(tabelog.prefecture_of("神戶"), "hyogo")
        self.assertEqual(tabelog.prefecture_of("宇治"), "kyoto")

    def test_somewhere_that_is_not_japan_has_no_tabelog(self):
        """日本以外沒有食べログ —— 那不是錯誤，而且畫面上不該出現空區塊。"""
        self.assertIsNone(tabelog.prefecture_of("Manila"))
        self.assertIsNone(tabelog.prefecture_of("TPE"))
        self.assertIsNone(tabelog.prefecture_of(None))

    def test_a_trip_stored_as_an_airport_code_still_gets_tabelog(self):
        """**實測踩到**：大阪那趟的 `destination` 存的是「KIX」，不是「大阪」——
        於是 prefecture_of 回 None，整趟行程的食べログ 被靜靜跳過，而畫面上
        看起來只是「這一區食べログ 都沒收」。城市名與機場／城市代碼都是既有資料，
        兩種都要認得。"""
        self.assertEqual(tabelog.prefecture_of("KIX"), "osaka")   # 關西機場
        self.assertEqual(tabelog.prefecture_of("ITM"), "osaka")   # 伊丹
        self.assertEqual(tabelog.prefecture_of("OSA"), "osaka")   # 城市代碼
        self.assertEqual(tabelog.prefecture_of("NRT"), "tokyo")
        self.assertEqual(tabelog.prefecture_of("UKB"), "hyogo")   # 神戶

    def test_a_japanese_city_we_have_no_mapping_for_is_not_a_crash(self):
        """鹿兒島查得到城市，但 PREFECTURE 沒收 —— 回 None，不是例外。"""
        self.assertIsNone(tabelog.prefecture_of("KOJ"))


class AreaMatching(unittest.TestCase):
    AREAS = [
        {"code": "A2601", "name": "京都市", "level": 1},
        {"code": "A2601/A260301", "name": "祇園ランチ", "level": 2},
        {"code": "A2601/A260403", "name": "嵐山", "level": 2},
        {"code": "A2601/A260601", "name": "伏見稲荷・伏見桃山", "level": 2},
    ]

    def setUp(self):
        self._real = tabelog.areas
        tabelog.areas = lambda pref: self.AREAS

    def tearDown(self):
        tabelog.areas = self._real

    def test_the_lunch_suffix_is_not_part_of_the_place_name(self):
        """「祇園ランチ」是食べログ 的分頁，不是地名。"""
        self.assertEqual(tabelog.find_area("kyoto", "祇園")["name"], "祇園")

    def test_our_short_name_matches_their_long_one(self):
        self.assertEqual(tabelog.find_area("kyoto", "伏見")["name"], "伏見稲荷・伏見桃山")

    def test_no_sub_area_falls_back_to_the_city_not_to_a_guess(self):
        """對不上就退到大區。硬湊一個會給出一份完全在別的地方的名單 ——
        而那份名單看起來跟對的一模一樣。"""
        area = tabelog.find_area("kyoto", "洛中")
        self.assertEqual(area["name"], "京都市")
        self.assertEqual(area["level"], 1)


class Enriching(unittest.TestCase):
    def setUp(self):
        self._areas, self._top = tabelog.areas, tabelog.top_rated
        tabelog.areas = lambda pref: [
            {"code": "A2601/A260601", "name": "伏見稲荷・伏見桃山", "level": 2}]
        tabelog.top_rated = lambda pref, code, **kw: tabelog._parse_list(LIST_HTML)

    def tearDown(self):
        tabelog.areas, tabelog.top_rated = self._areas, self._top

    def test_a_matching_name_gets_the_score_and_the_specialty(self):
        candidates = [{"name": "本格手打うどん 大河"}, {"name": "他のお店"}]
        marks = tabelog.enrich(candidates, "kyoto", "伏見")
        self.assertEqual(marks["matched"], 1)
        self.assertEqual(candidates[0]["tabelog"]["score"], 3.73)
        self.assertNotIn("tabelog", candidates[1])

    def test_a_branch_suffix_does_not_break_the_match(self):
        candidates = [{"name": "本格手打うどん 大河 本店"}]
        tabelog.enrich(candidates, "kyoto", "伏見")
        self.assertIn("tabelog", candidates[0])

    def test_nothing_matched_still_returns_the_ranking(self):
        """配不上是常態（Google 給羅馬拼音、食べログ 是日文）。
        那時候榜單本身就是答案：「這一區高分的是這幾家」。"""
        candidates = [{"name": "Unagi Yondaime Kikukawa"}]
        marks = tabelog.enrich(candidates, "kyoto", "伏見")
        self.assertEqual(marks["matched"], 0)
        self.assertTrue(marks["top"])
        self.assertNotIn("tabelog", candidates[0])

    def test_outside_japan_it_does_nothing_at_all(self):
        candidates = [{"name": "Jollibee"}]
        marks = tabelog.enrich(candidates, None, "Intramuros")
        self.assertEqual(marks, {"matched": 0, "area": None, "top": []})
        self.assertNotIn("tabelog", candidates[0])


# 真的詳情頁的形狀（店舗情報表＋ピックアップ口コミ，class 名照抄，內容縮短）。
DETAIL_HTML = """
<table class="c-table rstinfo-table__table">
<tr><th>予約可否</th><td>予約不可<br>予約はできません</td></tr>
<tr><th>営業時間</th><td><p>月・水・木・金・土・日 11:00 - 14:00 火 定休日</p>
  <p>営業時間・定休日は変更となる場合がございますので、ご来店前に店舗にご確認ください。</p></td></tr>
<tr><th>支払い方法</th><td>カード不可<br>電子マネー不可<br>QRコード決済不可</td></tr>
<tr><th>席数</th><td>15席<br>（カウンター６席）</td></tr>
<tr><th>備考</th><td>臨時休業はSNSでお知らせします</td></tr>
<tr><th>初投稿者</th><td>ふるはうす</td></tr>
</table>
<span>食べログ うどん WEST 百名店 2024 選出店</span>
<span>食べログ うどん WEST 百名店 2024 選出店</span>
<span>食べログ うどん WEST 百名店 2022 選出店</span>
<div class="rstdtl-rvw rstdtl-rvw--pickup js-rstdtl-rvw">
  <h4 class="rstdtl-rvw__title">
    <a class="rstdtl-rvw__title-target" href="/kyoto/A2601/A260601/26020260/dtlrvwlst/B1/">素材の甘さが際立つ「野菜天盛りセット」</a>
  </h4>
  <div class="rstdtl-rvw__rvw">
    <p class="rstdtl-rvw__comment">
      もっちりとした麺にとろりとした温玉がよく絡み、満足感のある一杯。
      <a class="rstdtl-rvw__rvw-more" href="/x">詳細を見る</a>
    </p>
  </div>
  <p class="rstdtl-rvw__dtl-date">2026/01&nbsp;訪問</p>
</div>
"""


class TheDetailPageAnswersWhatAndWhatToWatchFor(unittest.TestCase):
    """使用者的原話：「不只要餐廳名字，還要知道什麼好吃、注意事項」。

    詳情頁一次 GET 就有兩個答案：口コミ 的標題點名招牌菜（什麼好吃），
    店舗情報表寫著予約可否／付款／定休日（注意事項）。守的是解析對不對，
    以及**每一條注意事項都對得回頁面上的某一列** —— 不是我們的評語。
    """

    def parsed(self):
        return tabelog._parse_detail(DETAIL_HTML, "https://tabelog.com/x/")

    def test_the_info_table_becomes_the_fields_the_card_needs(self):
        d = self.parsed()
        self.assertEqual(d["reserve"], "予約不可 / 予約はできません")
        self.assertIn("11:00 - 14:00", d["hours"])
        # 頁尾的免責句不是這家店的資訊，不要帶回來。
        self.assertNotIn("変更となる場合", d["hours"])
        self.assertIn("15席", d["seats"])
        # 沒列在 _DETAIL_FIELDS 的列（初投稿者）不要撿。
        self.assertNotIn("初投稿者", str(d))

    def test_the_closed_day_is_dug_out_of_the_hours_row(self):
        self.assertEqual(self.parsed()["closed"], "火曜日")

    def test_cautions_are_traceable_to_the_table(self):
        d = self.parsed()
        self.assertEqual(d["cautions"], ["予約不可", "現金のみ", "定休日：火曜日"])

    def test_awards_are_deduped(self):
        self.assertEqual(self.parsed()["awards"],
                         ["うどん WEST 百名店 2024 選出店", "うどん WEST 百名店 2022 選出店"])

    def test_the_review_title_names_the_dish(self):
        review = self.parsed()["reviews"][0]
        self.assertIn("野菜天盛りセット", review["title"])
        self.assertIn("もっちりとした麺", review["excerpt"])
        self.assertEqual(review["visited"], "2026/01")
        self.assertTrue(review["url"].startswith("https://tabelog.com/"))

    def test_it_only_fetches_tabelog(self):
        """detail 不是通用抓網頁代理 —— 別的網域直接回 None，連 GET 都不發。"""
        self.assertIsNone(tabelog.detail("https://evil.example.com/x"))
        self.assertIsNone(tabelog.detail("http://tabelog.com/kyoto/"))  # 非 https

    def test_a_dead_detail_page_is_none_not_an_exception(self):
        real = tabelog._get
        tabelog._get = lambda path: None
        try:
            self.assertIsNone(tabelog.detail("https://tabelog.com/kyoto/A2601/x/"))
        finally:
            tabelog._get = real


# 菜單頁與コース頁的形狀（class 名照抄真頁面）。
MENU_HTML = """
<p class="rstdtl-menu-lst__menu-title">大河盛ぶっかけ</p>
  <p class="rstdtl-menu-lst__price">1,530円</p>
<p class="rstdtl-menu-lst__menu-title">肝焼き</p>
  <p class="rstdtl-menu-lst__price">800円</p>
"""
COURSE_HTML = """
<span class="rstdtl-course-list__course-title-text">【ディナー】おまかせディナーコース ８０００円</span>
<p class="rstdtl-course-list__desc">前菜３種とオードブル、メインの黒毛和牛ステーキ</p>
<p class="rstdtl-course-list__price">(税込)</p>
"""
# 首頁導覽：料理有 2 筆、コース 1 筆、ランチ 0 筆 —— 只有前兩頁該被抓。
NAV_HTML = """
<span class="g">コース<span class="c">(<em>1</em>)</span></span>
<span class="g">料理<span class="c">(<em>2</em>)</span></span>
<span class="g">ドリンク<span class="c">(<em>3</em>)</span></span>
<span class="g">ランチ<span class="c">(<em>0</em>)</span></span>
"""


class TheMenuShowsWhatDinnerCosts(unittest.TestCase):
    """使用者的原話：「餐點價錢也要幫我顯示」。守三件事：品名與價錢成對解析、
    コース標題裡的價錢不被「(税込)」蓋掉、**只抓導覽說有東西的分頁**。"""

    def test_a_menu_page_becomes_name_price_pairs(self):
        items = tabelog._parse_menu_page(MENU_HTML)
        self.assertEqual(items, [{"name": "大河盛ぶっかけ", "price": "1,530円"},
                                 {"name": "肝焼き", "price": "800円"}])

    def test_a_course_keeps_the_price_in_its_title(self):
        course = tabelog._parse_course_page(COURSE_HTML)[0]
        self.assertIn("８０００円", course["name"])
        # price 元素只有「(税込)」—— 沒有數字就不是價錢，不要拿它當價錢。
        self.assertIsNone(course["price"])
        self.assertIn("黒毛和牛", course["desc"])

    def test_only_pages_the_nav_says_exist_are_fetched(self):
        fetched = []
        real = tabelog._get

        def fake_get(path):
            fetched.append(path)
            return MENU_HTML if path.endswith("dtlmenu/") else COURSE_HTML

        tabelog._get = fake_get
        try:
            items = tabelog._fetch_menu("https://tabelog.com/kyoto/x/26000001/", NAV_HTML)
        finally:
            tabelog._get = real
        # ランチ(0) 不抓、ドリンク根本不在計畫裡；料理與コース各一次。
        self.assertEqual(fetched, ["https://tabelog.com/kyoto/x/26000001/dtlmenu/",
                                   "https://tabelog.com/kyoto/x/26000001/dtlmenu/course/"])
        self.assertEqual([i["kind"] for i in items], ["料理", "料理", "コース"])

    def test_a_store_with_no_menu_fetches_nothing(self):
        calls = []
        real = tabelog._get
        tabelog._get = lambda path: calls.append(path)
        try:
            self.assertEqual(tabelog._fetch_menu("https://tabelog.com/x/", "<html>"), [])
        finally:
            tabelog._get = real
        self.assertEqual(calls, [])


class ItNeverTakesTheFeatureDown(unittest.TestCase):
    def test_a_dead_site_is_an_empty_result_not_an_exception(self):
        """食べログ 掛了不該讓「找餐廳」掛掉 —— 它是加分項，不是相依。"""
        real = tabelog._get
        tabelog._get = lambda path: None
        try:
            self.assertEqual(tabelog.areas("kyoto"), [])
            candidates = [{"name": "どこか"}]
            self.assertEqual(tabelog.enrich(candidates, "kyoto", "伏見")["matched"], 0)
            self.assertNotIn("tabelog", candidates[0])
        finally:
            tabelog._get = real

    def test_a_blocked_plain_get_falls_back_to_the_browser(self):
        """哪天純 HTTP 開始吃 403，`_get` 要改用 crawl4ai 的真瀏覽器再試一次 ——
        後備給回來的 HTML 跟普通 GET 的走同一個解析器。"""
        calls = []
        real_urlopen = tabelog.urllib.request.urlopen
        real_browser = tabelog._fetch_browser

        def blocked(*args, **kwargs):
            raise tabelog.urllib.error.HTTPError(
                "https://tabelog.com/x", 403, "Forbidden", None, None)

        tabelog.urllib.request.urlopen = blocked
        tabelog._fetch_browser = lambda url: calls.append(url) or LIST_HTML
        try:
            page = tabelog._get("/kyoto/A2601/rstLst/?SrtT=rt")
            self.assertEqual(len(calls), 1)
            rows = tabelog._parse_list(page)
            self.assertEqual(rows[0]["name"], "本格手打うどん 大河")
        finally:
            tabelog.urllib.request.urlopen = real_urlopen
            tabelog._fetch_browser = real_browser

    def test_the_browser_fallback_failing_too_is_still_just_none(self):
        """後備也失敗（沒裝 crawl4ai／它也被擋）就回 None —— 跟以前一樣安靜。"""
        real_urlopen = tabelog.urllib.request.urlopen
        real_browser = tabelog._fetch_browser

        def blocked(*args, **kwargs):
            raise tabelog.urllib.error.HTTPError(
                "https://tabelog.com/x", 403, "Forbidden", None, None)

        tabelog.urllib.request.urlopen = blocked
        tabelog._fetch_browser = lambda url: None
        try:
            self.assertIsNone(tabelog._get("/kyoto/A2601/rstLst/?SrtT=rt"))
            self.assertEqual(tabelog.areas("hokkaido"), [])
        finally:
            tabelog.urllib.request.urlopen = real_urlopen
            tabelog._fetch_browser = real_browser

    def test_without_crawl4ai_the_fallback_is_a_quiet_none(self):
        """沒裝 crawl4ai 的機器上，後備直接回 None，不會 NameError。"""
        real = tabelog._CRAWL4AI_AVAILABLE
        tabelog._CRAWL4AI_AVAILABLE = False
        try:
            self.assertIsNone(tabelog._fetch_browser("https://tabelog.com/kyoto/"))
        finally:
            tabelog._CRAWL4AI_AVAILABLE = real


if __name__ == "__main__":
    unittest.main()
