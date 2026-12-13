"""住宿區域要由已排行程決定，不是由模型憑城市名猜。"""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import itinerary  # noqa: E402
import itinerary_stays  # noqa: E402
import trips  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402


class ItineraryStayFit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-itin-stay-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def make_trip(self):
        trip = trips.create("TPE", "KIX", "2027-01-10", "2027-01-12",
                            name="大阪", adults=3, rooms=2)
        itinerary.ensure_days(trip["id"])
        return trip["id"]

    def test_it_prefers_the_area_near_the_scheduled_city_days(self):
        trip_id = self.make_trip()
        # 兩天都在難波／心齋橋一帶。
        itinerary.add_item(trip_id, "道頓堀", day_index=1,
                           lat=34.6687, lon=135.5013)
        itinerary.add_item(trip_id, "心齋橋", day_index=2,
                           lat=34.6750, lon=135.5000)

        result = itinerary_stays.analyse(trip_id)

        self.assertEqual(result["recommended_area"]["id"], "OSA:namba")
        self.assertEqual(result["adults"], 3)
        self.assertEqual(result["rooms"], 2)
        self.assertEqual(result["evidence"]["city_days"], 2)

    def test_an_excursion_does_not_pull_the_hotel_out_of_the_base_city(self):
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "道頓堀", day_index=1,
                           lat=34.6687, lon=135.5013)
        itinerary.set_area(trip_id, 2, {"name": "姬路", "kind": "excursion"})
        itinerary.add_item(trip_id, "姬路城", day_index=2,
                           lat=34.8394, lon=134.6939)

        result = itinerary_stays.analyse(trip_id)

        self.assertEqual(result["recommended_area"]["id"], "OSA:namba")
        self.assertEqual(result["evidence"]["excursion_days_excluded"], 1)
        self.assertEqual(result["evidence"]["points"], 1)

    def test_recommendation_searches_the_top_area_with_trip_occupancy(self):
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "道頓堀", day_index=1,
                           lat=34.6687, lon=135.5013)
        fake = {"results": [], "band": {}, "city_name": "大阪", "nights": 2}

        with patch.object(itinerary_stays.stay_api, "stay_search", return_value=fake) as search:
            result = itinerary_stays.recommend(trip_id, budget_nightly=5000, limit=4)

        request = search.call_args.args[0]
        self.assertEqual(request.area_id, "OSA:namba")
        self.assertEqual(request.adults, 3)
        self.assertEqual(request.budget_nightly, 5000)
        self.assertEqual(request.limit, 4)
        self.assertEqual(result["analysis"]["rooms"], 2)

    def test_free_osm_stay_fallback_returns_real_hotels_with_brand_and_links(self):
        from fastapi import HTTPException
        trip_id = self.make_trip()
        itinerary.add_item(trip_id, "道頓堀", day_index=1,
                           lat=34.6687, lon=135.5013)
        fake_hotels = [{
            "place_id": "osm:n1234",
            "name": "Dormy Inn Premium Namba",
            "address": "大阪市中央區",
            "lat": 34.670, "lon": 135.505,
            "walk_min": 5, "distance_m": 380,
            "website": "https://dormy-hotels.com",
            "photo": None, "summary": None,
        }]
        with patch.object(itinerary_stays.stay_api, "stay_search",
                          side_effect=HTTPException(503, {"error": "尚未設定住宿來源"})), \
             patch.object(itinerary_stays.maps_osm, "enabled", return_value=True), \
             patch.object(itinerary_stays.maps_osm, "nearby_hotels", return_value=fake_hotels):
            result = itinerary_stays.recommend(trip_id, area_id="OSA:namba", limit=5)

        self.assertEqual(result["search"]["source"], "osm_free")
        self.assertEqual(len(result["search"]["results"]), 1)
        entry = result["search"]["results"][0]
        self.assertEqual(entry["property"]["name"], "Dormy Inn Premium Namba")
        self.assertEqual(entry["brand"]["brand_id"], "dormy_inn")
        self.assertTrue(entry["quote"]["unpriced"])
        self.assertIn("booking.com", entry["booking_links"]["booking"])
        self.assertIn("2027-01-10", entry["booking_links"]["booking"])

    def test_europe_paris_seeded_areas_and_unseeded_city_dynamic_centroid(self):
        # 1. Paris now has pre-seeded European stay areas
        par = trips.create("TPE", "CDG", "2027-06-01", "2027-06-05", name="巴黎")
        itinerary.ensure_days(par["id"])
        itinerary.add_item(par["id"], "羅浮宮", day_index=1, lat=48.8606, lon=2.3376)
        itinerary.add_item(par["id"], "巴黎歌劇院", day_index=2, lat=48.8719, lon=2.3316)
        par_res = itinerary_stays.analyse(par["id"])
        self.assertNotIn("error", par_res)
        self.assertEqual(par_res["city_code"], "PAR")
        self.assertGreaterEqual(len(par_res["areas"]), 4)

        # 2. Reykjavik (KEF) has 0 pre-seeded stay areas -> dynamic centroid fallback still works!
        kef = trips.create("TPE", "KEF", "2027-07-01", "2027-07-04", name="冰島")
        itinerary.ensure_days(kef["id"])
        itinerary.add_item(kef["id"], "哈爾格林姆教堂", day_index=1, lat=64.1417, lon=-21.9266)
        kef_res = itinerary_stays.analyse(kef["id"])
        self.assertNotIn("error", kef_res)
        self.assertEqual(kef_res["recommended_area"]["id"], "KEF:itinerary-center")


if __name__ == "__main__":
    unittest.main()
