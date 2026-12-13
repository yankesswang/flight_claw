"""Tests for Plan A (Direct Google API Key) + Plan B (Free OSM/OSRM) dual-track auto-fallback."""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import itinerary  # noqa: E402
import itinerary_meals  # noqa: E402
from maps import client, embed, osm, places, routes  # noqa: E402
from _dbfixture import TempDatabase  # noqa: E402


class DualTrackMapsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-maps-dual-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def setUp(self):
        client.reset_google_quota_cooldown()
        osm.clear_cache()
        from database import get_session
        from maps.models import MapsPlaceCache, MapsRouteCache
        with get_session() as session:
            session.query(MapsRouteCache).delete()
            session.query(MapsPlaceCache).delete()
            session.commit()

    def tearDown(self):
        client.reset_google_quota_cooldown()
        osm.clear_cache()

    def test_osm_opening_hours_parser(self):
        h24 = json.loads(osm.parse_opening_hours("24/7"))
        self.assertTrue(h24["always_open"])
        self.assertEqual(h24["periods"]["0"], [["00:00", "23:59"]])

        h_range = json.loads(osm.parse_opening_hours("Tu-Su 10:00-19:00"))
        self.assertEqual(h_range["closed_weekdays"], [0])  # Monday closed
        self.assertEqual(h_range["periods"]["1"], [["10:00", "19:00"]])

        # Complex monthly rules must return None instead of guessing closed days.
        self.assertIsNone(osm.parse_opening_hours("Jan 06:40-16:20; Feb 06:20-16:50"))

    def test_plan_b_osm_first_for_places_and_routes_zero_google_calls(self):
        fake_nominatim = [{
            "osm_type": "way", "osm_id": 1001,
            "lat": "35.7148", "lon": "139.7967",
            "name": "淺草寺", "display_name": "淺草寺, 台東區, 東京都, 日本",
            "category": "amenity", "type": "place_of_worship",
            "extratags": {"opening_hours": "Mo-Su 06:00-17:00"},
            "namedetails": {"name:zh-Hant": "淺草寺", "name:ja": "浅草寺"},
        }]
        fake_osrm = {
            "code": "Ok",
            "durations": [[0, 1200.0], [1200.0, 0]],
            "distances": [[0, 1500.0], [1500.0, 0]],
        }
        google_calls = []

        def _fake_http(url, *, data=None, headers=None, timeout=15):
            if "nominatim" in url:
                return fake_nominatim
            if "table/v1" in url:
                return fake_osrm
            return {}

        def _fail_if_google(*args, **kwargs):
            google_calls.append((args, kwargs))
            raise AssertionError("Should not call Google when OSM succeeds in auto/no-direct-key mode")

        env = {"FLIGHTCLAW_MAPS_OSM_ENABLED": "1", "FLIGHTCLAW_MAPS_PROVIDER": "auto"}
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(osm, "_http_json", side_effect=_fake_http), \
             mock.patch.object(osm, "_nominatim_throttle", return_value=None), \
             mock.patch.object(client, "proxy", side_effect=_fail_if_google):
            res = places.search("東京 淺草寺", limit=1, bias={"lat": 35.68, "lon": 139.77, "radius_m": 25000})
            self.assertEqual(res["source"], "osm")
            self.assertEqual(len(res["places"]), 1)
            hit = res["places"][0]
            self.assertEqual(hit["place_id"], "osm:w1001")
            self.assertEqual(hit["name"], "淺草寺")
            self.assertTrue(hit["place_like"])
            self.assertIsNotNone(hit["hours_json"])

            # Cached details must round-trip cleanly for osm:* place_id.
            cached = places.details("osm:w1001")
            self.assertIsNotNone(cached)
            self.assertEqual(cached["name"], "淺草寺")

            # Routes must use free OSRM first and mark basis='osm'.
            pts = [(35.7148, 139.7967), (35.7101, 139.8107)]
            mat = routes.matrix(pts, "WALK")
            self.assertEqual(mat[(0, 1)]["basis"], "osm")
            self.assertEqual(mat[(0, 1)]["duration_seconds"], 1200)
            self.assertEqual(google_calls, [])

            # Embed URLs must NOT emit place_id:osm:... or query_place_id=osm:...
            urls = embed.day_urls([hit])
            link = urls.get("link") or ""
            self.assertNotIn("osm", link)
            self.assertIn("35.714800%2C139.796700", link)

    def test_plan_a_direct_google_quota_auto_falls_back_to_osm(self):
        fake_nominatim = [{
            "osm_type": "node", "osm_id": 2002,
            "lat": "35.6764", "lon": "139.6993",
            "name": "明治神宮", "display_name": "明治神宮, 澀谷區, 東京都",
            "category": "amenity", "type": "place_of_worship",
            "extratags": {}, "namedetails": {"name:zh-Hant": "明治神宮"},
        }]

        def _quota_google(*args, **kwargs):
            raise client.MapsError("Google Maps 回了錯誤：Quota exceeded for quota metric 'SearchTextRequest'")

        env = {
            "GOOGLE_MAPS_API_KEY": "AIza-fake-direct-key",
            "FLIGHTCLAW_MAPS_OSM_ENABLED": "1",
            "FLIGHTCLAW_MAPS_PROVIDER": "auto",
        }
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(client, "proxy", side_effect=_quota_google), \
             mock.patch.object(osm, "_http_json", return_value=fake_nominatim), \
             mock.patch.object(osm, "_nominatim_throttle", return_value=None):
            # Status with direct API key advertises transit capability
            st = client.status()
            self.assertEqual(st["provider"], "google_direct")
            self.assertTrue(st["capabilities"]["routes_transit"])

            # First search tries Google A -> hits quota -> marks cooldown -> auto-falls back to OSM B!
            res = places.search("東京 明治神宮", limit=1)
            self.assertEqual(res["source"], "osm")
            self.assertEqual(res["places"][0]["name"], "明治神宮")
            self.assertTrue(client.google_quota_cooled_down())

    def test_osm_miss_falls_back_to_google_when_available(self):
        google_payload = {"places": [{
            "id": "ChIJ_tokyo_ramen",
            "displayName": {"text": "銀座 篝 本店"},
            "formattedAddress": "東京都中央區銀座",
            "location": {"latitude": 35.671, "longitude": 139.761},
            "types": ["restaurant", "food", "point_of_interest"],
        }]}
        env = {
            "COMPOSIO_API_KEY": "fake-composio",
            "FLIGHTCLAW_MAPS_OSM_ENABLED": "1",
            "FLIGHTCLAW_MAPS_PROVIDER": "osm_first",
        }
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(osm, "_http_json", return_value=[]), \
             mock.patch.object(osm, "_nominatim_throttle", return_value=None), \
             mock.patch.object(client, "proxy", return_value=google_payload):
            res = places.search("銀座 篝 本店", limit=1)
            self.assertEqual(res["source"], "google")
            self.assertEqual(res["places"][0]["name"], "銀座 篝 本店")

    def test_overpass_nearby_meals_compatible_with_itinerary_meals(self):
        fake_overpass = {
            "elements": [{
                "type": "node", "id": 9001,
                "lat": 35.7140, "lon": 139.7960,
                "tags": {
                    "amenity": "restaurant",
                    "name": "浅草今半",
                    "cuisine": "japanese;sukiyaki",
                    "opening_hours": "Mo-Su 11:30-21:30",
                },
            }]
        }
        with mock.patch.object(osm, "_http_json", return_value=fake_overpass):
            hits = osm.search(
                "淺草寺 附近 午餐", limit=5, language="ja",
                bias={"lat": 35.7148, "lon": 139.7967, "radius_m": 1000},
            )
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["name"], "浅草今半")
        self.assertTrue(itinerary_meals._is_food(hits[0]))

    def test_itinerary_basis_reports_osm_honestly(self):
        self.assertEqual(itinerary._basis_of([{"leg_in": {"basis": "osm"}}]), "osm")
        note = itinerary._basis_note([{"totals": {"basis": "osm"}}])
        self.assertIn("OpenStreetMap", note)
        self.assertNotIn("Google", note)

    def test_osm_noise_filter_and_chinese_primary_type(self):
        for cat, typ in [
            ("information", "board"),
            ("office", "government"),
            ("building", "commercial"),
            ("highway", "bus_stop"),
            ("emergency", "assembly_point"),
        ]:
            _, place_like = osm._osm_types(cat, typ, {})
            self.assertFalse(place_like, f"{cat}:{typ} should be rejected as non-POI noise")

        self.assertEqual(osm.humanize_primary_type("place_of_worship"), "寺廟／神社")
        self.assertEqual(osm.humanize_primary_type("museum"), "美術館／博物館")
        self.assertEqual(osm.humanize_primary_type("sushi"), "壽司")
        self.assertIsNone(osm.humanize_primary_type("yes"))
        self.assertIsNone(osm.humanize_primary_type("unclassified"))
        self.assertEqual(osm.humanize_primary_type("日本料理"), "日本料理")

    def test_wikimedia_photo_passthrough_and_alternatives_swap_api(self):
        from fastapi.testclient import TestClient
        import api

        # Wikimedia URL passes through places.photo_uri without any Google call
        wm_url = "https://upload.wikimedia.org/wikipedia/commons/thumb/a/a1/Senso-ji.jpg/640px-Senso-ji.jpg"
        self.assertEqual(places.photo_uri(wm_url), wm_url)

        tc = TestClient(api.app)
        trip = tc.post("/api/trips", json={
            "origin": "TPE", "destination": "NRT",
            "depart_date": "2027-05-01", "return_date": "2027-05-03",
            "name": "Alternatives Test",
        }).json()
        tid = trip["id"]
        created = tc.post(f"/api/trips/{tid}/itinerary/items/custom", json={
            "day_index": 1, "name": "淺草寺", "kind": "sight",
            "lat": 35.7148, "lon": 139.7967, "dwell_min": 60,
        }).json()
        item_id = (created.get("item") or created)["id"]

        fake_poi = {
            "place_id": "osm:w9999",
            "name": "隅田公園",
            "address": "東京都台東區花川戶",
            "lat": 35.7125, "lon": 139.8015,
            "rating": None, "review_count": None,
            "primary_type": "公園",
            "types": ["point_of_interest", "establishment", "tourist_attraction"],
            "place_like": True, "hours_json": None,
            "website": None, "phone": None, "price_level": None,
            "summary": "隅田川沿岸著名的賞櫻公園。",
            "photo": {"name": wm_url, "attribution": "Wikimedia Commons", "count": 1},
            "source": "osm", "distance_m": 480,
        }
        with mock.patch.object(osm, "enabled", return_value=True), \
             mock.patch.object(osm, "nearby_pois", return_value=[fake_poi]):
            alt_res = tc.post(f"/api/trips/{tid}/itinerary/items/{item_id}/alternatives", json={"limit": 4})
            self.assertEqual(alt_res.status_code, 200, alt_res.text)
            opts = alt_res.json()["options"]
            self.assertEqual(len(opts), 1)
            self.assertEqual(opts[0]["name"], "隅田公園")
            self.assertEqual(opts[0]["photo_name"], wm_url)
            self.assertIn("賞櫻", opts[0]["summary"])

            # Swap in place
            swap_res = tc.post(
                f"/api/trips/{tid}/itinerary/items/{item_id}/swap",
                json={"place_id": "osm:w9999"},
            )
            self.assertEqual(swap_res.status_code, 200, swap_res.text)
            day1_items = swap_res.json()["plan"]["days"][0]["items"]
            self.assertTrue(any(i["name"] == "隅田公園" and i["photo_name"] == wm_url for i in day1_items))


if __name__ == "__main__":
    unittest.main()
