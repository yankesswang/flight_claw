"""Composio → Google Maps 那一層。

全部用假 transport 跑。**這個檔案一次計費呼叫都不可以送出去** —— 一個會打真 API
的測試套件，跑一次 CI 就是一張帳單，而且沒有人會發現，因為測試還是綠的。
（`_dbfixture.TempDatabase` 另外把 `FLIGHTCLAW_MAPS_ENABLED` 釘成 0 當第二道防線。）

守的是四種「看起來對、其實錯」：

  * 星期偏移：Google 的 periods 用週日 = 0，Python 的 weekday() 用週一 = 0。
    差一天的公休日，測試全過，上線之後每家店都排錯。
  * 快取沒接上：改一次順序就重查一次，帳單長在沒有人看的地方。
  * 查不到路的配對沒存：每次重排都為了同一個「這裡沒有路」再付一次錢。
  * 混用來源講成單一來源：三段 Google、一段估算，說成「Google 算的」會讓使用者
    對那個估出來的數字產生它撐不起的信心。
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
import trips  # noqa: E402
from maps import client, places, routes  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402

LAT = 35.0
WEST, MID, EAST = 135.700, 135.710, 135.760


class FakeProxy:
    """記下每一次呼叫，回預先寫好的答案。真的 transport 永遠不會被叫到。"""

    def __init__(self, matrix_seconds=600, condition="ROUTE_EXISTS"):
        self.calls = []
        self.matrix_seconds = matrix_seconds
        self.condition = condition
        self.places_payload = {"places": []}

    def __call__(self, method, endpoint, *, body=None, headers=None, query=None):
        self.calls.append({"endpoint": endpoint, "body": body, "headers": headers})
        if "computeRouteMatrix" in endpoint:
            cells = []
            for i in range(len(body["origins"])):
                for j in range(len(body["destinations"])):
                    cells.append({
                        "originIndex": i, "destinationIndex": j,
                        "duration": f"{self.matrix_seconds}s",
                        "distanceMeters": 1000, "condition": self.condition,
                    })
            return {"items": cells}
        if "computeRoutes" in endpoint:
            return {"routes": [{"duration": f"{self.matrix_seconds}s",
                                "distanceMeters": 1000,
                                "polyline": {"encodedPolyline": "abc"}}]}
        if "places:searchText" in endpoint or "places" in endpoint:
            return self.places_payload
        return {}

    @property
    def matrix_calls(self):
        return [c for c in self.calls if "computeRouteMatrix" in c["endpoint"]]


class MapsBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-maps-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def setUp(self):
        self.fake = FakeProxy()
        self._real_proxy = client.proxy
        client.proxy = self.fake
        routes.client.proxy = self.fake
        places.client.proxy = self.fake
        # TempDatabase 把地圖關掉了；這幾個 case 要測開著的路徑，所以就地打開，
        # 但 transport 已經是假的 —— 開關與帳單在這裡是分開的兩件事。
        self._real_enabled = itinerary._maps_enabled
        itinerary._maps_enabled = lambda: True
        self._real_configured = client.configured
        client.configured = lambda: True
        # 同一個 class 共用一份 DB，路線快取會跨 case 殘留 —— 前一個 case 存下的
        # ROUTE_NOT_FOUND 會讓後一個拿到估算值而不是 Google 值。各自乾淨。
        from database import get_session
        from maps.models import MapsRouteCache
        with get_session() as session:
            session.query(MapsRouteCache).delete()
            session.commit()

    def tearDown(self):
        client.proxy = self._real_proxy
        routes.client.proxy = self._real_proxy
        places.client.proxy = self._real_proxy
        itinerary._maps_enabled = self._real_enabled
        client.configured = self._real_configured


class OpeningHoursConversion(unittest.TestCase):
    """Google 週日 = 0，Python 週一 = 0。這個偏移只轉一次，就在 places.py。"""

    def test_google_sunday_zero_becomes_python_monday_zero(self):
        payload = {"regularOpeningHours": {"periods": [
            {"open": {"day": 1, "hour": 9, "minute": 0},
             "close": {"day": 1, "hour": 17, "minute": 30}},   # Google 週一
            {"open": {"day": 0, "hour": 10, "minute": 0},
             "close": {"day": 0, "hour": 16, "minute": 0}},    # Google 週日
        ]}}
        hours = json.loads(places.opening_hours(payload))
        # 週一（Python 0）與週日（Python 6）有開，其餘公休。
        self.assertEqual(hours["periods"]["0"], [["09:00", "17:30"]])
        self.assertEqual(hours["periods"]["6"], [["10:00", "16:00"]])
        self.assertEqual(hours["closed_weekdays"], [1, 2, 3, 4, 5])

    def test_the_24_hour_encoding_is_not_read_as_closed_six_days(self):
        """Google 對全天候營業的地方回一個沒有 close 的 period，day 固定是 0。

        這份 payload 是 2026-08-24 從 Places API 對「京都 八坂神社」實際拿到的。
        照「periods 裡沒出現就是公休」去讀，會變成「只有週日有開」—— 然後排程把
        使用者指名要去的神社從星期六靜靜踢掉，畫面上完全看不出發生過什麼事。
        這個 case 就是那次事故。
        """
        payload = {"regularOpeningHours": {
            "openNow": True,
            "periods": [{"open": {"day": 0, "hour": 0, "minute": 0}}],
            "weekdayDescriptions": ["星期一: 24 小時營業"] * 7,
        }}
        hours = json.loads(places.opening_hours(payload))
        self.assertNotIn("closed_weekdays", hours)
        self.assertTrue(hours["always_open"])
        for weekday in range(7):
            self.assertEqual(hours["periods"][str(weekday)], [["00:00", "23:59"]])

    def test_a_real_closed_day_is_still_detected(self):
        """修掉 24 小時的誤判，不可以順手把真的公休日也放過去。"""
        periods = [{"open": {"day": d, "hour": 9, "minute": 0},
                    "close": {"day": d, "hour": 18, "minute": 0}}
                   for d in (0, 1, 3, 4, 5, 6)]        # Google 週二（day=2）缺席
        hours = json.loads(places.opening_hours({"regularOpeningHours": {"periods": periods}}))
        self.assertEqual(hours["closed_weekdays"], [1])   # Python 週二 = 1

    def test_past_midnight_closing_stays_on_the_opening_day(self):
        """18:00–02:00 對排程來說是「那天 18:00 之後都開著」。"""
        hours = json.loads(places.opening_hours({"regularOpeningHours": {"periods": [
            {"open": {"day": 5, "hour": 18, "minute": 0},
             "close": {"day": 6, "hour": 2, "minute": 0}}]}}))
        self.assertEqual(hours["periods"]["4"], [["18:00", "23:59"]])   # Google 週五 → Python 4

    def test_no_periods_means_unknown_not_closed(self):
        """沒有資料要回 None（不知道），不是空的營業時間（全年無休或全年公休）。"""
        self.assertIsNone(places.opening_hours({}))
        self.assertIsNone(places.opening_hours({"regularOpeningHours": {"periods": []}}))


class ExpectedName(MapsBase):
    def test_a_miss_says_so_instead_of_offering_a_lookalike(self):
        """skill 第 6 條。找不到跟找到了別家，從使用者那邊看起來一模一樣。"""
        self.fake.places_payload = {"places": [{
            "id": "ChIJ_other", "displayName": {"text": "另一家拉麵"},
            "formattedAddress": "京都市", "location": {"latitude": LAT, "longitude": WEST},
        }]}
        result = places.search("一蘭拉麵 京都", expected_name="一蘭拉麵")
        self.assertFalse(result["expected_name_found"])
        self.assertIn("沒有找到", result["name_note"])
        self.assertIn("不要把它們的地址", result["name_note"])


class RouteCache(MapsBase):
    def test_a_second_identical_matrix_costs_nothing(self):
        points = [(LAT, WEST), (LAT, MID)]
        routes.matrix(points, "WALK")
        first = len(self.fake.matrix_calls)
        routes.matrix(points, "WALK")
        self.assertEqual(len(self.fake.matrix_calls), first,
                         "第二次應該全部命中快取，一次呼叫都不該送出去")

    def test_adding_one_point_still_costs_exactly_one_call(self):
        """加一個點是一次呼叫，不是為每個新配對各叫一次。

        刻意不斷言「矩形有變小」：加一個點缺的是散在四處的 2n 對，推導出來的矩形
        通常就是整張。而 Composio 按呼叫次數計價，拆小反而虧 —— 見 routes.py 開頭。
        """
        a, b, c = (LAT, WEST), (LAT, MID), (LAT, 135.705)
        routes.matrix([a, b], "WALK")
        self.fake.calls.clear()
        result = routes.matrix([a, b, c], "WALK")

        self.assertEqual(len(self.fake.matrix_calls), 1)
        self.assertEqual(len(result), 6, "三個點的六個方向都要有值（含快取來的）")

    def test_route_not_found_is_cached_too(self):
        """查不到也要存。不存的話每次重排都為了同一個「沒有路」再付一次錢。"""
        self.fake.condition = "ROUTE_NOT_FOUND"
        points = [(LAT, WEST), (LAT, EAST)]
        routes.matrix(points, "DRIVE")
        self.fake.calls.clear()
        result = routes.matrix(points, "DRIVE")
        self.assertEqual(self.fake.matrix_calls, [], "查不到的配對也該命中快取")
        self.assertEqual(result, {}, "ROUTE_NOT_FOUND 不該被當成一段可用的路")


class ModeSplit(MapsBase):
    def test_walk_and_drive_go_in_separate_matrices(self):
        """一次矩陣只能有一種交通方式。近的用走的、遠的用開的，各算各的。"""
        nodes = [(LAT, WEST), (LAT, MID), (LAT, EAST)]
        itinerary._leg_table(nodes, None)
        modes = {c["body"]["travelMode"] for c in self.fake.matrix_calls}
        self.assertEqual(modes, {"WALK", "DRIVE"})


class Basis(MapsBase):
    def test_real_legs_are_marked_google(self):
        table, _ = itinerary._leg_table([(LAT, WEST), (LAT, MID)], None)
        self.assertEqual(table[(0, 1)]["basis"], "google")
        self.assertEqual(table[(0, 1)]["minutes"], 10)   # 600 秒

    def test_a_pair_google_cannot_route_falls_back_to_an_estimate(self):
        self.fake.condition = "ROUTE_NOT_FOUND"
        table, _ = itinerary._leg_table([(LAT, WEST), (LAT, MID)], None)
        self.assertEqual(table[(0, 1)]["basis"], "estimated")

    def test_drive_legs_say_they_are_not_transit_times(self):
        """開車時間絕不假裝成搭車時間。京都的公車常常比開車慢。"""
        _, notes = itinerary._leg_table([(LAT, WEST), (LAT, EAST)], None)
        self.assertTrue(any("開車時間" in n for n in notes), notes)
        # 使用者看的是行程，不是我們的整合狀態；而且這句話會經過 escapeHtml。
        self.assertFalse(any("auth config" in n or "**" in n for n in notes), notes)

    def test_mixed_sources_are_called_mixed(self):
        self.assertEqual(itinerary._basis_of([
            {"leg_in": {"basis": "google"}}, {"leg_in": {"basis": "estimated"}}]), "mixed")
        self.assertEqual(itinerary._basis_of([{"leg_in": {"basis": "google"}}]), "google")
        self.assertIsNone(itinerary._basis_of([{"leg_in": None}]))


class TheScreenTellsTheTruthAboutItsData(MapsBase):
    """畫面上那句「這些數字哪來的」必須跟資料一致。

    這句話原本是寫死的「移動時間是估算值」。接上 Google 之後它還在說謊，而使用者
    沒有辦法分辨 —— **一個對真實數字說「這是估算」的畫面，比沒有說明更糟**，
    因為他會因此不信任正確的資料。

    第二次踩到同一件事：`plan()` 裡的 basis 是另一份計算，只會回 estimated/None，
    於是整份行程顯示成「還沒算過移動時間」，而畫面上每一段都有時間。
    同一個概念算兩次就會這樣，所以現在兩邊都走 `_basis_of`。
    """

    def _osaka_day(self):
        trip = trips.create("TPE", "KIX", "2027-04-10", "2027-04-12", name="測試")
        itinerary.ensure_days(trip["id"])
        itinerary.add_item(trip["id"], "A", day_index=1, lat=LAT, lon=WEST, dwell_min=30)
        itinerary.add_item(trip["id"], "B", day_index=1, lat=LAT, lon=MID, dwell_min=30)
        itinerary.schedule_day(trip["id"], 1)
        return trip["id"]

    def test_a_reloaded_plan_still_says_google(self):
        plan = itinerary.plan(self._osaka_day())
        self.assertEqual(plan["days"][0]["totals"]["basis"], "google")
        self.assertIn("Google", plan["basis_note"])
        self.assertNotIn("還沒有算過", plan["basis_note"])

    def test_the_note_mentions_the_transit_gap(self):
        """拿不到大眾運輸這件事要出現在使用者眼前，不是只寫在設計文件裡。"""
        plan = itinerary.plan(self._osaka_day())
        self.assertIn("大眾運輸", plan["basis_note"])


class SchedulerUsesRealTimes(MapsBase):
    def test_a_scheduled_day_carries_google_durations(self):
        trip = trips.create("TPE", "KIX", "2027-01-15", "2027-01-17", name="測試")
        itinerary.ensure_days(trip["id"])
        itinerary.add_item(trip["id"], "A", day_index=1, lat=LAT, lon=WEST, dwell_min=30)
        itinerary.add_item(trip["id"], "B", day_index=1, lat=LAT, lon=MID, dwell_min=30)

        result = itinerary.schedule_day(trip["id"], 1)
        second = result["items"][1]
        self.assertEqual(second["leg_in"]["basis"], "google")
        # 09:00 + 30 分停留 + 10 分車程 + 10 分門口緩衝 = 09:50。
        # 緩衝不在 leg 裡（那是 Google 給的數字），另外算成 slack。
        self.assertEqual(second["planned_start"], "09:50")
        self.assertEqual(second["leg_in"]["duration_text"], "10 分")
        self.assertEqual(result["totals"]["slack_min"], itinerary.TRANSITION_MIN)
        self.assertEqual(result["totals"]["basis"], "google")


class TheEnvelope(unittest.TestCase):
    """Composio 上游掛掉也回 HTTP 200，真正的裁決在信封裡 ——
    **而沒有裁決的信封是失敗，不是成功。**

    這條的代價是實付的：2026-08-28 一趟大阪 17 天送了 300 次 searchText，
    每一次都解碼成 `{}`、每一次都記成 `ok=1`、每一個地點都變成「Google 查無」，
    最後交出一份空行程並標成完成。原因就是這裡的預設值是 True。
    """

    def test_a_normal_envelope_still_decodes(self):
        self.assertEqual(
            client._decode({"successful": True, "data": {"places": [1]}}),
            {"places": [1]})

    def test_an_upstream_failure_is_raised(self):
        with self.assertRaises(client.MapsError):
            client._decode({"successful": False, "data": {"message": "nope"}})

    def test_a_bad_status_code_is_raised(self):
        with self.assertRaises(client.MapsError):
            client._decode({"status_code": 403, "data": {}})

    def test_an_envelope_with_no_verdict_is_not_assumed_successful(self):
        """沒有 successful／status_code／data —— 這不是 Composio 的回應格式。

        讀成「上游回了空結果」是猜，而猜錯的代價是使用者拿到一份空行程，
        還以為是自己選的目的地太冷門。
        """
        with self.assertRaises(client.MapsError) as caught:
            client._decode({"detail": "invalid api key"})
        self.assertIn("看不出成功或失敗", str(caught.exception))

    def test_an_error_inside_a_successful_envelope_is_still_an_error(self):
        with self.assertRaises(client.MapsError) as caught:
            client._decode({"successful": True,
                            "data": {"error": {"message": "PERMISSION_DENIED"}}})
        self.assertIn("PERMISSION_DENIED", str(caught.exception))

    def test_a_bare_array_still_decodes(self):
        """computeRouteMatrix 回裸陣列 —— 這條路不准被新的守門員擋掉。"""
        self.assertEqual(client._decode({"items": [{"originIndex": 0}]}),
                         {"items": [{"originIndex": 0}]})

    def test_no_results_is_not_an_error(self):
        """真的查無就是查無 —— 空的 places 是合法答案，不准變成例外。"""
        self.assertEqual(client._decode({"successful": True, "data": {}}), {})


if __name__ == "__main__":
    unittest.main()
