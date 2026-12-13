"""The paths a person actually walks, end to end.

Each of these crosses several modules, which is the point: the individual units
are covered elsewhere, and the failures that actually hurt are the ones that
live in the seams — a tracked route whose alert rule never got created, a scan
that resumes after an interruption and double-counts, a Telegram outage that
silently consumes the daily quota.

Nothing here touches the network: the searcher is stubbed at scan_ops._attempt
and the notifier at notify.send.
"""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import alerts  # noqa: E402
import api  # noqa: E402
import database  # noqa: E402
import jobs  # noqa: E402
import notify  # noqa: E402
import scan_ops  # noqa: E402
import source_health  # noqa: E402
import status as run_status  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
from _dbfixture import TempDatabase, add_price, make_flight  # noqa: E402


class FakeLeg:
    airline = type("A", (), {"value": "China Airlines", "name": "CI"})()


class FakeFlight:
    legs = [FakeLeg()]

    def __init__(self, price):
        self.price = float(price)


class TrackToScanToNotifyTests(unittest.TestCase):
    def setUp(self):
        self._autostart = jobs.AUTOSTART_WORKER
        jobs.AUTOSTART_WORKER = False
        self.db = TempDatabase(prefix="flightclaw-e2e-")
        self.db.start()
        self.client = TestClient(api.app)
        self._real_attempt = scan_ops._attempt
        self._real_send = notify.send
        self.sent = []
        notify.send = lambda text, timeout=10: (self.sent.append(text), (True, None))[1]

    def tearDown(self):
        scan_ops._attempt = self._real_attempt
        notify.send = self._real_send
        jobs.AUTOSTART_WORKER = self._autostart
        self.db.stop()

    def _stub_price(self, price, currency="TWD"):
        scan_ops._attempt = lambda f: (source_health.OK, FakeFlight(price), currency, None)

    def _track(self, target_price=None):
        self._stub_price(9000)
        # POST /api/flights runs its own search; stub that layer too.
        import search_utils

        real = api.search_with_currency
        api.search_with_currency = lambda filters, top_n=1, interactive=False: (
            [(FakeFlight(9000), "token")], "TWD",
        )
        try:
            return self.client.post("/api/flights", json={
                "origin": "TPE", "destination": "NRT", "date": "2027-01-15",
                "target_price": target_price, "board": "測試",
            })
        finally:
            api.search_with_currency = real

    def test_tracking_a_route_returns_when_it_updates_and_what_will_notify(self):
        """「已新增追蹤：TPE-NRT-…」 answered none of the questions you have."""
        response = self._track(target_price=8000)
        self.assertEqual(response.status_code, 201)
        payload = response.json()
        self.assertEqual(payload["id"], "TPE-NRT-2027-01-15")
        self.assertIn("低於目標價", payload["alert_summary"])
        self.assertIn("每天", payload["next_scan"]["label"])
        # The rule row exists from the start, not on first edit.
        self.assertFalse(alerts.get_rule(payload["id"])["default"])

    def test_a_nonstop_track_stays_nonstop_from_creation_through_the_scan(self):
        """轉機條件是追蹤的一部分，不是搜尋當下的一次性選項。

        以前新增追蹤的表單沒有這一欄，所以一條「只要直飛」的航線存進去是
        ANY —— 之後每天掃到的低價可能是一條你根本不會訂的轉機航班，而畫面上
        看不出差別。這裡守住整條路：建立時的搜尋、存進 DB 的欄位、以及夜間
        掃描重建 filters 時，用的都得是 NON_STOP。
        """
        from fli.models import MaxStops

        seen = []
        self._stub_price(9000)
        real = api.search_with_currency

        def fake_search(filters, top_n=1, interactive=False):
            seen.append(filters.stops)
            return [(FakeFlight(9000), "token")], "TWD"

        api.search_with_currency = fake_search
        try:
            response = self.client.post("/api/flights", json={
                "origin": "TPE", "destination": "NRT", "date": "2027-01-15",
                "stops": "NON_STOP", "board": "測試",
            })
        finally:
            api.search_with_currency = real

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["stops"], "NON_STOP")
        self.assertEqual(seen, [MaxStops.NON_STOP])

        # 夜間掃描自己重建 filters，讀的是 DB 上那一欄 —— 它也得拿到同一個條件。
        scanned = []
        scan_ops._attempt = lambda f: (
            scanned.append(f.stops),
            (source_health.OK, FakeFlight(8000), "TWD", None),
        )[1]
        job = self.client.post("/api/flights/check").json()["job"]
        jobs.run_job(job["id"], sleep=lambda _s: None)
        self.assertEqual(scanned, ["NON_STOP"])

    def test_a_round_trip_track_exposes_each_leg_in_its_history(self):
        """The drawer's 每次記錄明細 needs 去程 / 回程 separately from day one,
        not only after the first nightly scan."""
        self._stub_price(9000)
        real = api.search_with_currency

        def fake_search(filters, top_n=1, interactive=False):
            return [(FakeFlight(4200), "token")], "TWD"

        api.search_with_currency = fake_search
        try:
            response = self.client.post("/api/flights", json={
                "origin": "TPE", "destination": "KIX", "date": "2027-01-29",
                "return_date": "2027-02-14", "board": "測試",
            })
        finally:
            api.search_with_currency = real
        self.assertEqual(response.status_code, 201)
        payload = response.json()
        self.assertEqual(payload["current_price"]["best_price"], 8400)
        legs = payload["history"][0]["legs"]
        self.assertEqual(legs["outbound"]["price_twd"], 4200)
        self.assertEqual(legs["return"]["price_twd"], 4200)
        self.assertEqual(legs["outbound"]["date"], "2027-01-29")
        self.assertEqual(legs["return"]["date"], "2027-02-14")
        self.assertEqual(legs["return"]["origin"], "KIX")

    def test_a_new_route_records_provenance_on_its_first_price(self):
        payload = self._track().json()
        history = payload["history"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["provenance"]["source"], "live_search")
        self.assertEqual(history[0]["provenance"]["raw_currency"], "TWD")

    def test_refresh_returns_a_job_immediately_rather_than_scanning_inline(self):
        self._track()
        response = self.client.post("/api/flights/check")
        self.assertEqual(response.status_code, 202)
        body = response.json()
        self.assertTrue(body["created"])
        self.assertEqual(body["job"]["status"], "queued")

        # Pressing again attaches to the same job instead of starting a second.
        again = self.client.post("/api/flights/check").json()
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["job"]["id"], body["job"]["id"])

    def test_full_flow_track_scan_then_notify_on_target(self):
        self._track(target_price=8500)
        self._stub_price(8000)

        job = self.client.post("/api/flights/check").json()["job"]
        finished = jobs.run_job(job["id"], sleep=lambda _s: None)
        self.assertEqual(finished["status"], "done")
        self.assertEqual(finished["done"], 1)

        # The daily check is what decides and sends; drive it directly.
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "daily_check", str(ROOT / "scripts" / "daily_check.py"),
        )
        daily = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(daily)
        summary = daily.run()

        self.assertEqual(summary["ok"], 1)
        self.assertEqual(summary["alerts"], 1)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("達標", self.sent[0])
        self.assertEqual(notify.sent_today("TPE-NRT-2027-01-15"), 1)

    def test_a_scan_interrupted_midway_resumes_without_double_counting(self):
        """A killed process must not leave a row that blocks all future scans."""
        self._track()
        with database.get_session() as session:
            session.add(make_flight("TPE-ICN-2027-01-20", destination="ICN", board="測試"))
            session.commit()

        job = self.client.post("/api/flights/check").json()["job"]
        with database.get_session() as session:
            row = session.get(database.ScanJob, job["id"])
            row.status = "running"
            row.done = 1
            row.total = 2
            row.started_at = datetime.now(timezone.utc) - timedelta(hours=6)
            session.commit()

        self.assertEqual(jobs.reconcile_stale_jobs(), 1)
        self.assertEqual(jobs.get_job(job["id"])["status"], "failed")

        self._stub_price(7000)
        resumed = self.client.post("/api/flights/check").json()
        self.assertTrue(resumed["created"])
        finished = jobs.run_job(resumed["job"]["id"], sleep=lambda _s: None)
        self.assertEqual(finished["total"], 2)
        self.assertEqual(finished["done"], 2)

    def test_rate_limited_scan_keeps_the_last_good_price_visible(self):
        self._track()
        scan_ops._attempt = lambda f: (source_health.RATE_LIMITED, None, None, "HTTP 429")

        job = self.client.post("/api/flights/check").json()["job"]
        finished = jobs.run_job(job["id"], sleep=lambda _s: None)
        self.assertEqual(finished["failed"], 1)

        # The card still shows a price, explicitly labelled as held over.
        payload = self.client.get("/api/flights/TPE-NRT-2027-01-15/history").json()
        self.assertIsNotNone(payload["current_price"]["best_price"])
        self.assertEqual(len(payload["history"]), 1)   # no bogus row written

    def test_a_telegram_outage_does_not_consume_the_daily_quota(self):
        """Otherwise a broken channel silently mutes the next day's real alert."""
        notify.send = lambda text, timeout=10: (False, "HTTP 502")
        notify.record("TPE-NRT-2027-01-15", 3, "🎯達標", 8000,
                      delivered=False, error="HTTP 502")
        self.assertEqual(notify.sent_today("TPE-NRT-2027-01-15"), 0)
        self.assertFalse(notify.health()["healthy"])

    def test_retry_failed_endpoint_only_queues_what_actually_failed(self):
        self._track()
        run_status.record_run(
            "daily_check", "partial", datetime.now(timezone.utc),
            ok_count=0, failed_count=1,
            failures=[{
                "flight_id": "TPE-NRT-2027-01-15", "route": "TPE → NRT",
                "category": source_health.RATE_LIMITED, "retryable": True,
            }],
        )
        response = self.client.post("/api/jobs/retry-failed").json()
        self.assertEqual(response["count"], 1)
        self.assertEqual(response["job"]["kind"], "retry_failed")

    def test_retry_with_nothing_failed_says_so_instead_of_queueing_a_no_op(self):
        response = self.client.post("/api/jobs/retry-failed").json()
        self.assertIsNone(response["job"])
        self.assertIn("沒有", response["message"])


class SystemStatusTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-status-")
        self.db.start()
        self.client = TestClient(api.app)

    def tearDown(self):
        self.db.stop()

    def test_status_answers_did_last_night_s_job_finish(self):
        run_status.record_run("rolling_scan", "ok",
                              datetime.now(timezone.utc) - timedelta(hours=6),
                              ok_count=8, rate_limited_count=3)
        snapshot = self.client.get("/api/system/status").json()
        scan = next(s for s in snapshot["schedules"] if s["kind"] == "rolling_scan")
        self.assertTrue(scan["healthy"])
        self.assertFalse(scan["overdue"])
        self.assertEqual(scan["last_run"]["ok_count"], 8)
        self.assertIsNotNone(scan["next_run_at"])
        self.assertEqual(snapshot["rate_limits"]["rate_limited"], 3)

    def test_a_job_that_has_not_run_in_days_is_flagged_overdue(self):
        run_status.record_run("daily_check", "ok",
                              datetime.now(timezone.utc) - timedelta(days=3))
        snapshot = self.client.get("/api/system/status").json()
        check = next(s for s in snapshot["schedules"] if s["kind"] == "daily_check")
        self.assertTrue(check["overdue"])
        self.assertFalse(check["healthy"])

    def test_a_job_that_never_ran_is_overdue_rather_than_silently_fine(self):
        snapshot = self.client.get("/api/system/status").json()
        self.assertTrue(all(s["overdue"] for s in snapshot["schedules"]))

    def test_failed_items_come_only_from_the_most_recent_run(self):
        """Replaying last week's failures would hammer routes that since recovered."""
        old = [{"flight_id": "OLD", "route": "old", "category": "error", "retryable": True}]
        new = [{"flight_id": "NEW", "route": "new", "category": "error", "retryable": True}]
        run_status.record_run("daily_check", "partial",
                              datetime.now(timezone.utc) - timedelta(days=2), failures=old)
        run_status.record_run("daily_check", "partial",
                              datetime.now(timezone.utc), failures=new)
        ids = [item["flight_id"] for item in run_status.failed_items()]
        self.assertEqual(ids, ["NEW"])

    def test_non_retryable_items_are_not_offered_for_retry(self):
        run_status.record_run("daily_check", "partial", datetime.now(timezone.utc), failures=[
            {"flight_id": "A", "category": source_health.NOT_ON_SALE, "retryable": False},
            {"flight_id": "B", "category": source_health.RATE_LIMITED, "retryable": True},
        ])
        self.assertEqual([i["flight_id"] for i in run_status.failed_items()], ["B"])

    def test_status_reports_schema_version_and_no_pending_migrations(self):
        snapshot = self.client.get("/api/system/status").json()
        self.assertGreater(snapshot["database"]["schema_version"], 0)
        self.assertEqual(snapshot["database"]["pending_migrations"], [])


class HubIntegrationTests(unittest.TestCase):
    """M3 hub integration across mounted routers, schedulers, and job kinds."""

    def setUp(self):
        self._autostart = jobs.AUTOSTART_WORKER
        jobs.AUTOSTART_WORKER = False
        self.db = TempDatabase(prefix="flightclaw-hub-e2e-")
        self.db.start()
        self.client = TestClient(api.app)

    def tearDown(self):
        jobs.AUTOSTART_WORKER = self._autostart
        self.db.stop()

    def test_shopping_share_vote_and_transit_passes_via_api(self):
        trip_res = self.client.post("/api/trips", json={
            "name": "關西五日整合測試",
            "origin": "TPE",
            "destination": "KIX",
            "depart_date": "2027-06-10",
            "return_date": "2027-06-14",
            "adults": 2,
            "rooms": 1,
            "status": "booked",
            "pnr": "SECRET999",
            "booked_flight_twd": 22000,
        })
        self.assertEqual(trip_res.status_code, 201, trip_res.text)
        trip_id = trip_res.json()["id"]

        # 1. Shopping router mounted in api.py
        add_shop = self.client.post(f"/api/trips/{trip_id}/shopping", json={
            "title": "抹茶餅乾",
            "area_name": "宇治",
            "est_jpy": 3200,
            "tax_free_eligible": True,
            "weight_kg": 0.6,
        })
        self.assertEqual(add_shop.status_code, 201, add_shop.text)
        item_id = add_shop.json()["item"]["id"]

        list_shop = self.client.get(f"/api/trips/{trip_id}/shopping")
        self.assertEqual(list_shop.status_code, 200)
        self.assertEqual(len(list_shop.json()["items"]), 1)

        patch_shop = self.client.patch(f"/api/trips/shopping/{item_id}", json={"bought": True})
        self.assertEqual(patch_shop.status_code, 200)
        self.assertTrue(patch_shop.json()["item"]["bought"])

        del_shop = self.client.delete(f"/api/trips/shopping/{item_id}")
        self.assertEqual(del_shop.status_code, 200)

        # 2. Transit passes route mounted & reachable
        passes_res = self.client.get(f"/api/trips/{trip_id}/transit-passes")
        self.assertEqual(passes_res.status_code, 200, passes_res.text)
        self.assertIn("passes", passes_res.json())

        # 3. Companion share & vote routes reachable and redact sensitive fields
        share_res = self.client.post(f"/api/trips/{trip_id}/share", json={"ttl_days": 7})
        self.assertEqual(share_res.status_code, 201, share_res.text)
        token = share_res.json()["token"]

        page = self.client.get(f"/share/{token}")
        self.assertEqual(page.status_code, 200)
        self.assertIn("關西五日整合測試", page.text)
        self.assertNotIn("SECRET999", page.text)

        vote_res = self.client.post(f"/api/share/{token}/vote", json={
            "item_key": "item:1", "voter_name": "Alice", "vote": 1, "comment": "想去!",
        })
        self.assertEqual(vote_res.status_code, 201, vote_res.text)
        self.assertTrue(vote_res.json()["ok"])

    def test_guardian_and_flight_status_jobs_and_schedulers_offline(self):
        # Create a booked trip so jobs & schedulers exercise real paths safely offline
        trip_res = self.client.post("/api/trips", json={
            "name": "護航排程測試",
            "origin": "TPE",
            "destination": "NRT",
            "depart_date": (datetime.now(timezone.utc) + timedelta(days=5)).date().isoformat(),
            "return_date": (datetime.now(timezone.utc) + timedelta(days=9)).date().isoformat(),
            "adults": 2,
            "rooms": 1,
            "status": "booked",
        })
        self.assertEqual(trip_res.status_code, 201)
        trip_id = trip_res.json()["id"]

        g_job, created = jobs.enqueue("guardian_check", {"trip_id": trip_id, "notify_user": False})
        self.assertTrue(created)
        g_done = jobs.run_job(g_job["id"], sleep=lambda _s: None)
        self.assertEqual(g_done["status"], "done")
        self.assertEqual(g_done["done"], 1)

        f_job, f_created = jobs.enqueue("flight_status_check", {"trip_id": trip_id, "notify_user": False})
        self.assertTrue(f_created)
        f_done = jobs.run_job(f_job["id"], sleep=lambda _s: None)
        self.assertEqual(f_done["status"], "done")
        self.assertEqual(f_done["done"], 1)

        # stay_check.run_scan() + check_rebooking_guardian() run cleanly offline
        import importlib.util
        spec = importlib.util.spec_from_file_location("stay_check", str(ROOT / "scripts" / "stay_check.py"))
        stay_chk = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(stay_chk)
        scan_summary = stay_chk.run_scan()
        self.assertIn("rebook_guardian", scan_summary)


if __name__ == "__main__":
    unittest.main()
