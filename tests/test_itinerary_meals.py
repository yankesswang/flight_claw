"""吃飯、門口緩衝、回住宿 —— 一天裡真的會花掉時間、而排程器以前當成零的三件事。

以前排出來的一天長這樣：`09:00 清水寺 → 11:00 結束`。畫面上看起來這天只排了一個
點、還空著一整個下午；實際上人是要吃午餐的，而那頓飯連同走過去、排隊、坐下，
很容易就是一個半小時。**少算它們的後果不是「時間不準」，是「這天塞不塞得下」
這個唯一要回答的問題答錯了** —— 使用者照著排滿，到了現場才發現走不完。

下面每一個 case 都對應一種**看起來很正常的行程**：

  * 沒有午餐，於是那天看起來還能再塞兩個點
  * 一家午餐店被排在 10:20（時間上可行，實際上店還沒開始供餐）
  * 在市場待了兩小時之後又留一小時吃飯 —— 同一餐算了兩次
  * 最後一站在山上結束，行程說 18:00 結束，實際上 19:20 才回得到床上
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import itinerary  # noqa: E402
import trips  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402

LAT = 35.0
WEST, MID, EAST = 135.700, 135.710, 135.760


class MealBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-meal-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def make_trip(self, start="09:00", end="21:00"):
        trip = trips.create("TPE", "KIX", "2027-01-15", "2027-01-18", name="測試")
        itinerary.ensure_days(trip["id"])
        itinerary.update_day(trip["id"], 1, window_start=start, window_end=end)
        return trip["id"]

    def slots(self, result):
        return {m["slot"]: m for m in result["meals"]}


class MealsTakeTime(MealBase):
    def test_a_day_without_a_restaurant_still_reserves_lunch(self):
        """沒有指定餐廳不代表那一小時不存在。留一段時間出來，比假裝不用吃誠實。"""
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "早上的", day_index=1, lat=LAT, lon=WEST, dwell_min=90)
        itinerary.add_item(trip_id, "下午的", day_index=1, lat=LAT, lon=EAST, dwell_min=90)

        result = itinerary.schedule_day(trip_id, 1)
        lunch = self.slots(result).get("lunch")
        self.assertIsNotNone(lunch, "12 點多的那一天沒有午餐")
        self.assertGreaterEqual(lunch["start"], "11:30")
        self.assertLessEqual(lunch["start"], "14:00")
        self.assertEqual(result["totals"]["meal_min"], result["budget"]["actual"]["meal_min"])

    def test_the_reserved_meal_pushes_the_rest_of_the_day(self):
        """吃飯的時間要真的從後面的行程扣掉，不然它只是畫面上的裝飾。"""
        trip_id = self.make_trip()
        for name, lon in (("一", WEST), ("二", MID), ("三", EAST)):
            itinerary.add_item(trip_id, name, day_index=1, lat=LAT, lon=lon, dwell_min=120)

        result = itinerary.schedule_day(trip_id, 1)
        lunch = self.slots(result)["lunch"]
        after = [i for i in result["items"] if i["planned_start"] >= lunch["end"]]
        self.assertTrue(after, "午餐之後沒有任何一站，那頓飯沒有被算進時間裡")

    def test_a_short_day_gets_no_dinner(self):
        """一天排到 15:00 就結束，晚餐不該憑空出現在行程上。"""
        trip_id = self.make_trip(end="15:00")
        itinerary.add_item(trip_id, "一", day_index=1, lat=LAT, lon=WEST, dwell_min=60)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertIn("lunch", self.slots(result))
        self.assertNotIn("dinner", self.slots(result))

    def test_a_long_day_gets_dinner_even_when_the_sights_end_early(self):
        """景點逛完不等於那天不用吃晚餐。"""
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "一", day_index=1, lat=LAT, lon=WEST, dwell_min=60)

        result = itinerary.schedule_day(trip_id, 1)
        dinner = self.slots(result).get("dinner")
        self.assertIsNotNone(dinner)
        self.assertGreaterEqual(dinner["start"], "17:30")
        # 摘要要跟時間軸一致；排序器內部仍另外用「景點逛完時間」比較順序。
        self.assertEqual(result["totals"]["end_time"], dinner["end"])

    def test_the_free_time_is_named(self):
        """「這天還空著五個半小時」是「還能再塞一個點嗎」的答案，而它以前不存在。"""
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "一", day_index=1, lat=LAT, lon=WEST, dwell_min=60)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertGreater(result["totals"]["free_min"], 240)


class ARestaurantIsNotJustAnotherStop(MealBase):
    def test_a_lunch_place_is_not_scheduled_at_ten_twenty(self):
        """時間上排得下，實際上店還沒開始供餐 —— 跟排到一家沒開門的店一樣。"""
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "午餐店", day_index=1, lat=LAT, lon=MID,
                           kind="food", dwell_min=60, meal_slot="lunch")
        itinerary.add_item(trip_id, "早上的", day_index=1, lat=LAT, lon=WEST, dwell_min=45)

        result = itinerary.schedule_day(trip_id, 1)
        lunch = next(i for i in result["items"] if i["name"] == "午餐店")
        self.assertGreaterEqual(lunch["planned_start"], "11:30")

    def test_a_named_restaurant_replaces_the_reserved_block(self):
        """有名字的一餐比一段空白有用 —— 但兩個都留就是同一餐算了兩次。"""
        trip_id = self.make_trip(end="15:00")
        itinerary.add_item(trip_id, "午餐店", day_index=1, lat=LAT, lon=MID,
                           kind="food", dwell_min=60, meal_slot="lunch")

        result = itinerary.schedule_day(trip_id, 1)
        self.assertNotIn("lunch", self.slots(result))

    def test_two_hours_in_a_market_counts_as_lunch(self):
        """判準是重疊夠久，不是它叫什麼名字。"""
        trip_id = self.make_trip(end="16:00")
        itinerary.add_item(trip_id, "錦市場", day_index=1, lat=LAT, lon=MID,
                           kind="food", dwell_min=180)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertNotIn("lunch", self.slots(result))

    def test_a_meal_that_cannot_fit_the_window_is_said_out_loud(self):
        """硬塞一頓 21:30 的晚餐，等於默默把使用者設的時間窗改掉。

        所以塞不下的時候不塞，但**要講**：使用者可以把結束時間往後挪，前提是
        他知道有這回事。少了這句話，那一天看起來就只是「沒有安排晚餐」。
        """
        trip_id = self.make_trip(end="19:00")
        itinerary.add_item(trip_id, "整天的", day_index=1, lat=LAT, lon=WEST,
                           dwell_min=480)
        itinerary.add_item(trip_id, "收尾的", day_index=1, lat=LAT, lon=MID,
                           dwell_min=30)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertNotIn("dinner", self.slots(result))
        self.assertTrue([w for w in result["warnings"] if "晚餐" in w],
                        result["warnings"])
        # 午餐則是另一種失敗：整個時段都在同一個景點裡，所以那天只能邊走邊吃 ——
        # 一樣要講，而且不是靠在原地空等兩個半小時來「解決」。
        self.assertTrue([w for w in result["warnings"] if "午餐" in w],
                        result["warnings"])
        self.assertEqual(result["items"][0]["planned_start"], "09:00")


class TheOrderHasToLetYouEat(MealBase):
    """2-opt 搬不動一家餐廳，而那正是這裡最需要的一種移動。

    實測（京都 15 天乾跑）：3 天的午餐被排到 14:40、16:37、16:33，
    **而每一天都只要把那一家往前搬一格就解決了** —— 分數（餐點遲到分鐘數是第二個
    鍵）明明比較好，2-opt 就是走不到那個排列，因為任何一次反轉都會順便打亂其他點。
    所以排序多了一段 or-opt：把單一個點抽出來、插到別的位置。
    """

    def test_a_restaurant_gets_moved_earlier_into_its_window(self):
        trip_id = self.make_trip()
        itinerary.update_day(trip_id, 1, start_anchor_kind="stay",
                             start_anchor_name="飯店",
                             start_anchor_lat=LAT, start_anchor_lon=135.700)
        # 五個景點沿著一條線散開，午餐店在靠近起點的地方 ——
        # 只看移動距離的話它「順路」排在很後面。
        for name, lon in (("景1", 135.712), ("景2", 135.724), ("景3", 135.736),
                          ("景4", 135.748), ("景5", 135.760)):
            itinerary.add_item(trip_id, name, day_index=1, lat=LAT, lon=lon,
                               dwell_min=75)
        itinerary.add_item(trip_id, "午餐店", day_index=1, lat=LAT, lon=135.718,
                           kind="food", dwell_min=60, meal_slot="lunch")

        result = itinerary.schedule_day(trip_id, 1)
        lunch = next(i for i in result["items"] if i["name"] == "午餐店")
        self.assertLessEqual(lunch["planned_start"], "14:00",
                             f"午餐排到 {lunch['planned_start']}，or-opt 沒有把它搬進時段")
        self.assertGreaterEqual(lunch["planned_start"], "11:30")

    def test_a_day_too_full_to_eat_on_time_says_so(self):
        """排太滿的那一天可能真的沒有「準時吃飯又不擠掉東西」的排法。

        那個取捨是使用者的（砍一個點或晚點吃），不是演算法的 —— 但他要先知道
        有這回事。**靜靜排一頓 16:33 的午餐，畫面上看起來跟排得很好完全一樣。**
        """
        trip_id = self.make_trip()
        # 午餐店釘在最遠的一端，而且每個點都很久：怎麼排都吃不到準時的午餐。
        for name, lon in (("久1", 135.70), ("久2", 135.85), ("久3", 135.95)):
            itinerary.add_item(trip_id, name, day_index=1, lat=LAT, lon=lon,
                               dwell_min=200, locked=True)
        itinerary.add_item(trip_id, "午餐店", day_index=1, lat=LAT, lon=136.05,
                           kind="food", dwell_min=60, meal_slot="lunch", locked=True)

        result = itinerary.schedule_day(trip_id, 1)
        lunch = next(i for i in result["items"] if i["name"] == "午餐店")
        if lunch["planned_start"] > "14:00":
            self.assertTrue(
                [w for w in result["warnings"] if "午餐" in w and "超過" in w],
                f"午餐排到 {lunch['planned_start']} 卻沒有講：{result['warnings']}")


class GettingHomeIsPartOfTheDay(MealBase):
    def test_the_ride_home_is_counted(self):
        """行程說 18:00 結束、實際上 19:20 才回得到床上，是兩件不同的事。"""
        trip_id = self.make_trip()
        itinerary.update_day(trip_id, 1, start_anchor_kind="stay",
                             start_anchor_name="飯店",
                             start_anchor_lat=LAT, start_anchor_lon=WEST)
        itinerary.add_item(trip_id, "很遠的", day_index=1, lat=LAT, lon=EAST, dwell_min=60)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertGreater(result["totals"]["return_min"], 0)
        self.assertGreater(result["totals"]["home_by"], result["totals"]["end_time"])
        self.assertTrue(result["totals"]["return_text"])

    def test_getting_home_too_late_is_a_warning(self):
        trip_id = self.make_trip(end="12:00")
        itinerary.update_day(trip_id, 1, start_anchor_kind="stay",
                             start_anchor_name="飯店",
                             start_anchor_lat=LAT, start_anchor_lon=WEST)
        itinerary.add_item(trip_id, "很遠的", day_index=1, lat=LAT, lon=EAST,
                           dwell_min=140, locked=True)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertTrue([w for w in result["warnings"] if "才到得了" in w],
                        result["warnings"])

    def test_an_unlocked_stop_that_cannot_get_home_in_time_is_overflow(self):
        trip_id = self.make_trip(end="12:00")
        itinerary.update_day(trip_id, 1, start_anchor_kind="stay",
                             start_anchor_name="飯店",
                             start_anchor_lat=LAT, start_anchor_lon=WEST)
        itinerary.add_item(trip_id, "很遠的", day_index=1, lat=LAT, lon=EAST,
                           dwell_min=120)

        result = itinerary.schedule_day(trip_id, 1)

        self.assertEqual(result["items"], [])
        self.assertIn("回住宿", result["overflow"][0]["reason"])

    def test_no_anchor_means_no_invented_ride_home(self):
        """沒有住宿就不知道要回哪裡 —— 猜一個座標會讓每一天多出一段假的車程。"""
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "一", day_index=1, lat=LAT, lon=WEST, dwell_min=60)

        result = itinerary.schedule_day(trip_id, 1)
        self.assertEqual(result["totals"]["return_min"], 0)
        self.assertIsNone(result["totals"]["return_text"])


class ThePlanKeepsTheNumbers(MealBase):
    def test_trailing_meal_is_in_the_displayed_end_time(self):
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "上午景點", day_index=1, lat=LAT, lon=WEST,
                           dwell_min=60)

        result = itinerary.schedule_day(trip_id, 1)
        last_meal = result["meals"][-1]

        self.assertEqual(result["totals"]["end_time"], last_meal["end"])
        self.assertEqual(result["totals"]["home_by"], last_meal["end"])

    def test_a_reloaded_plan_still_knows_about_meals(self):
        """重新整理一次之後，吃飯的時間塊不能消失 —— 它是行程的一部分，
        不是那一次呼叫的副產品（跟 warnings 同一個理由）。"""
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "一", day_index=1, lat=LAT, lon=WEST, dwell_min=120)
        itinerary.schedule_day(trip_id, 1)

        day = itinerary.plan(trip_id)["days"][0]
        self.assertTrue(day["meals"])
        self.assertTrue(day["budget"]["planned"]["suggested_stops"])
        self.assertEqual(day["totals"]["meal_min"],
                         sum(m["minutes"] for m in day["meals"]))


class ADayTripIsNotAlwaysInTheSamePrefecture(MealBase):
    """京都的行程有神戶、奈良、大阪的一日遊 —— 那幾天不在京都府。

    用整趟的縣去查，神戶那天會拿到一份**大阪／京都的名單**，而它看起來跟對的
    一模一樣（`tabelog.find_area` 的註解：湊錯區比湊不到更糟）。所以縣別逐日算。
    """

    def test_the_prefecture_follows_the_day_not_the_trip(self):
        import tabelog
        trip_pref = "kyoto"
        for area, expected in (("神戶", "hyogo"), ("奈良", "nara"), ("大阪", "osaka")):
            self.assertEqual(tabelog.prefecture_of(area) or trip_pref, expected, area)

    def test_a_day_inside_the_trip_prefecture_keeps_it(self):
        """區域名認不出縣（「嵐山」「東山」）就用整趟的 —— 那才是正確答案。"""
        import tabelog
        for area in ("嵐山", "東山", "伏見", None):
            self.assertEqual(tabelog.prefecture_of(area) or "kyoto", "kyoto")


class TheRankingSpeaksChinese(MealBase):
    """榜單本身也要看得懂 —— 使用者的原話：「用找餐廳出來的還是日文」。

    類別與車站查表（免費、不會翻歪），那句特色一次 LLM 翻整批、按店存，
    同一家店在別天再出現就免費。
    """

    def test_the_genre_and_station_need_no_model(self):
        import itinerary_meals as m
        self.assertEqual(m._genre_zh("うどん、カレーうどん、天ぷら"), "烏龍麵、咖哩烏龍麵、天婦羅")
        self.assertEqual(m._station_zh("藤森駅 505m"), "藤森站 505m")
        # 查不到的類別留原文 —— 半句看得懂好過整句翻歪。
        self.assertIsNone(m._genre_zh("イノベーティブ"))
        self.assertIsNone(m._genre_zh(None))

    def test_the_pr_line_is_translated_once_per_store(self):
        import itinerary_meals as m
        calls = []

        def fake_llm(system, user, operation=None):
            calls.append(operation)
            return {"rows": [{"i": 0, "pr_zh": "傳承不息的煮物與待客之道。"}]}

        rows = [{"name": "安参", "url": "https://tabelog.com/kyoto/a/", "genre": "寿司",
                 "station": "四条駅 330m", "pr": "脈々と受け継がれる煮込み。"}]
        m.translate_rows(rows, llm_json=fake_llm)
        self.assertEqual(rows[0]["pr_zh"], "傳承不息的煮物與待客之道。")
        self.assertEqual(rows[0]["genre_zh"], "壽司")

        # 同一家店在別天、別的餐期再出現 —— 走快取，不再付一次翻譯。
        again = [{"name": "安参", "url": "https://tabelog.com/kyoto/a/",
                  "genre": "寿司", "pr": "脈々と受け継がれる煮込み。"}]
        m.translate_rows(again, llm_json=fake_llm)
        self.assertEqual(len(calls), 1)
        self.assertEqual(again[0]["pr_zh"], "傳承不息的煮物與待客之道。")

    def test_copying_the_japanese_back_is_not_a_translation(self):
        """照抄原文不寫進中文層，也不進快取 —— 下次再試，而不是把「沒翻」存起來。"""
        import itinerary_meals as m
        rows = [{"name": "x", "url": "https://tabelog.com/kyoto/b/",
                 "pr": "そのままの日本語"}]
        m.translate_rows(rows, llm_json=lambda *a, **k: {
            "rows": [{"i": 0, "pr_zh": "そのままの日本語"}]})
        self.assertNotIn("pr_zh", rows[0])

    def test_a_dead_llm_leaves_the_japanese_alone(self):
        import itinerary_meals as m

        def broken(*a, **k):
            raise RuntimeError("no key")

        rows = [{"name": "x", "url": "https://tabelog.com/kyoto/c/",
                 "genre": "ラーメン", "pr": "日本語"}]
        m.translate_rows(rows, llm_json=broken)
        self.assertEqual(rows[0]["genre_zh"], "拉麵")   # 查表不受影響
        self.assertNotIn("pr_zh", rows[0])              # 畫面顯示日文原文


class TheDetailSpeaksChinese(MealBase):
    """食べログ詳情的中文層。守兩件事：查表的部分不經過模型也不會錯；
    模型的部分**失敗就退回原文**，而且一家店只付一次翻譯。"""

    DETAIL = {
        "url": "https://tabelog.com/kyoto/x/",
        "reserve": "予約不可 / 予約はできません",
        "hours": "月・水 11:00 - 14:00",
        "closed": "火曜日",
        "cautions": ["予約不可", "現金のみ", "定休日：火曜日"],
        "reviews": [{"title": "野菜天盛りセット", "excerpt": "もっちり", "url": "u"}],
    }

    def test_the_lookup_table_covers_the_chips(self):
        import itinerary_meals as m
        self.assertEqual([m._caution_zh(c) for c in self.DETAIL["cautions"]],
                         ["不接受訂位", "只收現金", "公休：週二"])
        self.assertEqual(m._closed_zh("水・木"), "週三、週四")
        # 看不懂的形狀原文照給 —— 翻錯公休日比不翻更糟。
        self.assertEqual(m._closed_zh("不定休"), "不定休")

    def test_one_store_pays_for_translation_once(self):
        import itinerary_meals as m
        import tabelog
        calls = []

        def fake_llm(system, user, operation=None):
            calls.append(operation)
            return {"reserve": "不接受訂位（無法預約）", "hours": "週一、週三 11:00 - 14:00",
                    "reviews": [{"title": "野菜天盛套餐", "excerpt": "麵很有嚼勁"}]}

        real = tabelog.detail
        tabelog.detail = lambda url: dict(self.DETAIL)
        try:
            first = m.detail_with_zh(self.DETAIL["url"], llm_json=fake_llm)
            second = m.detail_with_zh(self.DETAIL["url"], llm_json=fake_llm)
        finally:
            tabelog.detail = real
        self.assertEqual(calls, ["itinerary.tabelog_zh"])   # 第二次走快取
        self.assertEqual(first["zh"]["reviews"][0]["title"], "野菜天盛套餐")
        self.assertEqual(second["zh"]["hours"], "週一、週三 11:00 - 14:00")
        # 查表的部分每次現算，跟 LLM 成不成功無關。
        self.assertEqual(second["zh"]["cautions"], ["不接受訂位", "只收現金", "公休：週二"])
        self.assertEqual(second["zh"]["closed"], "週二")

    def test_a_dead_llm_still_shows_the_original(self):
        import itinerary_meals as m
        import tabelog

        def broken_llm(system, user, operation=None):
            raise RuntimeError("no key")

        detail = {**self.DETAIL, "url": "https://tabelog.com/kyoto/y/"}
        real = tabelog.detail
        tabelog.detail = lambda url: dict(detail)
        try:
            out = m.detail_with_zh(detail["url"], llm_json=broken_llm)
        finally:
            tabelog.detail = real
        self.assertEqual(out["reserve"], detail["reserve"])       # 原文還在
        self.assertNotIn("reviews", out["zh"])                    # 翻譯沒有就是沒有
        self.assertEqual(out["zh"]["cautions"][0], "不接受訂位")  # 查表不受影響

    def test_menu_names_translate_but_prices_never_touch_the_model(self):
        """菜名翻中文；價錢是錢 —— 不進 prompt，模型連改的機會都沒有。
        菜名被照抄不算失敗（うな重 翻不翻都認得），照抄那筆的中文層留空。"""
        import itinerary_meals as m
        sent = {}

        def fake_llm(system, user, operation=None):
            sent["user"] = user
            return {"reviews": [{"title_zh": "有翻"}],
                    "menu": [{"name_zh": "鰻魚飯便當（うな重）"}, {"name_zh": "肝焼き"}]}

        detail = {**self.DETAIL,
                  "menu": [{"name": "うな重", "price": "2,100円"},
                           {"name": "肝焼き", "price": "800円"}]}
        out = m._translate_detail(detail, fake_llm)
        self.assertNotIn("2,100", sent["user"])          # 價錢沒被送去翻
        self.assertEqual(out["menu"][0]["name"], "鰻魚飯便當（うな重）")
        self.assertIsNone(out["menu"][1]["name"])        # 照抄 → 中文層留空，畫面用原文

    def test_extra_invented_reviews_are_dropped(self):
        """模型多回一筆 review 是編的 —— 筆數只能比原文少，不能多。"""
        import itinerary_meals as m

        def chatty_llm(system, user, operation=None):
            return {"reviews": [{"title": "翻一"}, {"title": "多出來的"}]}

        out = m._translate_detail(dict(self.DETAIL), chatty_llm)
        self.assertEqual([r["title"] for r in out["reviews"]], ["翻一"])


if __name__ == "__main__":
    unittest.main()
