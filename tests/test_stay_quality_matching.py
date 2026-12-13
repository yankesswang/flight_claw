"""Tests for M2B: Stay Interior Quality, Brand Tier CP, Aspect Red-Flags (P0-3),
Weekend/Festival Split, Expanded KNOWN_ATTRS, Cross-Provider Entity Matching (P1-2),
Clock Fix, and FLIGHTCLAW_TEST_MODE=1 Isolation Guards.
"""

import os
import sys
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cities  # noqa: E402
import database  # noqa: E402
import stay_api  # noqa: E402
from _dbfixture import TempDatabase  # noqa: E402
from stays import advice as stay_advice  # noqa: E402
from stays import amadeus, booking_scrape, entity_match, hotellook, providers, scan, scoring, serpapi, store  # noqa: E402
from stays.http_util import HttpError  # noqa: E402


class BrandAndHardwareQualityTests(unittest.TestCase):
    """P0-3: stay_brands.csv lookup, brand CP, hardware age/sqm, and 6-aspect red flags."""

    def test_brand_csv_matches_multilingual_chains(self):
        dormy = scoring.match_brand("天然温泉 浪華の湯 ドーミーイン大阪谷町")
        self.assertIsNotNone(dormy)
        self.assertEqual(dormy["brand_id"], "dormy_inn")
        self.assertIn("onsen", dormy["perks"])
        self.assertIn("late_ramen", dormy["perks"])
        self.assertGreater(dormy["perk_value_twd"], 0)

        nono = scoring.match_brand("御宿野乃 難波天然溫泉")
        self.assertIsNotNone(nono)
        self.assertEqual(nono["brand_id"], "onyado_nono")

        mitsui = scoring.match_brand("三井花園飯店京都四條")
        self.assertIsNotNone(mitsui)
        self.assertEqual(mitsui["brand_tier"], "upscale")

        omo = scoring.match_brand("OMO5 Kyoto Gion by Hoshino Resorts")
        self.assertIsNotNone(omo)
        self.assertEqual(omo["brand_id"], "hoshino_omo")

        rich_prem = scoring.match_brand("Richmond Hotel Premier Kyoto Shijo")
        self.assertIsNotNone(rich_prem)
        self.assertEqual(rich_prem["brand_id"], "richmond_premier")

        apa = scoring.match_brand("APA Hotel Shinjuku Kabukicho")
        self.assertIsNotNone(apa)
        self.assertEqual(apa["brand_tier"], "budget")
        self.assertEqual(apa["perk_value_twd"], 0)

        unknown = scoring.match_brand("無名小旅社 Guest House")
        self.assertIsNone(unknown)

    def test_hardware_distinguishes_modern_spacious_from_old_cramped(self):
        modern = scoring.assess_hardware(
            {"opened_year": 2024, "room_sqm": 24.0},
            ref_year=2026,
        )
        old_tiny = scoring.assess_hardware(
            {"opened_year": 1993, "room_sqm": 11.5},
            ref_year=2026,
        )
        self.assertGreater(modern["score"], old_tiny["score"])
        self.assertEqual(modern["suitcases_2x29"], "comfortable")
        self.assertEqual(old_tiny["suitcases_2x29"], "cramped")

    def test_unknown_hardware_and_brand_preserve_none(self):
        hw = scoring.assess_hardware({})
        self.assertIsNone(hw["score"])
        self.assertIsNone(hw["suitcases_2x29"])

        bcp = scoring.assess_brand_cp({"name": "Independent Local Ryokan"})
        self.assertIsNone(bcp["score"])
        self.assertIsNone(bcp["brand_tier"])

    def test_review_red_flags_cover_all_six_aspects(self):
        reviews = [
            "隔音很差，隔壁講話與走廊腳步聲都聽得一清二楚。",
            "浴室很小而且角落發霉，排水慢。",
            "地毯有明顯污漬與灰塵，不是很乾淨。",
            "走廊與房間都有殘留煙味。",
            "中央空調不能調溫度，晚上非常悶熱。",
            "整棟只有一部電梯，退房時等電梯很久。",
        ]
        res = scoring.analyze_reviews(reviews)
        flagged = {f["aspect"] for f in res["red_flags"]}
        self.assertEqual(flagged, set(scoring.REVIEW_ASPECTS))
        for aspect in scoring.REVIEW_ASPECTS:
            self.assertLess(res["aspect_scores"][aspect], 0.5)

    def test_review_positive_smoke_free_is_not_flagged(self):
        res = scoring.analyze_reviews([
            "房間完全沒煙味也很安靜，隔音不錯。",
        ])
        flagged = {f["aspect"] for f in res["red_flags"]}
        self.assertNotIn("smoke", flagged)
        self.assertNotIn("soundproofing", flagged)
        self.assertIsNone(res["aspect_scores"]["elevator"])

    def test_vlm_enrichment_uses_vision_and_falls_back_cleanly(self):
        prop = {"id": "demo:1", "name": "Dormy Inn Osaka", "opened_year": 2022, "room_sqm": 22}
        content = {
            "images": ["https://example.test/room.jpg"],
            "reviews": ["隔音不錯，地點方便。"],
        }
        fake_vlm = {
            "modernity_score": 8.8,
            "bath_modernity": 8.5,
            "space_for_two_29in": True,
            "summary": "2022 現代簡約木質內裝",
            "aspect_flags": {"ac": 0.35},
        }
        with patch("vision.complete_vision_json", return_value=fake_vlm) as m_vlm:
            out = scoring.enrich_property_quality(prop, content, use_vlm=True)
        m_vlm.assert_called_once()
        self.assertEqual(out["vlm_interior"]["modernity_score"], 8.8)
        self.assertEqual(out["hardware"]["vlm_modernity"], 0.88)
        self.assertIn("ac", {f["aspect"] for f in out["red_flags"]})

        # Offline / VisionUnsupportedError fallback must never raise
        with patch("vision.complete_vision_json", side_effect=RuntimeError("offline")):
            fallback = scoring.enrich_property_quality(prop, content, use_vlm=True)
        self.assertIsNone(fallback["vlm_interior"])
        self.assertIsNotNone(fallback["hardware"]["score"])


class ExpandedKnownAttrsTests(unittest.TestCase):
    """P1-2: Expanded KNOWN_ATTRS and unknown-is-not-false invariant."""

    SPEC_BASE = {
        "budget_nightly": {"max": 6000},
        "min_stars": 3,
        "min_rating": 7.5,
        "must": [],
        "nice": [],
        "avoid": [],
        "location": {"areas": [], "max_walk_min": 15},
    }

    def test_all_seven_known_attrs_registered(self):
        self.assertEqual(
            scoring.KNOWN_ATTRS,
            {"free_cancel", "breakfast", "non_smoking", "twin_beds", "onsen", "elevator_access", "min_sqm"},
        )

    def test_expanded_attrs_filter_when_known_and_pass_when_unknown(self):
        prop_ok = {
            "id": "demo:ok", "name": "Dormy Inn Namba", "room_sqm": 23.0,
            "amenities": ["Elevator", "Hot spring"],
        }
        quote_ok = {
            "price_twd": 3800, "tax_included": True, "refundable": True,
            "breakfast": True, "smoking": "non_smoking", "bed_type": "twin",
        }
        spec = dict(self.SPEC_BASE, must=[
            "free_cancel", "breakfast", "non_smoking", "twin_beds", "onsen", "elevator_access", "min_sqm"
        ])
        verdict = scoring.hard_filter(prop_ok, quote_ok, spec)
        self.assertTrue(verdict["passed"])
        self.assertEqual(verdict["unverifiable"], [])

        # Wrong room size & smoking room should reject
        prop_small = {"id": "demo:small", "name": "Tiny Hotel", "room_sqm": 12.0}
        quote_smoke = {"price_twd": 2500, "smoking": "smoking", "bed_type": "double"}
        v_fail = scoring.hard_filter(
            prop_small, quote_smoke, dict(self.SPEC_BASE, must=["non_smoking", "twin_beds", "min_sqm"])
        )
        self.assertFalse(v_fail["passed"])
        self.assertEqual(v_fail["codes"].count("missing"), 3)

        # Unknown attributes remain unverifiable, never rejected
        v_unk = scoring.hard_filter({"id": "demo:u", "name": "Mystery Hotel"}, {"price_twd": 3000}, spec)
        self.assertTrue(v_unk["passed"])
        self.assertEqual(set(v_unk["unverifiable"]), scoring.KNOWN_ATTRS)


class PersistenceAndDayBucketTests(unittest.TestCase):
    """P0-3 & P1-2 persistence + weekday vs weekend_event split + query-time fallback."""

    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-stay-qual-")
        cls.db.start()
        cities.refresh()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()
        cities.refresh()

    def test_property_and_content_quality_fields_persist(self):
        prop = providers.Property(
            provider="demo", provider_id="dormy-namba",
            name="Dormy Inn Premium Namba", city_code="OSA",
            lat=34.6710, lon=135.5050, stars=3.5, rating=8.9, review_count=1500,
            opened_year=2018, renovated_year=2024, room_sqm=21.5,
            amenities=["大浴場", "電梯", "禁菸"],
        )
        pid = store.upsert_property(prop)
        got = store.get_property(pid)
        self.assertEqual(got["brand_tier"], "upper_midscale")
        self.assertEqual(got["opened_year"], 2018)
        self.assertEqual(got["renovated_year"], 2024)
        self.assertEqual(got["room_sqm"], 21.5)
        self.assertIsNotNone(got["canonical_key"])

        content = store.save_property_content(pid, {
            "reviews": ["浴室有點發霉，但隔音很好。"],
            "amenities": ["大浴場", "電梯"],
            "vlm_interior": {"modernity_score": 8.4},
        })
        self.assertEqual(content["vlm_interior"]["modernity_score"], 8.4)
        self.assertEqual(content["amenities"], ["大浴場", "電梯"])
        self.assertIn("bathroom", {f["aspect"] for f in content["red_flags"]})

        quote = providers.Quote(
            property_id=pid, price=4200, currency="TWD", provider="demo",
            tax_included=True, refundable=True, breakfast=True,
            smoking="non_smoking", bed_type="twin", bath_type="onsen",
        )
        stored_q = store.record_property_quote(quote, "2027-02-06", 2, 2, city_code="OSA")
        self.assertEqual(stored_q["smoking"], "non_smoking")
        self.assertEqual(stored_q["bed_type"], "twin")
        self.assertEqual(stored_q["bath_type"], "onsen")
        self.assertEqual(stored_q["terms_hash"], quote.terms_hash())
        self.assertEqual(stored_q["day_bucket"], "weekend_event")  # 2027-02-06 is Saturday

    def test_day_bucket_classification_and_historical_all_fallback(self):
        # 2027-02-02 is Tuesday (weekday), 2027-02-05 is Friday (weekend_event)
        self.assertEqual(store.classify_day_bucket("OSA", "2027-02-02", 2), "weekday")
        self.assertEqual(store.classify_day_bucket("OSA", "2027-02-05", 1), "weekend_event")
        self.assertEqual(store.classify_day_bucket("OSA", "2027-02-06", 1), "weekend_event")

        # Festival / Sakura window via events.pressure() -> weekend_event even on Tuesday/Thursday
        self.assertEqual(store.classify_day_bucket("TYO", "2027-04-06", 2), "weekend_event")
        self.assertEqual(store.classify_day_bucket("SPK", "2027-02-04", 1), "weekend_event")

        # Insert historical StayQuote rows with day_bucket='all' and NULL
        with database.get_session() as session:
            for d_str, p50, raw_bucket in [
                ("2027-02-02", 2800.0, "all"),    # Tue (before Snow Festival) -> weekday
                ("2027-02-03", 2900.0, None),     # Wed (before Snow Festival) -> weekday
                ("2027-02-16", 2850.0, "all"),    # Tue (after Snow Festival) -> weekday
                ("2027-02-06", 5400.0, "all"),    # Sat -> weekend_event
                ("2027-02-13", 5600.0, None),     # Sat -> weekend_event
                ("2027-02-20", 5500.0, "all"),    # Sat -> weekend_event
            ]:
                session.add(database.StayQuote(
                    city_code="SPK", checkin=d_str, nights=1, adults=2,
                    tier_key=store.DEFAULT_TIER, p25=p50 * 0.85, p50=p50, p75=p50 * 1.15,
                    sample_count=12, currency="TWD", p50_twd=p50, provider="demo",
                    day_bucket=raw_bucket, fetched_at=datetime.now(timezone.utc),
                ))
            session.commit()

        wd_bands = store.recent_bands("SPK", store.DEFAULT_TIER, 1, 2, day_bucket="weekday")
        we_bands = store.recent_bands("SPK", store.DEFAULT_TIER, 1, 2, day_bucket="weekend_event")
        self.assertEqual(len(wd_bands), 3)
        self.assertEqual(len(we_bands), 3)
        self.assertTrue(all(b["day_bucket"] == "weekday" for b in wd_bands))
        self.assertTrue(all(b["day_bucket"] == "weekend_event" for b in we_bands))

        # Seasonal advice compares Saturday (5400) against Saturday baseline (~5500),
        # NOT flagging it as expensive just because Tuesday is 2850!
        all_seasonal = store.recent_bands("SPK", store.DEFAULT_TIER, 1, 2)
        sat_track = {
            "id": "stay:demo:spk-sat", "kind": "property", "city_code": "SPK",
            "area_id": None, "property_id": "demo:spk-1", "checkin": "2027-02-27",
            "checkout": "2027-02-28", "nights": 1, "adults": 2, "rooms": 1,
        }
        sat_advice = stay_advice.build_stay_advice(
            sat_track,
            {"price": 5450, "price_twd": 5450, "tax_included": True, "refundable": True, "breakfast": False},
            [{"price_twd": 5450}],
            band={"usable": True, "p25": 4800, "p50": 5500, "p75": 6100},
            seasonal=all_seasonal,
            today=date(2027, 1, 15),
        )
        self.assertEqual(sat_advice["day_bucket"], "weekend_event")
        self.assertNotIn("近期水準高", sat_advice["summary"])

    def test_scan_search_persists_day_bucket_and_filters_elevator_red_flags(self):
        prop_elev = providers.Property(
            provider="stub_stay", provider_id="elev-1",
            name="Namba Elevator Hotel", city_code="OSA",
            lat=34.6660, lon=135.5010, stars=3.5, rating=8.7, review_count=420,
            amenities=["Elevator", "WiFi"],
        )
        prop_walkup = providers.Property(
            provider="stub_stay", provider_id="walkup-1",
            name="Namba Walkup Inn", city_code="OSA",
            lat=34.6665, lon=135.5015, stars=3.0, rating=8.3, review_count=180,
            amenities=["WiFi"],
        )
        prop_unknown = providers.Property(
            provider="stub_stay", provider_id="unknown-1",
            name="Namba Mystery Stay", city_code="OSA",
            lat=34.6670, lon=135.5020, stars=3.5, rating=8.5, review_count=210,
        )
        store.upsert_property(prop_walkup)
        store.save_property_content(prop_walkup.id, {
            "reviews": ["整棟沒有電梯，扛行李爬樓梯很累。"],
        })

        class _StubProvider:
            name = "stub_stay"
            capabilities = {providers.PROPERTY_QUOTE}

            def configured(self):
                return True

            def properties(self, city_code, checkin, nights, adults,
                           area_id=None, limit=40, currency="TWD"):
                return [
                    (prop_elev, providers.Quote(
                        property_id=prop_elev.id, price=3400, currency=currency,
                        provider="stub_stay", tax_included=True, refundable=True,
                    )),
                    (prop_walkup, providers.Quote(
                        property_id=prop_walkup.id, price=2800, currency=currency,
                        provider="stub_stay", tax_included=True, refundable=True,
                    )),
                    (prop_unknown, providers.Quote(
                        property_id=prop_unknown.id, price=3600, currency=currency,
                        provider="stub_stay", tax_included=True, refundable=True,
                    )),
                ]

        stub = _StubProvider()
        with patch.dict(providers._REGISTRY, {"stub_stay": stub}), \
                patch.object(providers.settings, "stay_providers", return_value=["stub_stay"]):
            sat_res = scan.search(
                "OSA", "2027-02-06", 2, adults=2, persist=True,
                overrides={"must": ["free_cancel", "elevator_access"]},
            )
            tue_res = scan.search(
                "OSA", "2027-02-02", 2, adults=2, persist=True,
                overrides={"must": ["free_cancel", "elevator_access"]},
            )

        self.assertEqual(sat_res["day_bucket"], "weekend_event")
        self.assertIsNotNone(sat_res["band"])
        self.assertEqual(sat_res["band"]["day_bucket"], "weekend_event")
        self.assertEqual(tue_res["day_bucket"], "weekday")
        self.assertIsNotNone(tue_res["band"])
        self.assertEqual(tue_res["band"]["day_bucket"], "weekday")

        with database.get_session() as session:
            sat_row = (session.query(database.StayQuote)
                       .filter(database.StayQuote.city_code == "OSA",
                               database.StayQuote.checkin == "2027-02-06",
                               database.StayQuote.provider == "stub_stay")
                       .one())
            tue_row = (session.query(database.StayQuote)
                       .filter(database.StayQuote.city_code == "OSA",
                               database.StayQuote.checkin == "2027-02-02",
                               database.StayQuote.provider == "stub_stay")
                       .one())
            self.assertEqual(sat_row.day_bucket, "weekend_event")
            self.assertEqual(sat_row.sample_count, 3)
            self.assertEqual(tue_row.day_bucket, "weekday")
            self.assertEqual(tue_row.sample_count, 3)

        kept_ids = {r["property"]["id"] for r in sat_res["results"]}
        self.assertIn(prop_elev.id, kept_ids)
        self.assertIn(prop_unknown.id, kept_ids)  # unknown-is-not-false invariant
        self.assertNotIn(prop_walkup.id, kept_ids)  # rejected via StayPropertyContent.red_flags_json
        self.assertEqual(sat_res["rejected_count"], 1)
        self.assertEqual(sat_res["rejected_reasons"][0]["code"], "missing")
        self.assertIn("elevator_access", sat_res["unverifiable"])


class CrossProviderEntityMatchTests(unittest.TestCase):
    """P1-2: Normalized name + geodistance (<=150m) + strict terms_key matching."""

    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-stay-match-")
        cls.db.start()
        cities.refresh()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()
        cities.refresh()

    def test_geo_distance_and_branch_separation(self):
        p_a = {
            "id": "serpapi:namba-1", "provider": "serpapi", "city_code": "OSA",
            "name": "Dormy Inn Premium Namba", "lat": 34.67200, "lon": 135.50500,
        }
        # 55m away, slightly different wording -> matches
        p_b = {
            "id": "booking_scrape:namba-1", "provider": "booking_scrape", "city_code": "OSA",
            "name": "Dormy Inn Premium Namba Natural Hot Spring", "lat": 34.67235, "lon": 135.50540,
        }
        matched, conf, _, dist = entity_match.is_same_property(p_a, p_b)
        self.assertTrue(matched)
        self.assertLessEqual(dist, 150.0)
        self.assertGreater(conf, 0.7)

        # >150m away (e.g., ~260m) -> does not match via geo
        p_far = {
            "id": "booking_scrape:namba-far", "provider": "booking_scrape", "city_code": "OSA",
            "name": "Dormy Inn Premium Namba", "lat": 34.67430, "lon": 135.50500,
        }
        matched_far, _, reason_far, _ = entity_match.is_same_property(p_a, p_far)
        self.assertFalse(matched_far)
        self.assertEqual(reason_far, "too_far")

        # Different branch names with no close coordinates -> does not match
        b1 = {"id": "serpapi:t1", "provider": "serpapi", "city_code": "OSA", "name": "Toyoko Inn Osaka Namba"}
        b2 = {"id": "amadeus:t2", "provider": "amadeus", "city_code": "OSA", "name": "Toyoko Inn Osaka Umeda"}
        matched_branch, _, _, _ = entity_match.is_same_property(b1, b2)
        self.assertFalse(matched_branch)

    def test_cross_match_compares_only_identical_terms_hash(self):
        p1 = {
            "id": "serpapi:mit-1", "provider": "serpapi", "city_code": "UKY",
            "name": "Mitsui Garden Hotel Kyoto Shijo", "lat": 35.0010, "lon": 135.7550,
        }
        p2 = {
            "id": "booking_scrape:mit-1", "provider": "booking_scrape", "city_code": "UKY",
            "name": "Mitsui Garden Kyoto Shijo", "lat": 35.0014, "lon": 135.7554,
        }
        # Case A: identical terms_key -> comparable match with exact savings
        q1_same = {
            "provider": "serpapi", "price_twd": 4200, "tax_included": True,
            "refundable": True, "breakfast": False, "smoking": "non_smoking",
            "bed_type": "twin", "bath_type": "private",
        }
        q2_same = {
            "provider": "booking_scrape", "price_twd": 3600, "tax_included": True,
            "refundable": True, "breakfast": False, "smoking": "non_smoking",
            "bed_type": "twin", "bath_type": "private",
        }
        res_ok = entity_match.cross_match(
            "UKY", "2027-03-10", 3, 2,
            candidates=[{"property": p1, "quote": q1_same}, {"property": p2, "quote": q2_same}],
        )
        self.assertEqual(res_ok["total_matches"], 1)
        m = res_ok["matches"][0]
        self.assertTrue(m["comparable"])
        self.assertEqual(m["cheapest"]["provider"], "booking_scrape")
        self.assertEqual(m["nightly_diff_twd"], 600.0)
        self.assertEqual(m["savings_twd"], 1800)

        # Case B: differing smoking / unknown terms -> refused!
        q2_diff = {**q2_same, "smoking": None}
        res_diff = entity_match.cross_match(
            "UKY", "2027-03-10", 3, 2,
            candidates=[{"property": p1, "quote": q1_same}, {"property": p2, "quote": q2_diff}],
        )
        self.assertEqual(res_diff["total_matches"], 0)
        self.assertEqual(len(res_diff["unmatched_terms_clusters"]), 1)
        self.assertFalse(res_diff["unmatched_terms_clusters"][0]["comparable"])

    def test_cross_match_api_endpoint_persisted(self):
        prop_a = providers.Property(
            provider="serpapi", provider_id="api-cm-1",
            name="CrossMatch Hotel Kyoto", city_code="UKY",
            lat=35.0030, lon=135.7590,
        )
        prop_b = providers.Property(
            provider="booking_scrape", provider_id="jp/crossmatch-kyoto",
            name="CrossMatch Hotel Kyoto", city_code="UKY",
            lat=35.0032, lon=135.7591,
        )
        store.upsert_property(prop_a)
        store.upsert_property(prop_b)
        store.record_property_quote(
            providers.Quote(
                property_id=prop_a.id, price=4500, currency="TWD", provider="serpapi",
                tax_included=True, refundable=True, breakfast=True,
                smoking="non_smoking", bed_type="twin",
            ),
            "2027-05-10", 2, 2, city_code="UKY",
        )
        store.record_property_quote(
            providers.Quote(
                property_id=prop_b.id, price=3900, currency="TWD", provider="booking_scrape",
                tax_included=True, refundable=True, breakfast=True,
                smoking="non_smoking", bed_type="twin",
            ),
            "2027-05-10", 2, 2, city_code="UKY",
        )
        payload = stay_api.stay_cross_match(city="UKY", checkin="2027-05-10", nights=2, adults=2)
        self.assertEqual(payload["city_code"], "UKY")
        self.assertGreaterEqual(payload["total_matches"], 1)
        hit = next(m for m in payload["matches"] if m["cheapest"]["property_id"] == prop_b.id)
        self.assertEqual(hit["savings_twd"], 1200)


class TestModeIsolationGuardsTests(unittest.TestCase):
    """Fail-closed FLIGHTCLAW_TEST_MODE=1 guards across all external stay providers."""

    def test_unmocked_external_providers_fail_closed_in_test_mode(self):
        with patch.dict(os.environ, {
            "FLIGHTCLAW_TEST_MODE": "1",
            "SERPAPI_API_KEY": "fake-key",
            "AMADEUS_CLIENT_ID": "fake-id",
            "AMADEUS_CLIENT_SECRET": "fake-secret",
            "TRAVELPAYOUTS_TOKEN": "fake-token",
        }):
            with self.assertRaises(HttpError):
                serpapi.SerpApiProvider()._fetch("TYO", "2027-02-04", 3, 2, "TWD")
            with self.assertRaises(HttpError):
                amadeus.AmadeusProvider()._get("/v1/reference-data/locations/hotels/by-geocode", {})
            with self.assertRaises(HttpError):
                amadeus.AmadeusProvider()._access_token()
            with self.assertRaises(HttpError):
                hotellook.HotellookProvider()._fetch("TYO", "2027-02-04", 3, 2, "TWD", 10)
            self.assertIsNone(booking_scrape._scrape("https://www.booking.com", None, 1))
            self.assertIsNone(booking_scrape._http_scrape("https://www.booking.com"))

    def test_mocked_get_json_still_works_under_test_mode(self):
        with patch.dict(os.environ, {"FLIGHTCLAW_TEST_MODE": "1", "SERPAPI_API_KEY": "fake-key"}):
            with patch("stays.serpapi.get_json", return_value={"properties": []}) as m_get:
                out = serpapi.SerpApiProvider()._fetch("TYO", "2027-02-04", 3, 2, "TWD")
        m_get.assert_called_once()
        self.assertEqual(out, {"properties": []})


if __name__ == "__main__":
    unittest.main()
