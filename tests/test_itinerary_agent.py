"""自動排行程：模型挑地方，程式排時間。

全部用假的 LLM 與假的 Places，**一次計費呼叫都不送**。

守的是這一輪真的踩到的東西 —— 第一版讓馬尼拉 9 個地點死了 8 個，而其中 6 個
其實都查對了：

  * 靠名字比對判斷「是不是同一個地方」**跨語言時根本做不到**。
    「Intramuros」跟「古城區」零字元重疊卻是同一個地方；
    「馬尼拉」跟「馬尼拉堡」重疊三個字卻是兩回事。
  * 分得出來的是 `types`：一個景點永遠帶 point_of_interest／establishment，
    一座城市是 locality／political。這個判準跟語言無關。
  * 名字對不上但仍排進去的，**要講出來**。不講的話，幫上忙的修正跟答非所問
    從使用者那邊看起來一模一樣。
"""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import itinerary  # noqa: E402
import itinerary_agent  # noqa: E402
import trips  # noqa: E402
from maps import client, places  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402

LAT, LON = 14.5896, 120.9750   # Intramuros


def place(name, *, types=("tourist_attraction", "point_of_interest", "establishment"),
          lat=LAT, lon=LON):
    return {"id": f"ChIJ_{name}", "displayName": {"text": name},
            "formattedAddress": "Manila", "types": list(types),
            "location": {"latitude": lat, "longitude": lon},
            # 評分與價位：找餐廳那條路會讀它們（而且會濾掉沒有評分的）。
            "rating": 4.4, "userRatingCount": 500,
            "priceLevel": "PRICE_LEVEL_MODERATE",
            "primaryTypeDisplayName": {"text": "餐廳"}}


class Fakes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-gen-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def setUp(self):
        self.proposal = {"days": []}
        # 第一段（整趟的形狀）跟第二段（每天挑地方）是兩次呼叫，回的東西不一樣。
        # 假的 LLM 照 system prompt 分派 —— 用「哪一段」而不是「第幾次」來分，
        # 因為天數多的時候第二段會被呼叫好幾次。
        self.shape = {"districts": [], "excursions": []}
        self.briefs = []                  # 每一次第二段的 user prompt，斷言用
        self.results = {}                 # query -> place dict or None
        self._real = (itinerary_agent._llm_json, client.proxy, client.configured)
        itinerary_agent._llm_json = self._fake_llm
        client.configured = lambda: True
        client.proxy = self._fake_proxy
        places.client.proxy = self._fake_proxy

    def tearDown(self):
        itinerary_agent._llm_json, client.proxy, client.configured = self._real
        places.client.proxy = self._real[1]

    def _fake_llm(self, system, user):
        """假的模型。**只回被問到的那幾天** —— 真的模型也是被一天一天問的。

        第一版無條件回 self.proposal，於是第 2、3 天也拿到第 1 天的地點，測試在
        `DAYS_PER_CALL` 從 4 改成 1 之後開始說「4 != 1」。假資料比真資料寬鬆，
        測到的東西就會比真的少。
        """
        if system is itinerary_agent._SYSTEM_AREAS:
            return self.shape
        self.briefs.append(user)
        asked = {int(line.split()[1]) for line in user.splitlines()
                 if line.startswith("第 ") and " 天" in line}
        days = [d for d in (self.proposal.get("days") or [])
                if not asked or int(d.get("day", 0)) in asked]
        return {"days": days}

    def _fake_proxy(self, method, endpoint, *, body=None, headers=None, query=None):
        if "searchText" in endpoint:
            hit = self.results.get((body or {}).get("textQuery"))
            return {"places": [hit] if hit else []}
        if "computeRouteMatrix" in endpoint:
            cells = [{"originIndex": i, "destinationIndex": j, "duration": "600s",
                      "distanceMeters": 900, "condition": "ROUTE_EXISTS"}
                     for i in range(len(body["origins"]))
                     for j in range(len(body["destinations"]))]
            return {"items": cells}
        return {}

    def make_trip(self, depart="2026-11-05", back="2026-11-07"):
        trip = trips.create("TPE", "MNL", depart, back, name="馬尼拉")
        itinerary.ensure_days(trip["id"])
        return trip["id"]


class TypeFilter(unittest.TestCase):
    """行程的一站永遠不會是行政區。"""

    def test_a_city_is_not_a_stop(self):
        self.assertFalse(places.is_place_like(
            {"types": ["locality", "political"]}))

    def test_a_landmark_is(self):
        self.assertTrue(places.is_place_like(
            {"types": ["historical_landmark", "point_of_interest", "establishment"]}))

    def test_missing_types_are_not_a_reason_to_refuse(self):
        """缺欄位不是拒絕的理由 —— 那會把沒有 types 的結果全部丟掉。"""
        self.assertTrue(places.is_place_like({}))


class Generation(Fakes):
    def test_prompt_requests_rich_but_non_factual_recommendations(self):
        self.assertIn("2 到 3 句", itinerary_agent._SYSTEM_PLACES)
        self.assertIn("60 到 120 個中文字", itinerary_agent._SYSTEM_PLACES)
        self.assertIn("不要編年份", itinerary_agent._SYSTEM_PLACES)

    def test_the_same_google_place_is_not_added_on_two_days(self):
        trip_id = self.make_trip()
        self.proposal = {"days": [
            {"day": 1, "places": [{"name": "同一座教堂", "query": "day one"}]},
            {"day": 2, "places": [{"name": "另一個譯名", "query": "day two"}]},
        ]}
        same = place("聖奧古斯丁")
        self.results = {"day one": same, "day two": same}

        result = itinerary_agent.generate(
            trip_id, places_per_day=1, fill_meals=False)
        matches = [item for day in result["plan"]["days"]
                   for item in day["items"] + day["overflow"]
                   if item.get("place_id") == "ChIJ_聖奧古斯丁"]

        self.assertEqual(len(matches), 1)
        self.assertTrue(any("這趟旅程已經排過" in m.get("reason", "")
                            for m in result["missing"]))

    def test_it_fills_the_days_and_schedules_them(self):
        trip_id = self.make_trip()
        self.proposal = {"days": [
            {"day": 1, "theme": "舊城區", "places": [
                {"name": "聖奧古斯丁教堂", "query": "馬尼拉 聖奧古斯丁教堂",
                 "kind": "sight", "dwell_min": 90, "why": "最古老的教堂"},
                {"name": "馬尼拉大教堂", "query": "馬尼拉 馬尼拉大教堂",
                 "kind": "sight", "dwell_min": 60, "why": "殖民時期建築"}]},
        ]}
        self.results = {"馬尼拉 聖奧古斯丁教堂": place("聖奧古斯丁"),
                        "馬尼拉 馬尼拉大教堂": place("馬尼拉大教堂", lon=120.9730)}

        result = itinerary_agent.generate(trip_id, places_per_day=2)
        day = result["plan"]["days"][0]
        self.assertEqual(len(day["items"]), 2)
        # 時間是排程器算的，模型沒有給過任何時間。第一站不是 09:00 開始 ——
        # 從基地到第一站是一段真的要走的路，以前它是免費的瞬移。
        self.assertGreater(day["items"][0]["planned_start"], "09:00")
        self.assertTrue(day["items"][0]["leg_in"], "第一段（從出發點到第一站）要算")
        self.assertTrue(day["items"][1]["leg_in"])

    def test_the_provisional_base_says_it_is_provisional(self):
        """沒有住宿的時候用市中心當起點，**但要講出來**。

        一個寫著飯店名字的起點和一個寫著「市中心（暫定）」的起點，使用者要分得出來
        —— 前者的車程在他訂了住宿之後不會變，後者會全部重算一次。
        """
        trip_id = self.make_trip()
        self.proposal = {"days": [{"day": 1, "places": [
            {"name": "聖奧古斯丁教堂", "query": "q"}]}]}
        self.results = {"q": place("聖奧古斯丁")}

        result = itinerary_agent.generate(trip_id)
        anchor = result["plan"]["days"][0]["anchor"]
        self.assertIn("暫定", anchor["name"])
        self.assertEqual(result["shape"]["base"]["source"], "city")

    def test_a_day_trip_is_planned_when_the_trip_is_long(self):
        """這個 case 就是那個 bug：十五天的京都，十五天都在京都市內。

        修法不是「叫模型記得出遠門」——模型一次只被問一天，它問不到整趟。
        修法是先算出哪幾天出得去（`itinerary_areas`），再叫模型在那一區裡挑地方。
        """
        trip_id = self.make_trip("2026-11-05", "2026-11-14")
        self.shape = {
            "districts": [{"name": "舊城區", "query": "d1"},
                          {"name": "馬卡蒂", "query": "d2"}],
            "excursions": [{"name": "大雅台", "query": "e1", "est_one_way_min": 30}],
        }
        self.results = {"e1": place("大雅台", lat=14.10, lon=120.93)}
        self.proposal = {"days": []}

        result = itinerary_agent.generate(trip_id)
        kinds = {a["day"]: a["kind"] for a in result["shape"]["areas"]}
        self.assertIn("excursion", kinds.values(),
                      "十天的行程一天都沒有離開基地城市，就是原本那個 bug")
        # 出遠門的那一天，車程是查出來的，不是模型說的。
        away = next(a for a in result["shape"]["areas"] if a["kind"] == "excursion")
        self.assertEqual(away["basis"], "google")
        self.assertNotEqual(away["one_way_min"], 30)

    def test_the_brief_tells_the_model_how_many_stops_and_which_meals(self):
        """「每天 3 個點」以前是使用者填的數字，跟那一天有多長沒有關係。"""
        trip_id = self.make_trip()
        self.proposal = {"days": []}
        itinerary_agent.generate(trip_id)
        brief = self.briefs[0]
        self.assertIn("需要", brief)
        # 「N 個景點」不含餐 —— 含餐的話吃飯的時間會被扣兩次（預算裡扣一次、
        # 景點名額裡再扣一次），十二小時的一天就會排出三個點、空著四個小時。
        self.assertIn("個景點", brief)
        self.assertIn("另外加上：午餐", brief)

    def test_the_ai_reason_is_labelled_as_the_ai_speaking(self):
        """模型的推薦跟 Google 的資料混在一起，使用者會以為兩者都查證過。"""
        trip_id = self.make_trip()
        self.proposal = {"days": [{"day": 1, "places": [
            {"name": "聖奧古斯丁教堂", "query": "q", "why": "最古老的教堂"}]}]}
        self.results = {"q": place("聖奧古斯丁")}

        itinerary_agent.generate(trip_id)
        item = itinerary.plan(trip_id)["days"][0]["items"][0]
        self.assertTrue(item["note"].startswith("AI 建議："), item["note"])

    def test_an_administrative_area_is_refused_with_a_reason(self):
        """問「馬尼拉堡」Google 回「馬尼拉」—— 整座城市。排進去會變成
        「09:00–11:00 馬尼拉」，看起來像景點但不是。"""
        trip_id = self.make_trip()
        self.proposal = {"days": [{"day": 1, "places": [
            {"name": "馬尼拉堡", "query": "馬尼拉 馬尼拉堡"}]}]}
        self.results = {"馬尼拉 馬尼拉堡": place("馬尼拉", types=("locality", "political"))}

        result = itinerary_agent.generate(trip_id)
        self.assertEqual(result["added"], [])
        self.assertIn("行政區", result["missing"][0]["reason"])

    def test_a_different_name_is_kept_but_disclosed(self):
        """「古城區」查到「Intramuros」是對的，零字元重疊。丟掉它才是錯的 ——
        但要講出來實際排的是哪一個。"""
        trip_id = self.make_trip()
        self.proposal = {"days": [{"day": 1, "places": [
            {"name": "古城區", "query": "馬尼拉 古城區"}]}]}
        self.results = {"馬尼拉 古城區": place("Intramuros")}

        result = itinerary_agent.generate(trip_id)
        self.assertEqual(len(result["added"]), 1)
        self.assertEqual(result["resolved"][0]["asked_for"], "古城區")
        self.assertEqual(result["resolved"][0]["resolved_as"], "Intramuros")

    def test_a_shorter_official_name_is_not_a_mismatch(self):
        """「聖奧古斯丁教堂」查到「聖奧古斯丁」是同一個地方。單邊 substring
        比對會把它判成對不上，然後每一個這種都被當成需要提醒的例外。"""
        trip_id = self.make_trip()
        self.proposal = {"days": [{"day": 1, "places": [
            {"name": "聖奧古斯丁教堂", "query": "q"}]}]}
        self.results = {"q": place("聖奧古斯丁")}

        result = itinerary_agent.generate(trip_id)
        self.assertEqual(result["resolved"], [])

    def test_a_place_in_another_prefecture_is_refused(self):
        """**實測抓到的**：模型給「東茶屋街」，Google 老實地回了金澤那一個 ——
        離京都 192 公里，而它排進了第 1 天的東山。

        排程器下游確實有講話（「回住宿要 3 小時 33 分」），但那太晚了：一個在別的
        縣的點根本不該進來。這跟「行政區」那道過濾是同一類 —— 一個看起來完全正常、
        也真的存在的結果，只是不是使用者要的那一個。而距離分得出來。
        """
        trip_id = self.make_trip()
        self.proposal = {"days": [{"day": 1, "places": [
            {"name": "東茶屋街", "query": "q"}]}]}
        # 馬尼拉的行程，結果回了一個在 700 公里外的地方。
        self.results = {"q": place("東茶屋街", lat=20.0, lon=121.0)}

        result = itinerary_agent.generate(trip_id)
        self.assertEqual(result["added"], [])
        self.assertIn("公里外", result["missing"][0]["reason"])

    def test_a_place_nearby_is_still_accepted(self):
        trip_id = self.make_trip()
        self.proposal = {"days": [{"day": 1, "places": [
            {"name": "隔壁", "query": "q"}]}]}
        self.results = {"q": place("隔壁", lat=LAT + 0.05, lon=LON + 0.05)}

        result = itinerary_agent.generate(trip_id)
        self.assertTrue(result["added"])

    def test_a_place_google_cannot_find_is_reported_not_substituted(self):
        trip_id = self.make_trip()
        self.proposal = {"days": [{"day": 1, "places": [
            {"name": "不存在的餐廳", "query": "q"}]}]}
        self.results = {}

        result = itinerary_agent.generate(trip_id)
        self.assertEqual(result["added"], [])
        self.assertIn("查無", result["missing"][0]["reason"])


class ItFillsWhatTheModelLeftOut(Fakes):
    """模型不會說它少給了，而少給的後果在畫面上長得跟「這一區沒那麼多東西」一樣。"""

    def test_a_short_day_gets_one_repair_round(self):
        trip_id = self.make_trip("2026-11-05", "2026-11-06")
        self.proposal = {"days": [{"day": 1, "places": [
            {"name": "第一個", "query": "q1"}]}]}
        self.results = {"q1": place("第一個"), "q2": place("第二個", lon=120.98)}

        itinerary_agent.generate(trip_id)
        # 補的那一輪跟第一輪用同一個 system prompt，所以 briefs 會多出一份，
        # 而那一份只講缺的那幾天。
        self.assertTrue([b for b in self.briefs if "還缺" in b], self.briefs)

    def test_the_repair_round_cannot_add_the_same_place_twice(self):
        """被要求「再給兩個」時，模型最省力的答案是再給一次剛才那兩個。

        而重複的那一筆看起來完全正常 —— 有座標、有營業時間、排得進去。
        """
        trip_id = self.make_trip("2026-11-05", "2026-11-06")
        self.proposal = {"days": [{"day": 1, "places": [
            {"name": "同一個", "query": "q1"}]}]}
        self.results = {"q1": place("同一個")}

        itinerary_agent.generate(trip_id)
        names = [i["name"] for i in itinerary.plan(trip_id)["days"][0]["items"]]
        self.assertEqual(names, ["同一個"])

    def test_a_model_that_renumbers_the_day_is_still_understood(self):
        """一批只有一天的時候，模型把 day 寫成 1 也不影響對號 —— 答案只有一個。

        這是實測踩到的：要第 5–8 天，模型回 1–4，八天一個點都沒進去。
        """
        trip_id = self.make_trip("2026-11-05", "2026-11-07")
        itinerary.add_item(trip_id, "手排的", day_index=1, lat=LAT, lon=LON)
        itinerary.add_item(trip_id, "手排的二", day_index=2, lat=LAT, lon=LON)
        # 只有第 3 天是空的，而模型回的是 day 1。
        self.proposal = {"days": [{"day": 1, "places": [
            {"name": "模型的", "query": "q"}]}]}
        self.results = {"q": place("模型的")}
        # 假模型會照 brief 過濾天數，這裡故意讓它不過濾，模擬「編號寫錯」。
        itinerary_agent._llm_json = lambda system, user: (
            self.shape if system is itinerary_agent._SYSTEM_AREAS else self.proposal)

        result = itinerary_agent.generate(trip_id)
        self.assertTrue([a for a in result["added"] if a["day"] == 3],
                        result["added"])


class TheMealsGetFilledEvenWhenTheModelForgets(Fakes):
    """實測（京都 15 天真跑）：模型平均只給 1.6 家餐廳，**六天缺一餐**。

    再問模型一次是上一版的做法，而它會編出不存在的店。現在收尾改用搜尋補 ——
    候選就是搜尋結果本身，一餐一次查詢，而且不可能查無。
    """

    def test_a_day_the_model_left_without_lunch_still_gets_one(self):
        trip_id = self.make_trip("2026-11-05", "2026-11-06")
        # 模型只給景點，一家餐廳都沒有。
        self.proposal = {"days": [{"day": 1, "places": [
            {"name": "景點", "query": "q"}]}]}
        self.results = {"q": place("景點")}
        # 「附近 午餐/晚餐」的搜尋回一家真的餐廳。
        for slot in ("午餐", "晚餐"):
            self.results[f"景點 附近 {slot}"] = place(
                f"{slot}店", types=("restaurant", "food", "point_of_interest"))

        result = itinerary_agent.generate(trip_id)
        names = [i["name"] for d in result["plan"]["days"] for i in d["items"]
                 if i["kind"] == "food"]
        self.assertTrue(names, f"收尾沒有補上餐廳：{result.get('meals_added')}")
        self.assertTrue(result["meals_added"])

    def test_the_autofill_can_be_turned_off(self):
        trip_id = self.make_trip("2026-11-05", "2026-11-06")
        self.proposal = {"days": [{"day": 1, "places": [
            {"name": "景點", "query": "q"}]}]}
        self.results = {"q": place("景點")}

        result = itinerary_agent.generate(trip_id, fill_meals=False)
        self.assertEqual(result["meals_added"], [])


class ItDoesNotClobberWhatTheUserDid(Fakes):
    def test_days_that_already_have_items_are_left_alone(self):
        """一鍵蓋掉使用者手排過的東西，是這種功能最快失去信任的方式。"""
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "我自己排的", day_index=1, lat=LAT, lon=LON)
        self.proposal = {"days": [{"day": 1, "places": [
            {"name": "AI 的", "query": "q"}]}]}
        self.results = {"q": place("AI 的")}

        result = itinerary_agent.generate(trip_id)
        names = [i["name"] for i in itinerary.plan(trip_id)["days"][0]["items"]]
        self.assertEqual(names, ["我自己排的"])
        self.assertEqual(result["added"], [])

    def test_overwrite_still_keeps_the_pinned_ones(self):
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "釘住的", day_index=1, lat=LAT, lon=LON, locked=True)
        itinerary.add_item(trip_id, "沒釘的", day_index=1, lat=LAT, lon=120.98)
        self.proposal = {"days": [{"day": 1, "places": [
            {"name": "AI 的", "query": "q"}]}]}
        self.results = {"q": place("AI 的", lon=120.97)}

        itinerary_agent.generate(trip_id, overwrite=True)
        names = {i["name"] for i in itinerary.plan(trip_id)["days"][0]["items"]}
        self.assertIn("釘住的", names)
        self.assertNotIn("沒釘的", names)
        self.assertIn("AI 的", names)


class WhenTheSearchLayerIsBroken(Fakes):
    """搜尋層整個回空的時候，這一輪要**停下來並且講出來**。

    2026-08-28 的真跑：一趟大阪 17 天，連按兩次「幫我排」，兩次都送滿 150 次
    searchText、兩次都是 0 個結果、兩次都寫下 `status=done`、`error` 空白。
    帳本上是 300 次成功呼叫，畫面上是一份空行程和一句綠色的「排好 0 個地方」。

    這裡守的就是那三件事：連續回空要中止、回空要跟命中分開記、
    一個地方都沒排進去不准叫成功。
    """

    def test_a_streak_of_empty_searches_stops_the_run(self):
        """連續回空到上限就停 —— 而且理由要說是搜尋壞了，不是這幾個地方查無。"""
        trip_id = self.make_trip("2026-11-05", "2026-11-14")
        self.shape = {
            "districts": [{"name": "舊城區", "query": "d1"}],
            "excursions": [{"name": f"遠一點{i}", "query": f"e{i}",
                            "est_one_way_min": 30}
                           for i in range(itinerary_agent.EMPTY_STREAK_MAX)],
        }
        self.results = {}                      # 每一次搜尋都回空

        with self.assertRaises(itinerary_agent.GenerateError) as caught:
            itinerary_agent.generate(trip_id)
        self.assertIn("搜尋那一層壞了", str(caught.exception))

        # 而且畫面看得到：那一列是 failed，不是 done。
        progress = itinerary.progress(trip_id)
        self.assertEqual(progress["status"], "failed")
        self.assertIn("搜尋那一層壞了", progress["error"])

    def test_it_stops_long_before_the_budget_is_gone(self):
        """停在第八次，不是第 150 次。燒完預算再交白卷是上一版的行為。"""
        trip_id = self.make_trip("2026-11-05", "2026-11-14")
        self.shape = {"districts": [{"name": "舊城區", "query": "d1"}],
                      "excursions": [{"name": f"遠一點{i}", "query": f"e{i}",
                                      "est_one_way_min": 30} for i in range(11)]}
        self.results = {}

        with self.assertRaises(itinerary_agent.GenerateError):
            itinerary_agent.generate(trip_id, search_budget=150)
        # 訊息裡那個數字就是實際送出去的次數 —— 遠小於預算。
        self.assertLess(itinerary.progress(trip_id)["done"], 20)

    def test_the_streak_also_stops_the_day_by_day_loop(self):
        """不是只有第一批樞紐查詢有守門 —— 挑地方那個迴圈裡也要停得下來。"""
        trip_id = self.make_trip("2026-11-05", "2026-11-14")
        self.shape = {"districts": [{"name": "舊城區", "query": "d1"}],
                      "excursions": []}      # 不走 _verify_areas 那條路
        self.proposal = {"days": [
            {"day": day, "places": [{"name": f"地方{day}-{i}", "query": f"q{day}-{i}"}
                                    for i in range(4)]}
            for day in range(1, 11)]}
        self.results = {}

        with self.assertRaises(itinerary_agent.GenerateError) as caught:
            itinerary_agent.generate(trip_id)
        self.assertIn("搜尋那一層壞了", str(caught.exception))
        self.assertEqual(itinerary.progress(trip_id)["status"], "failed")

    def test_zero_places_is_a_failure_not_a_green_done(self):
        """一個地方都沒排進去 = failed。**但結果照樣回，理由不准被丟掉。**"""
        trip_id = self.make_trip()
        self.proposal = {"days": [{"day": 1, "places": [
            {"name": "查不到的地方", "query": "q"}]}]}
        self.results = {}

        result = itinerary_agent.generate(trip_id)
        self.assertTrue(result["failed"])
        self.assertIn("一個地方都沒排進去", result["failed_reason"])
        # 400 會把這一串一起丟掉，而它正是使用者要看的東西。
        self.assertTrue(result["missing"])

        progress = itinerary.progress(trip_id)
        self.assertEqual(progress["status"], "failed")
        self.assertIn("一個地方都沒排進去", progress["error"])

    def test_empty_searches_are_counted_apart_from_the_bill(self):
        """帳單是 spent，收穫是 empty。兩個一樣高的時候代表壞掉，不是冷門。"""
        trip_id = self.make_trip()
        self.proposal = {"days": [{"day": 1, "places": [
            {"name": "有的", "query": "a"}, {"name": "沒有的", "query": "b"}]}]}
        self.results = {"a": place("有的")}

        result = itinerary_agent.generate(trip_id, places_per_day=2)
        self.assertGreaterEqual(result["search_empty"], 1)
        # 查無的那幾次一樣被計費，所以 empty 只是 spent 的一部分 ——
        # 不計費才是說謊，`budget_used` 要一直是帳單上的那個數字。
        self.assertLess(result["search_empty"], result["budget_used"])
        self.assertIn("回空", itinerary.progress(trip_id)["note"])

    def test_a_hit_resets_the_streak(self):
        """零星查無不該中止整輪 —— 模型偶爾給一個不存在的店名是常態。"""
        budget = itinerary_agent._Budget(150)
        for _ in range(itinerary_agent.EMPTY_STREAK_MAX - 1):
            budget.record_empty()
        budget.record_hit()
        budget.record_empty()
        self.assertFalse(budget.searches_broken)
        self.assertEqual(budget.empty, itinerary_agent.EMPTY_STREAK_MAX)

    def test_quota_exceeded_aborts_immediately_with_real_error(self):
        """Google Places 配額用完時必須立刻中止，不可燒完 100+ 次再誤報「有結果但每一個都被排除」。"""
        trip_id = self.make_trip("2026-11-05", "2026-11-12")
        self.shape = {"districts": [{"name": "淺草", "query": "d1"}], "excursions": []}
        self.proposal = {"days": [
            {"day": day, "places": [{"name": f"景點{day}-{i}", "query": f"q{day}-{i}"}
                                    for i in range(4)]}
            for day in range(1, 9)]}
        call_count = 0

        def _quota_proxy(method, endpoint, *, body=None, headers=None, query=None):
            nonlocal call_count
            call_count += 1
            raise client.MapsError(
                "Google Maps 回了錯誤：Quota exceeded for quota metric 'SearchTextRequest' "
                "and limit 'SearchTextRequest per day' of service 'places.googleapis.com'.")

        client.proxy = _quota_proxy
        places.client.proxy = _quota_proxy

        with self.assertRaises(itinerary_agent.GenerateError) as caught:
            itinerary_agent.generate(trip_id, search_budget=150)

        self.assertEqual(call_count, 1)
        self.assertIn("Quota exceeded", str(caught.exception))
        self.assertNotIn("有結果但每一個都被排除", str(caught.exception))
        progress = itinerary.progress(trip_id)
        self.assertEqual(progress["status"], "failed")
        self.assertIn("Quota exceeded", progress["error"])

    def test_consecutive_maps_errors_abort_after_error_streak_max(self):
        """非配額類的連續 Google Maps 錯誤在 ERROR_STREAK_MAX 次後也必須中止。"""
        trip_id = self.make_trip("2026-11-05", "2026-11-08")
        self.shape = {"districts": [{"name": "舊城區", "query": "d1"}], "excursions": []}
        self.proposal = {"days": [
            {"day": 1, "places": [{"name": f"景點{i}", "query": f"q{i}"} for i in range(6)]}
        ]}
        call_count = 0

        def _failing_proxy(method, endpoint, *, body=None, headers=None, query=None):
            nonlocal call_count
            call_count += 1
            raise client.MapsError("HTTP 503: upstream unavailable")

        client.proxy = _failing_proxy
        places.client.proxy = _failing_proxy

        with self.assertRaises(itinerary_agent.GenerateError) as caught:
            itinerary_agent.generate(trip_id)

        self.assertEqual(call_count, itinerary_agent.ERROR_STREAK_MAX)
        self.assertIn("HTTP 503", str(caught.exception))
        self.assertEqual(itinerary.progress(trip_id)["status"], "failed")


if __name__ == "__main__":
    unittest.main()
