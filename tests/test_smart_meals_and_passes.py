"""Tests for P0-6 Smart Meals, Restaurant Guides, Tabelog test guard, and P1-9 Transit Passes."""

import json
import sys
import time
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import database  # noqa: E402
import itinerary  # noqa: E402
import itinerary_meals  # noqa: E402
import itinerary_models  # noqa: E402
import restaurant_guides  # noqa: E402
import routes_itinerary  # noqa: E402
import tabelog  # noqa: E402
import transit_passes  # noqa: E402
import trips  # noqa: E402
from database import get_session  # noqa: E402
from itinerary_models import ItineraryDay, ItineraryLeg, RestaurantGuide  # noqa: E402
from maps import client, places  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402

LAT, LON = 35.0037, 135.7785  # 八坂神社一帶


def make_place(
    name: str,
    *,
    place_id: str | None = None,
    rating: float = 4.3,
    count: int = 800,
    price: str = "PRICE_LEVEL_MODERATE",
    primary_type: str = "餐廳",
    types: tuple[str, ...] = ("restaurant", "food", "point_of_interest"),
    lat: float = LAT,
    lon: float = LON,
    hours_json: str | None = None,
    summary: str = "",
):
    out = {
        "id": place_id or f"ChIJ_{name}",
        "displayName": {"text": name},
        "formattedAddress": "京都市東山區",
        "types": list(types),
        "location": {"latitude": lat, "longitude": lon},
        "rating": rating,
        "userRatingCount": count,
        "primaryTypeDisplayName": {"text": primary_type},
        "priceLevel": price,
    }
    if summary:
        out["editorialSummary"] = {"text": summary}
    if hours_json is not None:
        # maps_places.search stores raw Google periods in place_payload, or tests may pass pre-parsed hours_json.
        pass
    return out


class SmartMealsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-smart-meals-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def setUp(self):
        self.results: list[dict] = []
        self._real = (client.proxy, client.configured, tabelog.enrich)
        client.configured = lambda: True
        client.proxy = self._fake_proxy
        places.client.proxy = self._fake_proxy
        tabelog.enrich = lambda candidates, pref, area_name: {
            "matched": 0, "area": None, "top": [],
        }

    def tearDown(self):
        client.proxy, client.configured, tabelog.enrich = self._real
        places.client.proxy = self._real[0]

    def _fake_proxy(self, method, endpoint, *, body=None, headers=None, query=None):
        if "searchText" in endpoint:
            return {"places": self.results}
        if "computeRouteMatrix" in endpoint:
            return {"items": []}
        return {}

    def test_tabelog_fail_closed_in_test_mode(self):
        t0 = time.monotonic()
        self.assertIsNone(tabelog._get("/kyoto/A2601/rstLst/?SrtT=rt"))
        self.assertIsNone(tabelog._fetch_browser("https://tabelog.com/kyoto/"))
        self.assertLess(time.monotonic() - t0, 0.5)

    def test_corridor_detour_prefers_on_route_restaurant_when_next_stop_exists(self):
        trip = trips.create("TPE", "KIX", "2027-04-02", "2027-04-03", name="走廊測試")
        itinerary.ensure_days(trip["id"])
        # Stop 1 (prev): 09:00-10:30 at (35.000, 135.760)
        itinerary.add_item(trip["id"], "起點景點", day_index=1, lat=35.000, lon=135.760, dwell_min=90)
        # Stop 2 (next): after lunch, east at (35.000, 135.784) (~2.2 km east)
        itinerary.add_item(trip["id"], "下午景點", day_index=1, lat=35.000, lon=135.784, dwell_min=90)
        itinerary.schedule_day(trip["id"], 1, optimise=False)

        # Both restaurants are ~1.1 km from Stop 1, same rating & count:
        # - 順路店 is halfway toward Stop 2 (detour ~ 0m)
        # - 反向繞路店 is 1.1 km west, opposite Stop 2 (detour ~ 2.2 km)
        self.results = [
            make_place("反向繞路店", rating=4.3, count=800, lat=35.000, lon=135.748),
            make_place("順路店", rating=4.3, count=800, lat=35.000, lon=135.772),
        ]
        out = itinerary_meals.options(trip["id"], day_index=1, slot="lunch")
        lunch = out["meals"][0]
        self.assertIsNotNone(lunch["next_stop"])
        cands = {c["name"]: c for c in lunch["candidates"]}
        self.assertTrue(cands["順路店"]["walk"]["corridor"])
        self.assertLess(
            cands["順路店"]["walk"]["detour_metres"],
            cands["反向繞路店"]["walk"]["detour_metres"],
        )
        self.assertEqual(lunch["candidates"][0]["name"], "順路店")

        # Without next_stop, detour cleanly falls back to prior-stop walk distance
        trip2 = trips.create("TPE", "KIX", "2027-04-04", "2027-04-05", name="無下一站")
        itinerary.ensure_days(trip2["id"])
        itinerary.add_item(trip2["id"], "唯一景點", day_index=1, lat=35.000, lon=135.760, dwell_min=90)
        itinerary.schedule_day(trip2["id"], 1, optimise=False)
        out2 = itinerary_meals.options(trip2["id"], day_index=1, slot="lunch")
        cand = out2["meals"][0]["candidates"][0]
        self.assertFalse(cand["walk"]["corridor"])
        self.assertEqual(cand["walk"]["detour_metres"], cand["walk"]["metres"])

    def test_hours_and_last_order_prefilter_drops_closed_and_late_venues(self):
        # 2027-04-02 is Friday -> weekday() == 4; Google Sunday=0 -> Friday=5
        trip = trips.create("TPE", "KIX", "2027-04-02", "2027-04-03", name="營業測試")
        itinerary.ensure_days(trip["id"])
        itinerary.add_item(trip["id"], "八坂神社", day_index=1, lat=LAT, lon=LON, dwell_min=90)
        itinerary.schedule_day(trip["id"], 1, optimise=False)

        open_place = make_place("正常營業午餐店")
        open_place["regularOpeningHours"] = {
            "periods": [
                {"open": {"day": 5, "hour": 11, "minute": 0},
                 "close": {"day": 5, "hour": 14, "minute": 30}},
            ]
        }
        closed_friday = make_place("週五公休店")
        closed_friday["regularOpeningHours"] = {
            "periods": [
                # Only open Saturday (Google day=6), so Friday is closed_weekdays
                {"open": {"day": 6, "hour": 11, "minute": 0},
                 "close": {"day": 6, "hour": 15, "minute": 0}},
            ]
        }
        dinner_only = make_place("晚餐限定居酒屋")
        dinner_only["regularOpeningHours"] = {
            "periods": [
                {"open": {"day": 5, "hour": 17, "minute": 30},
                 "close": {"day": 5, "hour": 23, "minute": 0}},
            ]
        }
        past_last_order = make_place("快打烊麵包店")
        past_last_order["regularOpeningHours"] = {
            "periods": [
                {"open": {"day": 5, "hour": 8, "minute": 0},
                 "close": {"day": 5, "hour": 11, "minute": 50}},
            ]
        }
        unknown_hours = make_place("未知營業時間店")

        self.results = [open_place, closed_friday, dinner_only, past_last_order, unknown_hours]
        out = itinerary_meals.options(trip["id"], day_index=1, slot="lunch")
        lunch = out["meals"][0]
        names = [c["name"] for c in lunch["candidates"]]
        self.assertIn("正常營業午餐店", names)
        self.assertIn("未知營業時間店", names)
        self.assertNotIn("週五公休店", names)
        self.assertNotIn("晚餐限定居酒屋", names)
        self.assertNotIn("快打烊麵包店", names)
        self.assertEqual(lunch["filtered_closed"], 3)

    def test_multiday_cuisine_diversity_penalty_and_signature_dish_boost(self):
        trip = trips.create("TPE", "KIX", "2027-04-02", "2027-04-04", name="京都美食")
        itinerary.ensure_days(trip["id"])
        for d in (1, 2):
            with get_session() as session:
                day_row = session.query(ItineraryDay).filter(
                    ItineraryDay.trip_id == trip["id"],
                    ItineraryDay.day_index == d,
                ).one()
                day_row.area_json = json.dumps({"name": "京都東山", "kind": "base"}, ensure_ascii=False)
                session.commit()
            itinerary.add_item(trip["id"], f"神社{d}", day_index=d, lat=LAT, lon=LON, dwell_min=90)

        # Day 1 already has a ramen lunch scheduled
        itinerary.add_item(
            trip["id"], "第一天拉麵", day_index=1, kind="food", meal_slot="lunch",
            lat=LAT, lon=LON, dwell_min=60,
            place_payload={"primary_type": "拉麵店"},
        )
        itinerary.schedule_all(trip["id"], optimise=False)

        # Day 2 candidates: identical rating/count, one is ramen (same cuisine as Day 1),
        # one is Kyoto signature yudofu/kaiseki ("京湯豆腐 順正")
        self.results = [
            make_place("第二天拉麵", rating=4.4, count=800, primary_type="拉麵店"),
            make_place(
                "南禪寺 順正 湯豆腐", rating=4.4, count=800,
                primary_type="日本料理", summary="京都名物湯豆腐老舖",
            ),
        ]
        out = itinerary_meals.options(trip["id"], day_index=2, slot="lunch")
        cands = {c["name"]: c for c in out["meals"][0]["candidates"]}
        self.assertGreater(cands["第二天拉麵"]["diversity_penalty"], 0.0)
        self.assertEqual(cands["南禪寺 順正 湯豆腐"]["signature_match"], "京湯豆腐")
        self.assertEqual(out["meals"][0]["candidates"][0]["name"], "南禪寺 順正 湯豆腐")

    def test_google_vs_tabelog_divergence_and_booking_alerts(self):
        trip = trips.create("TPE", "KIX", "2027-04-02", "2027-04-03", name="京都雙平台")
        itinerary.ensure_days(trip["id"])
        itinerary.add_item(trip["id"], "祇園", day_index=1, lat=LAT, lon=LON, dwell_min=90)
        itinerary.schedule_day(trip["id"], 1, optimise=False)

        def fake_tabelog_enrich(candidates, pref, area_name):
            for c in candidates:
                if c["name"] == "觀光客洗分店":
                    c["tabelog"] = {
                        "name": "觀光客洗分店", "score": 3.05, "review_count": 40,
                        "genre": "カフェ", "awards": [], "cautions": [],
                    }
                elif c["name"] == "在地隱世名店":
                    c["tabelog"] = {
                        "name": "在地隱世名店", "score": 3.75, "review_count": 620,
                        "genre": "うどん", "awards": ["うどん WEST 百名店 2025"],
                        "cautions": ["予約不可"], "reserve": "予約不可",
                    }
                elif c["name"] == "予約制懐石":
                    c["tabelog"] = {
                        "name": "予約制懐石", "score": 3.68, "review_count": 310,
                        "genre": "懐石・会席料理", "awards": [],
                        "cautions": ["完全予約制"], "reserve": "完全予約制",
                    }
            return {"matched": 3, "area": "祇園", "top": []}

        tabelog.enrich = fake_tabelog_enrich
        self.results = [
            make_place("觀光客洗分店", rating=4.6, count=1200, primary_type="咖啡廳"),
            make_place("在地隱世名店", rating=4.0, count=140, primary_type="烏龍麵店"),
            make_place("予約制懐石", rating=4.3, count=200, primary_type="日本料理"),
        ]
        out = itinerary_meals.options(trip["id"], day_index=1, slot="lunch")
        meal = out["meals"][0]
        by_name = {c["name"]: c for c in meal["candidates"]}

        self.assertEqual(by_name["觀光客洗分店"]["divergence"]["kind"], "tourist_trap")
        self.assertEqual(by_name["在地隱世名店"]["divergence"]["kind"], "local_gem")
        self.assertGreater(by_name["在地隱世名店"]["score"], by_name["觀光客洗分店"]["score"])

        # Structured booking alerts
        self.assertEqual(by_name["予約制懐石"]["booking_difficulty"], "hard")
        self.assertTrue(by_name["予約制懐石"]["booking_alert"]["requires_reservation"])
        self.assertGreaterEqual(by_name["在地隱世名店"]["queue_estimate_min"], 40)
        self.assertFalse(by_name["在地隱世名店"]["booking_alert"]["requires_reservation"])
        self.assertTrue(meal["booking_alerts"])

        # Picking a hard-to-book restaurant also returns booking_alert & surfaces via trip scanner
        picked = itinerary_meals.pick(trip["id"], 1, "lunch", by_name["予約制懐石"]["place_id"])
        self.assertEqual(picked["booking_difficulty"], "hard")
        trip_alerts = itinerary_meals.booking_alerts_for_trip(trip["id"])
        self.assertTrue(any(a["name"] == "予約制懐石" for a in trip_alerts))

    def test_michelin_bib_csv_and_catchtable_cache_and_test_guard(self):
        rows = restaurant_guides.load_michelin_bib()
        self.assertGreaterEqual(len(rows), 30)
        cities_present = {r["city_code"] for r in rows}
        self.assertTrue({"UKY", "OSA", "TYO", "SEL", "TPE", "BKK", "SIN"}.issubset(cities_present))

        # Test mode guard blocks CatchTable network calls when fetcher=None
        self.assertEqual(restaurant_guides.lookup_catchtable("SEL", "갈비"), [])

        # Fetcher populates SQLite restaurant_guides table and subsequent call uses cache
        calls = []

        def fake_fetcher(city_code, query):
            calls.append((city_code, query))
            return [{
                "id": "ct:SEL:born-and-bred",
                "name": "본앤브레드",
                "name_local": "Born and Bred",
                "cuisine": "yakiniku_bbq",
                "award": "CatchTable 熱門訂位",
                "booking_difficulty": "hard",
                "url": "https://www.catchtable.net/shop/bornandbred",
                "lat": 37.561,
                "lon": 127.035,
            }]

        first = restaurant_guides.lookup_catchtable("SEL", fetcher=fake_fetcher)
        self.assertEqual(len(first), 1)
        self.assertEqual(len(calls), 1)

        # Second call with fetcher=None reads directly from SQLite cache
        cached = restaurant_guides.lookup_catchtable("SEL", fetcher=None)
        self.assertEqual(len(cached), 1)
        self.assertEqual(cached[0]["name_local"], "Born and Bred")

        # Michelin Bib Gourmand enrichment matches Kyoto candidate and persists in DB
        cands = [{"name": "ぎょうざ歩兵", "lat": 35.0049, "lon": 135.7745}]
        info = restaurant_guides.enrich_candidates(cands, "KIX", area_name="祇園")
        self.assertEqual(info["city_code"], "UKY")
        self.assertEqual(info["matched"], 1)
        self.assertEqual(cands[0]["guide"]["award"], "Bib Gourmand")
        with get_session() as session:
            db_row = session.get(RestaurantGuide, "mb:uky:hohei")
            self.assertIsNotNone(db_row)


class TransitPassesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-passes-")
        cls.db.start()
        app = FastAPI()
        app.include_router(routes_itinerary.router)
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def test_jr_passes_csv_loaded(self):
        passes = transit_passes.load_passes()
        ids = {p["id"] for p in passes}
        self.assertTrue({
            "jr_kansai_1d", "jr_kansai_hiroshima_5d", "jr_tokyo_wide_3d",
            "hokuriku_arch_7d", "kansai_thru_3d", "icoca_suica_payg",
        }.issubset(ids))

    def test_kansai_hiroshima_pass_breaks_even_with_excursion_and_transfers(self):
        trip = trips.create("TPE", "KIX", "2027-05-10", "2027-05-14", name="關西廣島五日")
        itinerary.ensure_days(trip["id"])
        # Day 1-5: Osaka base, Day 2 Hiroshima excursion, Day 3 Himeji excursion
        with get_session() as session:
            days = {
                d.day_index: d
                for d in session.query(ItineraryDay).filter(ItineraryDay.trip_id == trip["id"]).all()
            }
            days[1].area_json = json.dumps({"name": "大阪難波", "kind": "base"}, ensure_ascii=False)
            days[2].area_json = json.dumps(
                {"name": "廣島・宮島", "kind": "excursion", "one_way_min": 95},
                ensure_ascii=False,
            )
            days[3].area_json = json.dumps(
                {"name": "姬路城", "kind": "excursion", "one_way_min": 65},
                ensure_ascii=False,
            )
            days[4].area_json = json.dumps(
                {"name": "京都", "kind": "excursion", "one_way_min": 30},
                ensure_ascii=False,
            )
            days[5].area_json = json.dumps({"name": "大阪梅田", "kind": "base"}, ensure_ascii=False)
            session.add(ItineraryLeg(
                trip_id=trip["id"], day_index=1, seq=1,
                from_item_id=None, to_item_id=1, travel_mode="TRANSIT",
                distance_meters=5000, duration_seconds=900,
                duration_text="15 分", distance_text="5.0 公里", basis="estimated",
            ))
            session.commit()

        res = transit_passes.calculate(trip["id"])
        self.assertGreater(res["baseline_total_jpy"], 20000)
        self.assertIsNotNone(res["recommended_pass"])
        kh = next(p for p in res["passes"] if p["id"] == "jr_kansai_hiroshima_5d")
        self.assertTrue(kh["break_even"])
        self.assertEqual(kh["verdict"], "buy")
        self.assertGreater(kh["net_savings_jpy"], 5000)

        # HTTP endpoint matches calculator output
        resp = self.client.get(f"/api/trips/{trip['id']}/transit-passes")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["recommended_pass"]["id"], res["recommended_pass"]["id"])

    def test_short_city_trip_does_not_break_even_on_expensive_jr_passes(self):
        trip = trips.create("TPE", "KIX", "2027-06-01", "2027-06-03", name="大阪三日市區")
        itinerary.ensure_days(trip["id"])
        with get_session() as session:
            for d in session.query(ItineraryDay).filter(ItineraryDay.trip_id == trip["id"]).all():
                d.area_json = json.dumps({"name": "大阪心齋橋", "kind": "base"}, ensure_ascii=False)
            session.add(ItineraryLeg(
                trip_id=trip["id"], day_index=2, seq=1,
                from_item_id=None, to_item_id=1, travel_mode="TRANSIT",
                distance_meters=3500, duration_seconds=720,
                duration_text="12 分", distance_text="3.5 公里", basis="estimated",
            ))
            session.commit()

        res = transit_passes.calculate(trip["id"])
        self.assertIsNone(res["recommended_pass"])
        kh = next(p for p in res["passes"] if p["id"] == "jr_kansai_hiroshima_5d")
        self.assertFalse(kh["break_even"])
        self.assertEqual(kh["verdict"], "skip")
        self.assertLess(kh["net_savings_jpy"], 0)
        self.assertIn("ICOCA", res["verdict_summary"])

    def test_tool_specs_and_404_route(self):
        self.assertEqual(len(transit_passes.TOOL_SPECS), 1)
        spec = transit_passes.TOOL_SPECS[0]
        self.assertEqual(spec["schema"]["function"]["name"], "compare_transit_passes")
        self.assertFalse(spec["mutating"])
        self.assertIn("試算", spec["label"]({"trip_id": "abc"}))

        trip = trips.create("TPE", "NRT", "2027-07-01", "2027-07-04", name="東京富士山")
        itinerary.ensure_days(trip["id"])
        with get_session() as session:
            d2 = session.query(ItineraryDay).filter(
                ItineraryDay.trip_id == trip["id"], ItineraryDay.day_index == 2,
            ).one()
            d2.area_json = json.dumps(
                {"name": "河口湖", "kind": "excursion", "one_way_min": 115},
                ensure_ascii=False,
            )
            session.commit()
        tool_out = spec["impl"](trip_id=trip["id"])
        self.assertEqual(tool_out["trip_id"], trip["id"])
        self.assertTrue(any(p["id"] == "jr_tokyo_wide_3d" for p in tool_out["passes"]))

        missing = self.client.get("/api/trips/nonexistent-trip-xyz/transit-passes")
        self.assertEqual(missing.status_code, 404)


if __name__ == "__main__":
    unittest.main()
