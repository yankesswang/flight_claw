"""Tests for M2F: Intake (P0-9/P1-5), 16-day Forecast & Proactive Guardian (P1-7),
Flight Status Adapter (P1-10), Companion Share & Voting (P2-2), and Trip Retrospective (P2-3).
"""

import base64
import json
import sys
import unittest
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import climate  # noqa: E402
import database  # noqa: E402
import flight_status  # noqa: E402
import guardian  # noqa: E402
import intake  # noqa: E402
import itinerary  # noqa: E402
import itinerary_versions  # noqa: E402
import notify  # noqa: E402
import routes_trip  # noqa: E402
import trip_bookings  # noqa: E402
import trip_expenses  # noqa: E402
import trip_retro  # noqa: E402
import trip_share  # noqa: E402
import trips  # noqa: E402
import usage  # noqa: E402
import vision  # noqa: E402
from database import (  # noqa: E402
    AlertLog, FlightStatusCache, StayBooking, StayProperty, StayPropertyQuote, StayTrack, get_session,
)
from trip_models import (  # noqa: E402
    ProactiveSuggestion, TripMemory, TripRetrospective, TripShare, TripShareVote,
)
from _dbfixture import TempDatabase  # noqa: E402


def _make_minimal_pdf(text: str) -> bytes:
    """Build a valid minimal PDF containing a zlib-compressed BT/ET text stream."""
    safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT\n/F1 12 Tf\n72 720 Td\n({safe}) Tj\nET\n".encode("latin-1", errors="replace")
    compressed = zlib.compress(stream)
    return (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /Contents 4 0 R >> endobj\n"
        b"4 0 obj << /Length " + str(len(compressed)).encode("ascii") + b" /Filter /FlateDecode >>\n"
        b"stream\n" + compressed + b"\nendstream\nendobj\n%%EOF\n"
    )


def _make_test_app() -> TestClient:
    app = FastAPI()
    app.include_router(routes_trip.router)
    return TestClient(app)


class IntakeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("fc-m2f-intake-")
        cls.db.start()
        cls.client = _make_test_app()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def setUp(self):
        self.trip = trips.create("TPE", "KIX", "2027-04-01", "2027-04-05", name="京都櫻花行")
        self.addCleanup(trips.delete, self.trip["id"])

    def test_max_intake_bytes_returns_413(self):
        oversized = b"A" * (intake.MAX_INTAKE_BYTES + 1)
        with self.assertRaises(intake.IntakeTooLargeError):
            intake.parse_intake(self.trip["id"], raw_bytes=oversized, filename="big.txt")

        res = self.client.post(
            f"/api/trips/{self.trip['id']}/intake/parse",
            files={"file": ("big.txt", oversized, "text/plain")},
        )
        self.assertEqual(res.status_code, 413)

    def test_eml_and_pdf_extraction_produces_uncommitted_draft(self):
        eml = (
            b"Subject: Booking Confirmation #BK9988\r\n"
            b"From: noreply@booking.com\r\n"
            b"Content-Type: text/html; charset=utf-8\r\n\r\n"
            b"<html><body><h1>Hotel Granvia Kyoto</h1>"
            b"<p>Check-in: 2027-04-01 Check-out: 2027-04-05</p>"
            b"<p>Free cancellation until 2027-03-28</p>"
            b"<p>Total TWD 18500</p><script>alert(1)</script></body></html>"
        )
        draft = intake.parse_intake(
            self.trip["id"], raw_bytes=eml, filename="hotel.eml", use_llm=False
        )
        self.assertTrue(draft["draft"])
        self.assertFalse(draft["committed"])
        self.assertEqual(draft["kind"], "stay")
        self.assertEqual(draft["fields"]["checkin_date"], "2027-04-01")
        self.assertEqual(draft["fields"]["checkout_date"], "2027-04-05")
        self.assertEqual(draft["fields"]["free_cancel_until"], "2027-03-28")
        self.assertNotIn("alert(1)", draft["extracted_text_preview"])
        # Confirm nothing was written to DB yet
        self.assertEqual(trip_bookings.stays(self.trip["id"]), [])

        pdf_bytes = _make_minimal_pdf("Ichiran Ramen Receipt JPY 2400 2027-04-02")
        pdf_text = intake.extract_text_from_pdf(pdf_bytes)
        self.assertIn("Ichiran Ramen Receipt JPY 2400", pdf_text)

    def test_vision_draft_and_deterministic_commit_for_all_kinds(self):
        mock_response = {
            "kind": "expense",
            "confidence": 0.94,
            "fields": {
                "title": "一蘭拉麵 京都河原町店",
                "amount": 2400,
                "currency": "JPY",
                "category": "food",
                "spent_on": "2027-04-02",
            },
            "warnings": [],
        }
        img_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfakeimg").decode("ascii")
        with patch.object(vision, "complete_vision_json", return_value=mock_response) as m_vis:
            draft_res = self.client.post(
                f"/api/trips/{self.trip['id']}/intake/parse",
                json={
                    "filename": "receipt.png",
                    "content_type": "image/png",
                    "content_base64": img_b64,
                },
            )
            self.assertEqual(draft_res.status_code, 200)
            draft = draft_res.json()
            self.assertTrue(m_vis.called)
            self.assertEqual(draft["kind"], "expense")
            self.assertFalse(draft["committed"])
            self.assertEqual(trip_expenses.expenses(self.trip["id"]), [])

        # Commit expense via REST
        commit_exp = self.client.post(
            f"/api/trips/{self.trip['id']}/intake/commit",
            json={"kind": "expense", "fields": {**draft["fields"], "amount_twd": 510}},
        )
        self.assertEqual(commit_exp.status_code, 201)
        exps = trip_expenses.expenses(self.trip["id"])
        self.assertEqual(len(exps), 1)
        self.assertEqual(exps[0]["title"], "一蘭拉麵 京都河原町店")
        self.assertEqual(exps[0]["amount_twd"], 510.0)

        # Commit stay
        commit_stay = intake.commit_intake(
            self.trip["id"],
            "stay",
            {
                "name": "京都格蘭比亞飯店",
                "checkin_date": "2027-04-01",
                "checkout_date": "2027-04-05",
                "confirmation": "CONF-STAY-1",
                "price_twd": 18500,
                "free_cancel_until": "2027-03-28",
            },
        )
        self.assertTrue(commit_stay["ok"])
        self.assertEqual(len(trip_bookings.stays(self.trip["id"])), 1)

        # Commit reservation
        commit_res = intake.commit_intake(
            self.trip["id"],
            "reservation",
            {"title": "HARUKA 特急", "kind": "train", "start_at": "2027-04-01 13:30", "price_twd": 450},
        )
        self.assertTrue(commit_res["ok"])
        self.assertEqual(len(trip_bookings.reservations(self.trip["id"])), 1)

        # Commit flight
        commit_flt = intake.commit_intake(
            self.trip["id"],
            "flight",
            {"pnr": "PNR777", "airline": "CI", "outbound_dep": "2027-04-01 08:30", "booked_flight_twd": 13200},
        )
        self.assertTrue(commit_flt["ok"])
        updated = trips.get(self.trip["id"])
        self.assertEqual(updated["pnr"], "PNR777")
        self.assertEqual(updated["status"], "booked")

    def test_extract_places_offline_guard_and_verified_candidate_import(self):
        # Under FLIGHTCLAW_TEST_MODE=1, live URL fetching fails closed
        url_res = intake.extract_places_from_source(self.trip["id"], "https://example.com/kyoto-blog")
        self.assertEqual(url_res["added"], [])
        self.assertTrue(url_res["warnings"])

        # Stub LLM + Places search to verify deterministic verification & candidate import
        llm_places = {
            "places": [
                {"name": "清水寺", "query": "京都 清水寺", "kind": "sight", "note": "早上去人少"},
                {"name": "京都市區", "query": "京都市", "kind": "sight"},
                {"name": "幽靈不存在店", "query": "京都 幽靈不存在店", "kind": "food"},
            ]
        }

        def fake_places_search(query, *, limit=1, expected_name="", trip_id=None, **kw):
            if "清水寺" in query:
                return {
                    "places": [{
                        "place_id": "pid_kiyomizu",
                        "name": "清水寺",
                        "address": "京都府京都市東山區清水1丁目294",
                        "lat": 34.9949,
                        "lon": 135.7850,
                        "place_like": True,
                        "hours_json": None,
                    }],
                    "expected_name_found": True,
                }
            if "京都市" in query:
                return {
                    "places": [{
                        "place_id": "pid_kyoto_admin",
                        "name": "京都市",
                        "lat": 35.0116,
                        "lon": 135.7681,
                        "place_like": False,
                    }],
                }
            return {"places": [], "expected_name_found": False}

        with (
            patch.object(intake.agent, "complete_json", return_value=llm_places),
            patch.object(intake.maps_places, "search", side_effect=fake_places_search),
        ):
            res = self.client.post(
                f"/api/trips/{self.trip['id']}/extract-places",
                json={"url_or_text": "推薦清水寺、京都市區、幽靈不存在店", "import_to_candidates": True},
            )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(len(body["added"]), 1)
        self.assertEqual(body["added"][0]["name"], "清水寺")
        self.assertEqual(body["added"][0]["status"], "candidate")
        self.assertIsNone(body["added"][0]["day_index"])
        self.assertEqual(len(body["unverified"]), 2)

        plan = itinerary.plan(self.trip["id"])
        self.assertEqual([c["name"] for c in plan["candidates"]], ["清水寺"])


class ClimateAndGuardianTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("fc-m2f-guard-")
        cls.db.start()
        cls.client = _make_test_app()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def setUp(self):
        start = (datetime.now(timezone.utc).date() + timedelta(days=3)).isoformat()
        end = (datetime.now(timezone.utc).date() + timedelta(days=5)).isoformat()
        self.d1, self.d2, self.d3 = start, (datetime.now(timezone.utc).date() + timedelta(days=4)).isoformat(), end
        self.trip = trips.create("TPE", "KIX", start, end, name="護航測試行")
        self.addCleanup(trips.delete, self.trip["id"])

    def test_forecast_16d_fails_closed_in_test_mode(self):
        fc = climate.forecast_16d(35.0116, 135.7681, start_date=self.d1, end_date=self.d3)
        self.assertFalse(fc["available"])
        self.assertEqual(fc["heavy_rain_days"], [])

    def test_guardian_detects_rain_and_rebook_dedups_notify_and_applies_checkpoint(self):
        itinerary.ensure_days(self.trip["id"])
        outdoor = itinerary.add_item(
            self.trip["id"], "嵐山竹林小徑", day_index=2, kind="sight",
            lat=35.0168, lon=135.6713, dwell_min=60,
        )
        indoor_cand = itinerary.add_item(
            self.trip["id"], "京都鐵道博物館", day_index=None, kind="sight",
            lat=34.9870, lon=135.7426, dwell_min=120,
        )
        self.assertIsNotNone(outdoor)
        self.assertIsNotNone(indoor_cand)

        # Seed a booked stay + >=15% cheaper refundable quote
        stay_res = trip_bookings.add_stay(
            self.trip["id"],
            name="Hotel Kyoto",
            checkin_date=self.d1,
            checkout_date=self.d3,
            price_twd=10000.0,  # 2 nights => 5000/night
            free_cancel_until=self.d1,
        )
        self.assertIn("stay", stay_res)
        with get_session() as session:
            prop = StayProperty(
                id="prop_kyoto_1",
                provider="booking",
                provider_id="bk1",
                city_code="OSA",
                name="Hotel Kyoto",
                stars=4,
                rating=8.8,
            )
            session.add(prop)
            session.flush()
            session.add(StayPropertyQuote(
                property_id="prop_kyoto_1",
                checkin=self.d1,
                nights=2,
                adults=2,
                provider="booking",
                price=4000.0,
                currency="TWD",
                price_twd=4000.0,  # 20% cheaper than 5000/night
                refundable=1,
            ))
            session.commit()

        fake_forecast = {
            "daily": {
                "time": [self.d1, self.d2, self.d3],
                "temperature_2m_max": [18.0, 15.0, 19.0],
                "temperature_2m_min": [10.0, 9.0, 11.0],
                "precipitation_sum": [0.0, 32.5, 0.2],
                "precipitation_probability_max": [10, 90, 20],
                "weathercode": [1, 65, 2],
            }
        }
        sent_messages: list[str] = []

        def fake_send(msg, timeout=10):
            sent_messages.append(msg)
            return True, None

        with (
            patch.object(climate, "_fetch_forecast", return_value=fake_forecast),
            patch.object(notify, "send", side_effect=fake_send),
        ):
            res1 = guardian.check_trip(self.trip["id"], notify_user=True)
            res2 = guardian.check_trip(self.trip["id"], notify_user=True)

        self.assertEqual(len(sent_messages), 2, "Only newly created suggestions should trigger Telegram once")
        self.assertEqual(len(res1["suggestions"]), 2)
        self.assertEqual(len(res2["suggestions"]), 2)
        kinds = {s["kind"]: s for s in res1["suggestions"]}
        self.assertIn("rain_backup", kinds)
        self.assertIn("stay_rebook", kinds)

        rain_sug = kinds["rain_backup"]
        apply_res = self.client.post(
            f"/api/trips/{self.trip['id']}/guardian/{rain_sug['id']}/apply"
        )
        self.assertEqual(apply_res.status_code, 200)
        self.assertEqual(apply_res.json()["suggestion"]["status"], "applied")

        plan_after = itinerary.plan(self.trip["id"])
        day2_names = [i["name"] for i in plan_after["days"][1]["items"]]
        cand_names = [c["name"] for c in plan_after["candidates"]]
        self.assertIn("京都鐵道博物館", day2_names)
        self.assertIn("嵐山竹林小徑", cand_names)

        versions = itinerary_versions.list_versions(self.trip["id"])
        self.assertTrue(any(v["trigger"] == "guardian_rain_backup" for v in versions))

        rebook_sug = kinds["stay_rebook"]
        dismiss_res = self.client.post(
            f"/api/trips/{self.trip['id']}/guardian/{rebook_sug['id']}/dismiss"
        )
        self.assertEqual(dismiss_res.status_code, 200)
        self.assertEqual(dismiss_res.json()["suggestion"]["status"], "dismissed")


class FlightStatusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("fc-m2f-flt-")
        cls.db.start()
        cls.client = _make_test_app()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def test_test_mode_guard_and_90min_delay_recomputes_day1_and_notifies(self):
        now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        dep_dt = now + timedelta(hours=6)
        arr_dt = dep_dt + timedelta(hours=3)
        trip = trips.create(
            "TPE", "KIX", dep_dt.strftime("%Y-%m-%d"), (dep_dt + timedelta(days=3)).strftime("%Y-%m-%d"),
            name="航班延誤測試",
        )
        self.addCleanup(trips.delete, trip["id"])
        trips.update(
            trip["id"],
            status="booked",
            outbound_dep=dep_dt.strftime("%Y-%m-%d %H:%M"),
            outbound_arr=arr_dt.strftime("%Y-%m-%d %H:%M"),
        )
        itinerary.ensure_days(trip["id"])
        itinerary.add_item(trip["id"], "大阪城", day_index=1, lat=34.6873, lon=135.5262, dwell_min=60)
        itinerary.schedule_day(trip["id"], 1)

        # Unmocked test mode fails closed
        blocked = flight_status.get_status("CI156", trip["depart_date"], trip_id=trip["id"])
        self.assertFalse(blocked["available"])

        # Mock AeroDataBox with 120-minute delay
        mock_status = {
            "provider": "aerodatabox",
            "flight_number": "CI156",
            "flight_date": trip["depart_date"],
            "status": "Delayed",
            "dep_delay_min": 120,
            "terminal": "T2",
            "gate": "D4",
            "scheduled_dep": dep_dt.strftime("%Y-%m-%d %H:%M"),
            "estimated_dep": (dep_dt + timedelta(minutes=120)).strftime("%Y-%m-%d %H:%M"),
        }
        sent = []

        def fake_send(text, timeout=10):
            sent.append(text)
            return True, None

        def fake_fetch(fn, fdate, provider=None):
            usage.record("aerodatabox", "flight_status", subject=f"{fn}:{fdate}", ok=True)
            return mock_status

        with (
            patch.object(flight_status, "_fetch", side_effect=fake_fetch),
            patch.object(notify, "send", side_effect=fake_send),
        ):
            res = self.client.get(
                f"/api/trips/{trip['id']}/flight-status",
                params={"flight_number": "CI156"},
            )
            self.assertEqual(res.status_code, 200)
            body = res.json()
            self.assertTrue(body["available"])
            self.assertTrue(body["significant_delay"])
            self.assertEqual(body["dep_delay_min"], 120)
            self.assertIn("day1_preview", body)
            self.assertIsNotNone(body["day1_preview"])
            self.assertEqual(len(sent), 1)
            self.assertIn("CI156", sent[0])

            # Second call hits FlightStatusCache and does not re-send Telegram
            res_cached = flight_status.get_status(
                "CI156", trip["depart_date"], trip_id=trip["id"], now=now
            )
            self.assertTrue(res_cached["cached"])
            self.assertEqual(len(sent), 1)

        with get_session() as session:
            cached_row = session.get(FlightStatusCache, f"CI156:{trip['depart_date']}")
            self.assertIsNotNone(cached_row)
            self.assertEqual(cached_row.dep_delay_min, 120)
            alerts = session.query(AlertLog).filter(AlertLog.kind == "flight_status").all()
            self.assertEqual(len(alerts), 1)


class ShareAndRetroTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("fc-m2f-share-")
        cls.db.start()
        cls.client = _make_test_app()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def setUp(self):
        self.trip = trips.create("TPE", "TYO", "2027-05-01", "2027-05-04", name="東京行 <script>alert(1)</script>")
        self.addCleanup(trips.delete, self.trip["id"])
        trips.update(
            self.trip["id"],
            status="booked",
            pnr="SECRET_PNR_999",
            booked_flight_twd=14500,
        )
        trip_bookings.add_stay(
            self.trip["id"],
            name="新宿飯店",
            checkin_date="2027-05-01",
            checkout_date="2027-05-04",
            confirmation="STAY_CONF_888",
            price_twd=21000,
        )
        trip_expenses.set_travelers(self.trip["id"], ["Alice", "Bob"])
        trip_expenses.add(
            self.trip["id"],
            title="秘密伴手禮帳單",
            amount=3500,
            currency="TWD",
            category="shopping",
            paid_by="Alice",
        )
        itinerary.ensure_days(self.trip["id"])
        self.item = itinerary.add_item(
            self.trip["id"], "淺草寺", day_index=1, kind="sight",
            lat=35.7148, lon=139.7967, note="必吃 <img src=x onerror=alert(2)>",
        )
        self.cand = itinerary.add_item(
            self.trip["id"], "晴空塔", day_index=None, kind="sight",
            lat=35.7101, lon=139.8107,
        )
        itinerary.schedule_day(self.trip["id"], 1)

    def test_share_redaction_expiry_and_xss_escaping(self):
        create_res = self.client.post(f"/api/trips/{self.trip['id']}/share", json={"ttl_days": 7})
        self.assertEqual(create_res.status_code, 201)
        token = create_res.json()["token"]

        # Cast vote with XSS payload in voter_name and comment
        vote_res = self.client.post(
            f"/api/share/{token}/vote",
            json={
                "item_key": f"item:{self.cand['id']}",
                "voter_name": "<script>evil()</script>",
                "vote": 1,
                "comment": "<img src=x onerror=alert(3)> 想去!",
            },
        )
        self.assertEqual(vote_res.status_code, 201)
        stored_vote = vote_res.json()["vote"]
        self.assertNotIn("<script>", stored_vote["voter_name"])
        self.assertNotIn("<img", stored_vote["comment"])

        html_res = self.client.get(f"/share/{token}")
        self.assertEqual(html_res.status_code, 200)
        body = html_res.text
        # Strict redaction checks
        self.assertNotIn("SECRET_PNR_999", body)
        self.assertNotIn("STAY_CONF_888", body)
        self.assertNotIn("14500", body)
        self.assertNotIn("21000", body)
        self.assertNotIn("秘密伴手禮帳單", body)
        # Strict XSS escaping checks
        self.assertNotIn("<script>alert(1)</script>", body)
        self.assertNotIn("<script>evil()</script>", body)
        self.assertNotIn("<img src=x onerror=alert(2)>", body)
        self.assertNotIn("<img src=x onerror=alert(3)>", body)
        self.assertIn("&lt;script&gt;", body)

        # Downloadable HTML export
        dl_res = self.client.get(f"/share/{token}?download=1")
        self.assertEqual(dl_res.status_code, 200)
        self.assertIn("attachment", dl_res.headers.get("content-disposition", ""))

        # Expired token returns 410
        with get_session() as session:
            row = session.get(TripShare, token)
            row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
            session.commit()
        self.assertEqual(self.client.get(f"/share/{token}").status_code, 410)
        self.assertEqual(
            self.client.post(
                f"/api/share/{token}/vote",
                json={"item_key": "item:1", "voter_name": "Bob", "vote": 1},
            ).status_code,
            410,
        )

        # Revoked token returns 410
        with get_session() as session:
            row = session.get(TripShare, token)
            row.expires_at = datetime.now(timezone.utc) + timedelta(days=5)
            row.active = 0
            session.commit()
        self.assertEqual(self.client.get(f"/share/{token}").status_code, 410)

    def test_retrospective_generation_and_exports_and_memory(self):
        gen_res = self.client.post(
            f"/api/trips/{self.trip['id']}/retrospective",
            json={"rating": 5, "pace_feedback": "適中", "notes": "淺草寺很棒"},
        )
        self.assertEqual(gen_res.status_code, 200)
        data = gen_res.json()
        self.assertEqual(data["rating"], 5)
        self.assertEqual(data["stats"]["visited_pois_count"], 1)
        self.assertIn("淺草寺", data["report_md"])
        self.assertIn("Alice", data["report_md"])
        self.assertIn("Bob", data["report_md"])

        md_exp = self.client.get(f"/api/trips/{self.trip['id']}/retrospective/export?format=md")
        self.assertEqual(md_exp.status_code, 200)
        self.assertIn("回憶日誌與花費覆盤報告", md_exp.text)

        html_exp = self.client.get(f"/api/trips/{self.trip['id']}/retrospective/export?format=html")
        self.assertEqual(html_exp.status_code, 200)
        self.assertIn("淺草寺", html_exp.text)
        self.assertNotIn("<script>alert(1)</script>", html_exp.text)

        with get_session() as session:
            retro_row = session.get(TripRetrospective, self.trip["id"])
            self.assertIsNotNone(retro_row)
            mem_row = (
                session.query(TripMemory)
                .filter(TripMemory.trip_id == self.trip["id"], TripMemory.key == "retrospective_summary")
                .one_or_none()
            )
            self.assertIsNotNone(mem_row)
            mem_data = json.loads(mem_row.value_json)
            self.assertEqual(mem_data["rating"], 5)

    def test_wave2_tool_specs_exposed(self):
        all_specs = (
            intake.TOOL_SPECS
            + guardian.TOOL_SPECS
            + flight_status.TOOL_SPECS
            + trip_share.TOOL_SPECS
            + trip_retro.TOOL_SPECS
        )
        names = {s["schema"]["function"]["name"] for s in all_specs}
        self.assertEqual(
            names,
            {
                "parse_travel_intake",
                "extract_places_from_source",
                "get_guardian_suggestions",
                "get_flight_status",
                "create_trip_share",
                "generate_trip_retrospective",
            },
        )
        for spec in all_specs:
            self.assertTrue(callable(spec["impl"]))
            self.assertIn("mutating", spec)


if __name__ == "__main__":
    unittest.main()
