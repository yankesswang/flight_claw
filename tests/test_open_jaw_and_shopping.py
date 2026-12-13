"""Tests for P1-1 (Open-Jaw & Multi-City), P1-6 (Shopping Wishlist), and P2-1 (Smart Packing & Baggage)."""

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cities  # noqa: E402
import climate  # noqa: E402
import database  # noqa: E402
import itinerary  # noqa: E402
import itinerary_agent  # noqa: E402
import itinerary_areas  # noqa: E402
import itinerary_stays  # noqa: E402
import preflight  # noqa: E402
import routes_shopping  # noqa: E402
import routes_trip  # noqa: E402
import trip_bookings  # noqa: E402
import trip_cost  # noqa: E402
import trip_models  # noqa: E402
import trip_shopping  # noqa: E402
import trips  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from _dbfixture import TempDatabase, add_price, make_flight  # noqa: E402


class OpenJawAndMultiCityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-openjaw-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def test_open_jaw_fare_estimate_and_trip_cost(self):
        now = datetime.now(timezone.utc)
        with database.get_session() as session:
            f_out = make_flight("TPE-NRT-2027-05-01-OW", origin="TPE", destination="NRT", date="2027-05-01")
            f_ret = make_flight("KIX-TPE-2027-05-07-OW", origin="KIX", destination="TPE", date="2027-05-07")
            session.add_all([f_out, f_ret])
            session.flush()
            add_price(session, f_out.id, 6500, now, booking_url=None)
            add_price(session, f_ret.id, 5800, now, booking_url=None)
            session.commit()

        est = trip_cost.open_jaw_fare_estimate("TPE", "NRT", "KIX", "2027-05-01", "2027-05-07")
        self.assertIsNotNone(est)
        self.assertEqual(est["twd"], 12300)
        self.assertEqual(est["basis"], "legs")
        self.assertIn("Open-Jaw", est["basis_label"])

        trip = trips.create(
            "TPE", "NRT", "2027-05-01", "2027-05-07",
            open_jaw_return_origin="KIX",
            multi_city=[
                {"city_code": "TYO", "checkin": "2027-05-01", "checkout": "2027-05-04"},
                {"city_code": "OSA", "checkin": "2027-05-04", "checkout": "2027-05-07"},
            ],
            adults=2,
        )
        self.addCleanup(trips.delete, trip["id"])
        self.assertEqual(trip["trip_type"], "open_jaw")
        self.assertEqual(trip["open_jaw_return_origin"], "KIX")
        self.assertEqual(len(trip["multi_city"]), 2)

        cost = trips.cost_now(trip["id"])
        flight_line = next(l for l in cost["lines"] if l["key"] == "flight")
        self.assertEqual(flight_line["mid"], 12300 * 2)
        self.assertIn("Open-Jaw", flight_line["source"])
        stay_line = next(l for l in cost["lines"] if l["key"] == "stay")
        self.assertEqual(stay_line["source"], "多城市分段試算")

        # Day bookings label open-jaw flight directions
        trips.update(trip["id"], outbound_dep="2027-05-01 09:00", inbound_dep="2027-05-07 18:00")
        db_days = trip_bookings.day_bookings(trip["id"])
        self.assertIn("NRT", db_days["2027-05-01"][0]["title"])
        self.assertIn("KIX", db_days["2027-05-07"][0]["title"])

    def test_per_day_base_point_and_transfer_days_across_multi_city_stays(self):
        trip = trips.create(
            "TPE", "NRT", "2027-06-01", "2027-06-05",
            open_jaw_return_origin="KIX",
            multi_city=[
                {"city_code": "TYO", "checkin": "2027-06-01", "checkout": "2027-06-03"},
                {"city_code": "OSA", "checkin": "2027-06-03", "checkout": "2027-06-05"},
            ],
        )
        self.addCleanup(trips.delete, trip["id"])
        itinerary.ensure_days(trip["id"])

        # Add booked stays in Tokyo (nights 1-2) and Osaka (nights 3-4)
        trip_bookings.add_stay(
            trip["id"], name="東京新宿飯店",
            checkin_date="2027-06-01", checkout_date="2027-06-03",
            lat=35.6938, lon=139.7034,
        )
        trip_bookings.add_stay(
            trip["id"], name="大阪難波飯店",
            checkin_date="2027-06-03", checkout_date="2027-06-05",
            lat=34.6660, lon=135.5000,
        )
        plan = itinerary.plan(trip["id"])
        base1 = itinerary_agent._base_point(trip, plan, day_index=1)
        base3 = itinerary_agent._base_point(trip, plan, day_index=3)  # morning still in Tokyo, end_anchor Osaka
        base4 = itinerary_agent._base_point(trip, plan, day_index=4)  # morning in Osaka
        self.assertEqual(base1["name"], "東京新宿飯店")
        self.assertEqual(base3["name"], "東京新宿飯店")
        self.assertEqual(base4["name"], "大阪難波飯店")

        by_day, transfers = itinerary_agent._base_points_by_day(trip, plan, base1)
        self.assertIn(3, transfers)  # Day 3 has end_anchor = 大阪難波飯店
        self.assertAlmostEqual(by_day[4]["lat"], 34.6660, places=3)

        # Transfer day gets overhead & avoids excursions in itinerary_areas
        alloc = itinerary_areas.allocate(
            plan["days"],
            [{"name": "新宿"}, {"name": "難波"}],
            [{"name": "日光", "one_way_min": 90}],
            base_by_day={
                1: {"city_code": "TYO", "name": "東京", "districts": [{"name": "新宿"}]},
                2: {"city_code": "TYO", "name": "東京", "districts": [{"name": "淺草"}]},
                3: {"city_code": "OSA", "name": "大阪", "districts": [{"name": "梅田"}]},
                4: {"city_code": "OSA", "name": "大阪", "districts": [{"name": "難波"}]},
                5: {"city_code": "OSA", "name": "大阪", "districts": [{"name": "心齋橋"}]},
            },
            transfer_days=transfers,
        )
        day3 = next(d for d in alloc["days"] if d["day_index"] == 3)
        self.assertTrue(day3["transfer_day"])
        self.assertEqual(day3["overhead_min"], itinerary_areas.TRANSFER_DAY_COST_MIN)
        self.assertNotEqual(day3["kind"], "excursion")

        # Multi-city itinerary_stays.analyse
        itinerary.add_item(trip["id"], "淺草寺", day_index=1, lat=35.7148, lon=139.7967)
        itinerary.add_item(trip["id"], "道頓堀", day_index=4, lat=34.6687, lon=135.5013)
        itinerary.schedule_all(trip["id"], optimise=False)
        stay_analysis = itinerary_stays.analyse(trip["id"])
        self.assertTrue(stay_analysis.get("multi_city"))
        self.assertEqual(len(stay_analysis["segments"]), 2)

    def test_rest_post_and_patch_open_jaw_multi_city_trip(self):
        app = FastAPI()
        app.include_router(routes_trip.router)
        client = TestClient(app)

        res = client.post(
            "/api/trips",
            json={
                "origin": "TPE",
                "destination": "NRT",
                "depart_date": "2027-08-01",
                "return_date": "2027-08-08",
                "trip_type": "open_jaw",
                "open_jaw_return_origin": "kix",
                "multi_city": [
                    {"city_code": "TYO", "checkin": "2027-08-01", "checkout": "2027-08-05"},
                    {"city_code": "OSA", "checkin": "2027-08-05", "checkout": "2027-08-08"},
                ],
                "adults": 2,
            },
        )
        self.assertEqual(res.status_code, 201, res.text)
        body = res.json()
        self.addCleanup(trips.delete, body["id"])
        self.assertEqual(body["trip_type"], "open_jaw")
        self.assertEqual(body["open_jaw_return_origin"], "KIX")
        self.assertEqual(len(body["multi_city"]), 2)
        self.assertEqual(body["multi_city"][1]["city_code"], "OSA")

        patch_res = client.patch(
            f"/api/trips/{body['id']}",
            json={
                "trip_type": "multi_city",
                "open_jaw_return_origin": "NGO",
                "multi_city": [
                    {"city_code": "TYO", "checkin": "2027-08-01", "checkout": "2027-08-04"},
                    {"city_code": "OSA", "checkin": "2027-08-04", "checkout": "2027-08-06"},
                    {"city_code": "NGO", "checkin": "2027-08-06", "checkout": "2027-08-08"},
                ],
            },
        )
        self.assertEqual(patch_res.status_code, 200, patch_res.text)
        patched = patch_res.json()
        self.assertEqual(patched["trip_type"], "multi_city")
        self.assertEqual(patched["open_jaw_return_origin"], "NGO")
        self.assertEqual(len(patched["multi_city"]), 3)


class ShoppingAndPackingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-shop-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def test_shopping_crud_tax_free_district_reminders_baggage_and_cost(self):
        trip = trips.create("TPE", "NRT", "2027-07-01", "2027-07-04", name="東京購物行", adults=1)
        self.addCleanup(trips.delete, trip["id"])
        trips.update(trip["id"], airline="Peach Aviation")  # LCC 0kg checked, 7kg carry-on
        itinerary.ensure_days(trip["id"])
        itinerary.set_area(trip["id"], 1, {"name": "新宿", "kind": "district"})
        itinerary.set_area(trip["id"], 2, {"name": "銀座", "kind": "district"})

        r1 = trip_shopping.add_item(
            trip["id"], "感冒藥與眼藥水", category="cosmetics",
            area_name="新宿", store_name="松本清 新宿店",
            est_jpy=3200, tax_free_eligible=True, weight_kg=1.5,
        )
        r2 = trip_shopping.add_item(
            trip["id"], "防曬乳禮盒", category="cosmetics",
            area_name="新宿", store_name="松本清 新宿店",
            est_jpy=2600, tax_free_eligible=True, weight_kg=6.5,
        )
        r3 = trip_shopping.add_item(
            trip["id"], "抹茶巧克力", category="snack",
            area_name="銀座", est_jpy=1500, tax_free_eligible=False, weight_kg=0.5,
        )
        self.assertIn("item", r1)
        self.assertGreater(r1["item"]["est_twd"], 0)

        listed = trip_shopping.list_items(trip["id"])
        summary = listed["summary"]
        self.assertEqual(summary["total_count"], 3)
        self.assertEqual(summary["est_jpy_total"], 7300)

        # Tax-free bundle: 3200 + 2600 = 5800 >= 5000 at 松本清 新宿店
        bundles = summary["tax_free_bundles"]
        self.assertEqual(len(bundles), 1)
        self.assertTrue(bundles[0]["meets_threshold"])
        self.assertEqual(bundles[0]["bundle_jpy"], 5800)
        self.assertEqual(bundles[0]["est_tax_saved_jpy"], 580)

        # District reminders match Day 1 (新宿) and Day 2 (銀座)
        reminders = {r["day_index"]: r for r in summary["district_reminders"]}
        self.assertIn(1, reminders)
        self.assertIn("新宿", reminders[1]["area_name"])
        self.assertIn(2, reminders)

        # Baggage rollup: 8.5kg > Peach 7kg carry-on limit -> overweight warning!
        bag = summary["baggage"]
        self.assertEqual(bag["shopping_weight_kg"], 8.5)
        self.assertTrue(bag["overweight"])
        self.assertIn("手提上限", bag["warning"])

        # Linked into trip_cost.estimate()
        cost = trips.cost_now(trip["id"])
        shop_line = next((l for l in cost["lines"] if l["key"] == "shopping"), None)
        self.assertIsNotNone(shop_line)
        self.assertGreater(shop_line["mid"], 0)
        bag_line = next((l for l in cost["lines"] if l["key"] == "baggage"), None)
        self.assertIsNotNone(bag_line)

        # Toggle bought & tool entrypoint
        toggled = trip_shopping.manage_shopping(trip["id"], "toggle", item_id=r1["item"]["id"], bought=True)
        self.assertTrue(toggled["item"]["bought"])
        # Now unbought tax-free at 松本清 is 2600 < 5000 -> shortfall 2400
        self.assertFalse(toggled["summary"]["tax_free_bundles"][0]["meets_threshold"])
        self.assertEqual(toggled["summary"]["tax_free_bundles"][0]["shortfall_jpy"], 2400)

        # REST router via TestClient
        app = FastAPI()
        app.include_router(routes_shopping.router)
        client = TestClient(app)

        g = client.get(f"/api/trips/{trip['id']}/shopping")
        self.assertEqual(g.status_code, 200)
        p = client.post(
            f"/api/trips/{trip['id']}/shopping",
            json={"title": "東京芭娜娜", "area_name": "東京車站", "est_jpy": 1200},
        )
        self.assertEqual(p.status_code, 201)
        new_id = p.json()["item"]["id"]
        patch = client.patch(f"/api/trips/shopping/{new_id}", json={"bought": True})
        self.assertEqual(patch.status_code, 200)
        self.assertTrue(patch.json()["item"]["bought"])
        delete = client.delete(f"/api/trips/shopping/{new_id}")
        self.assertEqual(delete.status_code, 200)

    def test_smart_packing_climate_and_airline_policy(self):
        # Seed ClimateNormal for CTS (Sapporo) in winter: -6°C to 5°C (11°C spread), high rain/snow
        now = datetime.now(timezone.utc)
        with database.get_session() as session:
            session.merge(trip_models.ClimateNormal(
                city_code="SPK", month=1,
                temp_max=6.0, temp_min=-5.0, temp_mean=0.5,
                precip_mm=110.0, rain_days=14.0, freeze_days=25.0,
                sample_years=10, source="test", fetched_at=now,
            ))
            session.commit()

        packing = preflight.smart_packing(
            "TPE", "CTS", "2027-01-15", "2027-01-20",
            airline="Tigerair Taiwan", adults=2, shopping_weight_kg=12.0,
        )
        keys = {i["key"] for i in packing["items"]}
        self.assertIn("layering_clothes", keys)     # 11°C spread >= 10°C
        self.assertIn("warm_clothes", keys)         # temp_min <= 10
        self.assertIn("winter_gear", keys)          # temp_min <= 0 & freeze_days
        self.assertIn("rain_gear", keys)            # rain_days 14/31 = 45% >= 30%
        self.assertIn("baggage_allowance", keys)    # LCC Tigerair Taiwan carry-on 10kg, 0 checked
        self.assertGreater(packing["lcc_baggage_cost"]["total_twd"], 0)

        # Checklist regeneration integrates smart packing items without duplicating keys
        trip = trips.create("TPE", "CTS", "2027-01-15", "2027-01-20", adults=2)
        self.addCleanup(trips.delete, trip["id"])
        trips.update(trip["id"], airline="Tigerair Taiwan")
        cl1 = trips.checklist(trip["id"])
        cl2 = trips.regenerate_checklist(trip["id"])
        self.assertEqual(len(cl1), len(cl2))
        cl_keys = {i["key"] for i in cl2}
        self.assertIn("layering_clothes", cl_keys)
        self.assertIn("baggage_allowance", cl_keys)

        # Forecast 16-day mock override
        with mock.patch.object(
            climate, "forecast_16d",
            return_value={
                "available": True, "temp_min": 20.0, "temp_max": 32.0,
                "rain_days": 3, "freeze_days": 0, "summary": "晴熱偶雨",
            },
            create=True,
        ):
            warm_pack = preflight.smart_packing(
                "TPE", "CTS", "2027-01-15", "2027-01-20",
                airline="EVA Air", adults=1, use_forecast=True,
            )
            wkeys = {i["key"] for i in warm_pack["items"]}
            self.assertIn("sun_gear", wkeys)
            self.assertIn("layering_clothes", wkeys)
            self.assertIn("rain_gear", wkeys)
            self.assertIn("carry_on_scale", wkeys)  # EVA carry_on_kg == 7


if __name__ == "__main__":
    unittest.main()
