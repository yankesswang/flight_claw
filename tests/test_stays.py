"""住宿：機票那套假設在這裡壞掉的四個地方，各自要有一個測試守著。

這些不是覆蓋率練習。每一個 case 對應 DESIGN-stay.md §1 裡一條「照抄機票邏輯就會
壞、而且壞得很安靜」的假設：

  §1.1  一個城市一個日期的「最低價」是真的但沒用 —— 樣本不足就不該畫帶子
  §1.2  沒有物件身份的價格歷史是垃圾
  §1.3  可免費取消讓「現在買」不是終局，而且多了一個會過期的時鐘
  §1.4  同一間房有五種價格 —— 跨條件比較是這個功能唯一會讓人真的賠錢的錯誤

最後一項是這個檔案裡最重要的測試。
"""

import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cities  # noqa: E402
import database  # noqa: E402

from _dbfixture import TempDatabase, make_flight  # noqa: E402
from stays import advice as stay_advice  # noqa: E402
from stays import providers, scoring  # noqa: E402
from stays import scan as stay_scan  # noqa: E402
from stays import store  # noqa: E402
import stay_api  # noqa: E402


def _track(**over):
    base = {
        "id": "stay:demo:OSA-namba-0:2027-02-04:5:2", "kind": "property",
        "city_code": "OSA", "area_id": "OSA:namba", "property_id": "demo:OSA-namba-0",
        "checkin": "2027-02-04", "checkout": "2027-02-09", "nights": 5,
        "adults": 2, "rooms": 1, "tier_key": store.DEFAULT_TIER,
        "target_nightly": None, "board": "住宿", "flight_id": None, "paused": False,
    }
    base.update(over)
    return base


def _quote(price, *, tax=True, refundable=True, breakfast=False, deadline="2027-01-28"):
    return {
        "price": price, "price_twd": price, "currency": "TWD",
        "tax_included": tax, "refundable": refundable, "breakfast": breakfast,
        "free_cancel_until": deadline if refundable else None,
        "provider": "demo", "is_demo": True, "room_type": "雙人房",
    }


class CrossTermComparison(unittest.TestCase):
    """§1.4 —— 條件不同的兩個價格不是同一個產品。

    這是整個功能唯一一種會讓使用者實際損失金錢的錯誤：拿一個未稅／不可退的報價
    去跟他訂的含稅可退比，喊「可改訂省 NT$2,800」，他照做退掉可退的、訂了不可退的，
    然後總價更高、彈性也沒了。
    """

    def test_differing_refundability_is_not_comparable(self):
        booked = _quote(3900, refundable=True)
        cheaper_but_nonrefundable = _quote(3100, refundable=False)
        self.assertFalse(store.can_compare(cheaper_but_nonrefundable, booked))

    def test_differing_tax_treatment_is_not_comparable(self):
        self.assertFalse(store.can_compare(_quote(3100, tax=False), _quote(3900, tax=True)))

    def test_unknown_terms_never_match_known_ones(self):
        """聚合來源（Hotellook）不講稅與取消條件，所以它的價格不能支撐改訂判斷。"""
        aggregate = {"tax_included": None, "refundable": None, "breakfast": None}
        self.assertFalse(store.can_compare(aggregate, _quote(3900)))
        self.assertFalse(store.can_compare(_quote(3900), aggregate))

    def test_same_terms_are_comparable(self):
        self.assertTrue(store.can_compare(_quote(3100), _quote(3900)))

    def test_rebook_stays_silent_when_terms_differ(self):
        """條件對不上時不能喊 REBOOK —— 這是上面那條規則的實際後果。"""
        booking = {"booked_twd": 3900, "booked_price": 3900, "tax_included": True,
                   "breakfast": False, "free_cancel_until": "2027-01-28"}
        latest = _quote(3000, refundable=False)          # 便宜但不可退
        result = stay_advice.build_stay_advice(
            _track(), latest, [latest], None, booking, today=date(2026, 12, 1))
        self.assertNotEqual(result["action"], stay_advice.REBOOK)
        self.assertIn("條件和你訂的不同", " ".join(result["reasons"]))


class ProviderCapabilityGate(unittest.TestCase):
    """能力宣告是型別，不是註解 —— 沒宣告 free_cancel 的來源不會被拿去做改訂判斷。"""

    def test_hotellook_does_not_claim_cancellation_terms(self):
        from stays.hotellook import HotellookProvider
        self.assertNotIn(providers.FREE_CANCEL, HotellookProvider.capabilities)
        self.assertNotIn(providers.TAX_BREAKDOWN, HotellookProvider.capabilities)

    def test_amadeus_claims_cancellation_terms(self):
        from stays.amadeus import AmadeusProvider
        self.assertIn(providers.FREE_CANCEL, AmadeusProvider.capabilities)

    def test_unknown_capability_is_rejected_at_registration(self):
        class Bogus:
            name = "bogus"
            capabilities = {"teleportation"}
        with self.assertRaises(ValueError):
            providers.register(Bogus())


class ActionVocabulary(unittest.TestCase):
    """§1.3 —— 可免費取消的旅館不是機票，BUY_NOW 是錯的詞。"""

    def setUp(self):
        self.today = date(2026, 12, 1)
        self.booking = {"booked_twd": 3900, "booked_price": 3900, "tax_included": True,
                        "breakfast": False, "free_cancel_until": "2027-01-28"}

    def _advice(self, latest, booking=None, band=None, track=None):
        return stay_advice.build_stay_advice(
            track or _track(), latest, [latest] if latest else [], band, booking,
            today=self.today)

    def test_rebook_when_cheaper_than_booked_and_still_cancellable(self):
        out = self._advice(_quote(3300), self.booking)
        self.assertEqual(out["action"], stay_advice.REBOOK)
        # 省下的是「每晚差 × 晚數 × 房數」，不是單晚的差。
        self.assertEqual(out["savings_twd"], (3900 - 3300) * 5 * 1)

    def test_small_drop_is_not_worth_rebooking(self):
        """2% 的變動在 NT$3,900 上是 NT$78 —— 低於改訂這件事本身的成本。"""
        out = self._advice(_quote(3830), self.booking)
        self.assertEqual(out["action"], stay_advice.HOLD)

    def test_final_call_when_deadline_is_near(self):
        booking = dict(self.booking, free_cancel_until="2026-12-03")
        out = self._advice(_quote(4200), booking)
        self.assertEqual(out["action"], stay_advice.FINAL_CALL)
        self.assertEqual(out["days_to_deadline"], 2)

    def test_hold_beats_book_now_when_refundable(self):
        """可免費取消時「先訂起來」才是對的動作 —— 訂了不代表決定了。"""
        band = {"usable": True, "p25": 3200, "p50": 3600, "p75": 4000}
        out = self._advice(_quote(3100, refundable=True), None, band)
        self.assertEqual(out["action"], stay_advice.HOLD)

    def test_non_refundable_low_price_is_book_now(self):
        band = {"usable": True, "p25": 3200, "p50": 3600, "p75": 4000}
        out = self._advice(_quote(3100, refundable=False), None, band)
        self.assertEqual(out["action"], stay_advice.BOOK_NOW)


class DeadlineCounting(unittest.TestCase):
    """剩幾天不能用 UTC 算 —— 台北凌晨兩點的 UTC 還是前一天，會多報一天。

    FINAL_CALL 的全部價值就是趕在期限之前到，早一天無所謂，晚一天就沒有意義。
    """

    def test_never_overstates_days_remaining(self):
        target = "2027-02-01"
        here = stay_advice._days_until(target, date(2027, 1, 30))
        there = stay_advice._days_until(target, date(2027, 1, 30), city_code="OSA")
        self.assertLessEqual(there, here)

    def test_past_deadline_is_negative(self):
        self.assertLess(stay_advice._days_until("2026-12-01", date(2026, 12, 5)), 0)


class AlertSuppression(unittest.TestCase):
    RULE = {"on_target": True, "on_drop_pct": 8.0, "on_new_low": False,
            "on_rebook": True, "on_cancel_deadline": True, "max_per_day": 1,
            "paused": False, "auto_archive": True}

    def _advice(self, action, confidence="HIGH", **extra):
        return {"action": action, "rank": stay_advice.ACTION_RANK[action],
                "confidence": confidence, "days_to_checkin": 30,
                "days_to_deadline": extra.get("deadline", 2),
                "savings_twd": extra.get("savings"),
                "stats": {"min": 3000, "drop_pct": extra.get("drop")}}

    def test_final_call_ignores_the_daily_cap(self):
        """全 app 唯一一則不受音量上限管的通知 —— 因為它會過期。"""
        out = stay_advice.evaluate_alert(
            _track(), self._advice(stay_advice.FINAL_CALL), self.RULE,
            _quote(3300), sent_today=5)
        self.assertTrue(out["fire"])
        self.assertTrue(out["bypass_cap"])

    def test_low_confidence_stays_silent(self):
        """住宿的價格序列比機票雜，假的「新低」會讓人退掉一個好訂單。"""
        out = stay_advice.evaluate_alert(
            _track(), self._advice(stay_advice.HOLD, confidence="LOW", drop=20),
            self.RULE, _quote(3300))
        self.assertFalse(out["fire"])
        self.assertIn("樣本不足", out["reason"])

    def test_low_confidence_still_allows_rebook(self):
        """改訂是拿現價跟一個已知的訂價比，不是統計推論 —— 不受樣本數限制。"""
        out = stay_advice.evaluate_alert(
            _track(), self._advice(stay_advice.REBOOK, confidence="LOW", savings=2000),
            self.RULE, _quote(3300))
        self.assertTrue(out["fire"])

    def test_repeat_without_a_better_price_is_suppressed(self):
        class Sent:
            tier, price = stay_advice.ACTION_RANK[stay_advice.REBOOK], 3300
        out = stay_advice.evaluate_alert(
            _track(), self._advice(stay_advice.REBOOK, savings=2000), self.RULE,
            _quote(3300), last_alert=Sent())
        self.assertFalse(out["fire"])

    def test_paused_track_never_fires(self):
        out = stay_advice.evaluate_alert(
            _track(paused=True), self._advice(stay_advice.FINAL_CALL), self.RULE,
            _quote(3300))
        self.assertFalse(out["fire"])


class Scoring(unittest.TestCase):
    """§3 —— 硬條件過濾、軟條件評分，而且「查不到」不等於「不符合」。"""

    SPEC = {"budget_nightly": {"max": 4000}, "min_stars": 3, "min_rating": 8.0,
            "must": ["free_cancel"], "nice": ["breakfast"], "avoid": [],
            "location": {"areas": [], "max_walk_min": 12}}

    def _prop(self, **over):
        base = {"id": "demo:x", "name": "X", "stars": 3.5, "rating": 8.6,
                "review_count": 1200, "walk_min": 5, "area_id": "OSA:namba",
                "area_name": "難波", "hub_station": "難波駅"}
        base.update(over)
        return base

    def test_over_budget_is_filtered_not_penalised(self):
        verdict = scoring.hard_filter(self._prop(), _quote(5200), self.SPEC)
        self.assertFalse(verdict["passed"])
        self.assertIn("budget", verdict["codes"])

    def test_unverifiable_condition_passes_and_is_reported(self):
        """沒有來源查得到「私人衛浴」時，不該安靜地把所有候選都濾掉。

        一個標著數字卻點出空清單的篩選器，比沒有篩選器更糟。
        """
        spec = dict(self.SPEC, must=["free_cancel", "private_bath"])
        verdict = scoring.hard_filter(self._prop(), _quote(3200), spec)
        self.assertTrue(verdict["passed"])
        self.assertIn("private_bath", verdict["unverifiable"])

    def test_price_is_scored_by_position_not_absolute_value(self):
        band = {"usable": True, "p25": 3000, "p50": 3500, "p75": 4000}
        cheap = scoring.score(self._prop(), _quote(2900), band, self.SPEC)
        dear = scoring.score(self._prop(), _quote(3900), band, self.SPEC)
        self.assertGreater(cheap["components"]["price"], dear["components"]["price"])

    def test_no_usable_band_means_price_is_not_scored_at_all(self):
        """沒有帶子時價格不進分數，而不是當成 0 分 —— 那會讓整批候選一起沉底。"""
        out = scoring.score(self._prop(), _quote(3200), {"usable": False}, self.SPEC)
        self.assertIsNone(out["components"]["price"])
        self.assertFalse(out["priced_against_band"])

    def test_review_count_discounts_a_thin_rating(self):
        many = scoring.score(self._prop(rating=8.9, review_count=2000), _quote(3200),
                             None, self.SPEC)
        few = scoring.score(self._prop(rating=9.8, review_count=3), _quote(3200),
                            None, self.SPEC)
        self.assertGreater(many["components"]["rating"], few["components"]["rating"])


    def test_rejections_are_summarised_by_condition(self):
        """摘要要數「哪個條件」，不是數每一個價格。使用者需要知道要放寬什麼。"""
        candidates = [
            {"property": self._prop(), "quote": _quote(p)} for p in (5200, 6100, 7300)
        ]
        out = scoring.rank(candidates, None, self.SPEC)
        self.assertEqual(out["results"], [])
        self.assertEqual(out["rejected_reasons"][0]["code"], "budget")
        self.assertEqual(out["rejected_reasons"][0]["count"], 3)


class SearchFilterRequest(unittest.TestCase):
    def test_visible_filters_are_forwarded_as_scoring_overrides(self):
        req = stay_api.StaySearchRequest(
            city="京都", checkin="2027-02-05", nights=4, adults=2,
            budget_nightly=5200, min_rating=9, min_stars=4,
            free_cancel=False, breakfast=True,
        )
        with patch.object(stay_api, "_require_provider"), \
             patch.object(stay_api, "_resolve_city", return_value="UKY"), \
             patch.object(stay_api.scan, "search", return_value={"results": []}) as search:
            stay_api.stay_search(req)
        overrides = search.call_args.kwargs["overrides"]
        self.assertEqual(overrides["budget_nightly"], 5200)
        self.assertEqual(overrides["min_rating"], 9)
        self.assertEqual(overrides["min_stars"], 4)
        self.assertEqual(overrides["must"], ["breakfast"])


class CityLayer(unittest.TestCase):
    """住宿是城市的事，機票是機場的事。少了這層，同一個東京會被查兩次。"""

    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-stay-city-")
        cls.db.start()
        cities.refresh()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()
        cities.refresh()

    def test_multi_airport_cities_collapse(self):
        self.assertEqual(cities.for_airport("NRT"), cities.for_airport("HND"))
        self.assertEqual(cities.for_airport("KIX"), cities.for_airport("ITM"))
        self.assertEqual(sorted(cities.airports_of("TYO")), ["HND", "NRT"])

    def test_airport_is_not_always_in_the_city_you_sleep_in(self):
        """CTS 在千歲，但沒有人住千歲。"""
        self.assertEqual(cities.for_airport("CTS"), "SPK")
        self.assertEqual(cities.name("SPK"), "札幌")

    def test_every_airport_has_a_city(self):
        """漏一個就是那個目的地的住宿功能整個消失，而且只在 console 留一行。"""
        with database.get_session() as session:
            orphans = [a.code for a in session.query(database.Airport).all()
                       if not a.city_code]
        self.assertEqual(orphans, [])

    def test_city_coordinates_are_the_city_not_the_airport(self):
        """用 KIX 的座標找旅館會落在大阪灣裡。"""
        city = cities.coords_of("OSA")
        airport = cities.get("OSA")
        self.assertIsNotNone(city)
        # 大阪市中心與關西機場相距約 40 km；這裡只要確認不是機場那一組數字。
        self.assertNotEqual(round(city[1], 2), 135.24)

    def test_resolve_accepts_names_airports_and_city_codes(self):
        self.assertEqual(cities.resolve("NRT"), ["TYO"])
        self.assertEqual(cities.resolve("TYO"), ["TYO"])
        self.assertIn("TYO", cities.resolve("東京"))

    def test_walking_minutes_separates_near_from_far(self):
        near = cities.walk_minutes(34.6660, 135.5030, "OSA:namba")
        far = cities.walk_minutes(34.7020, 135.4960, "OSA:namba")
        self.assertLess(near, far)


class DemandDrivenScan(unittest.TestCase):
    """§6 —— 住宿沒有全球盲掃版本，需求訊號就是既有的追蹤清單。"""

    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-stay-scan-")
        cls.db.start()
        cities.refresh()
        with database.get_session() as session:
            session.add(make_flight("TPE-KIX-2027-02-04-RT-2027-02-09",
                                    destination="KIX", date="2027-02-04",
                                    return_date="2027-02-09"))
            # 爬蟲快取，不是使用者意圖。把這幾萬列當成需求就是把全世界排回佇列。
            session.add(make_flight("TPE-CDG-2027-02-04-OW", destination="CDG",
                                    date="2027-02-04", return_date="2027-02-20"))
            session.commit()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()
        cities.refresh()

    def test_tracked_flights_become_stay_cells(self):
        cells = stay_scan.demand_cells(today=date(2026, 12, 1))
        keys = {(c.city_code, c.checkin, c.nights) for c in cells}
        self.assertIn(("OSA", "2027-02-04", 5), keys)

    def test_crawler_cache_rows_are_not_demand(self):
        cells = stay_scan.demand_cells(today=date(2026, 12, 1))
        self.assertNotIn("PAR", {c.city_code for c in cells})

    def test_budget_truncation_is_reported_not_silent(self):
        """預算切掉的部分一定要回傳 —— 少幾筆資料跟來源掛掉在畫面上長得一樣。"""
        planned = stay_scan.plan(today=date(2026, 12, 1), budget=0)
        self.assertEqual(planned["queue"], [])
        self.assertGreaterEqual(len(planned["skipped_for_budget"]), 1)

    def test_booked_property_outranks_everything(self):
        booked = stay_scan.Cell(kind=stay_scan.PROPERTY, city_code="OSA",
                                checkin="2027-06-01", nights=3, adults=2, booked=True)
        soon_band = stay_scan.Cell(kind=stay_scan.BAND, city_code="OSA",
                                   checkin="2026-12-05", nights=3, adults=2)
        today = date(2026, 12, 1)
        self.assertLess(stay_scan._priority(booked, today),
                        stay_scan._priority(soon_band, today))

    def test_refresh_interval_tiers(self):
        band = stay_scan.Cell(kind=stay_scan.BAND, city_code="OSA",
                              checkin="2027-06-01", nights=3, adults=2)
        pinned_booked = stay_scan.Cell(kind=stay_scan.PROPERTY, city_code="OSA",
                                       checkin="2027-06-01", nights=3, adults=2,
                                       booked=True)
        # 遠期的價格帶一週一次就夠；已訂的釘選每天都要查，那是還能免費改訂的窗口。
        self.assertEqual(stay_scan.refresh_interval_days(band, 200), 14)
        self.assertEqual(stay_scan.refresh_interval_days(band, 90), 7)
        self.assertEqual(stay_scan.refresh_interval_days(pinned_booked, 200), 1)

    def test_departed_stays_are_not_queued(self):
        cell = stay_scan.Cell(kind=stay_scan.BAND, city_code="OSA",
                              checkin="2026-11-01", nights=3, adults=2)
        due, reason = stay_scan.is_due(cell, today=date(2026, 12, 1))
        self.assertFalse(due)
        self.assertIn("已過", reason)


class PropertyContentQuality(unittest.TestCase):
    """Rich content must not turn Booking UI templates into user evidence."""

    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-stay-content-")
        cls.db.start()
        cities.refresh()
        cls.property_id = store.upsert_property(providers.Property(
            provider="demo", provider_id="content-quality", name="Content Hotel",
            city_code="UKY"))

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()
        cities.refresh()

    def test_translation_placeholders_are_rejected(self):
        store.save_property_content(self.property_id, {
            "reviews": ["{name_of_list}", "房間寬敞乾淨，而且距離京都車站很近。"],
        })
        content = store.get_property_content(self.property_id)
        self.assertEqual(content["reviews"], ["房間寬敞乾淨，而且距離京都車站很近。"])
        self.assertEqual(content["reviews_rejected"], 1)

    def test_detail_coordinates_are_persisted_for_maps(self):
        store.update_property_coordinates(self.property_id, 34.982511, 135.760489)
        prop = store.get_property(self.property_id)
        self.assertAlmostEqual(prop["lat"], 34.982511)
        self.assertAlmostEqual(prop["lon"], 135.760489)


class BandThreshold(unittest.TestCase):
    """§1.1 —— 四間旅館撐不起一條四分位帶。"""

    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-stay-band-")
        cls.db.start()
        cities.refresh()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()
        cities.refresh()

    def test_thin_band_is_stored_but_not_drawable(self):
        thin = providers.build_band("OSA", "2027-02-04", 5, 2, store.DEFAULT_TIER,
                                    [3000, 3200, 3400], "TWD", "demo")
        self.assertFalse(store.record_band(thin)["usable"])

    def test_full_band_is_drawable_and_ordered(self):
        prices = list(range(2000, 6000, 200))
        band = providers.build_band("OSA", "2027-03-04", 5, 2, store.DEFAULT_TIER,
                                    prices, "TWD", "demo")
        stored = store.record_band(band)
        self.assertTrue(stored["usable"])
        self.assertLessEqual(stored["p25"], stored["p50"])
        self.assertLessEqual(stored["p50"], stored["p75"])

    def test_band_is_not_a_minimum(self):
        """一張青旅床位不是「大阪 2/4 的價格」。P25 必須高於那個離群值。"""
        band = providers.build_band("OSA", "2027-04-04", 5, 2, store.DEFAULT_TIER,
                                    [450] + [3000] * 20, "TWD", "demo")
        self.assertGreater(band.p25, 450)


class DigestAllocation(unittest.TestCase):
    """§9 —— 日報仍然只有一則，而有截止日的那則一定進得去。"""

    def setUp(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import daily_check
        self.dc = daily_check

    def test_final_call_survives_a_busy_flight_night(self):
        flights = [{"tier": 3, "tag": f"f{i}"} for i in range(6)]
        stays = [{"tier": 4, "tag": "⏳", "bypass_cap": True},
                 {"tier": 1, "tag": "📉"}]
        shown_f, shown_s = self.dc._allocate(flights, stays)
        self.assertIn("⏳", [s["tag"] for s in shown_s])
        self.assertLessEqual(len(shown_f) + len(shown_s), self.dc._MAX_ALERTS)

    def test_unused_slots_flow_to_the_other_side(self):
        shown_f, shown_s = self.dc._allocate(
            [{"tier": 3, "tag": "f"}],
            [{"tier": 1, "tag": f"s{i}"} for i in range(3)])
        self.assertEqual(len(shown_s), 3)

    def test_no_stays_means_flights_get_every_slot(self):
        shown_f, shown_s = self.dc._allocate(
            [{"tier": 3, "tag": f"f{i}"} for i in range(8)], [])
        self.assertEqual(len(shown_f), self.dc._MAX_ALERTS)
        self.assertEqual(shown_s, [])


if __name__ == "__main__":
    unittest.main()
