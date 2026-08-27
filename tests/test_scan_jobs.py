"""Background scan jobs: dedup, progress, cancellation, and crash recovery.

These are the properties that make「刷新所有價格」safe to press. Google Flights
rate-limits hard, so the single thing this subsystem must never do is let two
scans run at once — and the single thing it must never lose is a job that was
running when the process died, because a stuck `running` row would block every
future refresh as a duplicate forever.

The searcher is stubbed throughout: these tests are about the queue, not about
Google.
"""

import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import database  # noqa: E402
import jobs  # noqa: E402
import scan_ops  # noqa: E402
import source_health  # noqa: E402

from _dbfixture import TempDatabase, make_flight  # noqa: E402


class FakeScanner:
    """Stands in for scan_ops.refresh_flight with a scripted outcome per route."""

    def __init__(self, outcomes=None, default_ok=True):
        self.outcomes = outcomes or {}
        self.default_ok = default_ok
        self.calls = []

    def __call__(self, flight_id, source="manual_refresh", **kwargs):
        self.calls.append(flight_id)
        if flight_id in self.outcomes:
            return self.outcomes[flight_id]
        if self.default_ok:
            return scan_ops.ScanOutcome(
                flight_id, flight_id, True, source_health.OK,
                price=9000, currency="TWD", price_twd=9000, airline="CI",
            )
        return scan_ops.ScanOutcome(flight_id, flight_id, False, source_health.ERROR, "boom")


class ScanJobTests(unittest.TestCase):
    def setUp(self):
        # No live worker: these tests call run_job() directly, and a worker
        # racing them for the same queued row would make results depend on
        # thread timing rather than on the queue's rules.
        self._autostart = jobs.AUTOSTART_WORKER
        jobs.AUTOSTART_WORKER = False
        self.db = TempDatabase(prefix="flightclaw-jobs-")
        self.db.start()
        with database.get_session() as session:
            for i in range(3):
                session.add(make_flight(f"TPE-NRT-2027-01-{10 + i}", date=f"2027-01-{10 + i}"))
            # Full-year scan rows must never be picked up by a UI refresh.
            session.add(make_flight("TPE-KIX-2027-03-01-OW", destination="KIX"))
            session.commit()
        self._real_refresh = scan_ops.refresh_flight
        self.scanner = FakeScanner()
        scan_ops.refresh_flight = self.scanner
        jobs.scan_ops.refresh_flight = self.scanner

    def tearDown(self):
        jobs.AUTOSTART_WORKER = self._autostart
        scan_ops.refresh_flight = self._real_refresh
        jobs.scan_ops.refresh_flight = self._real_refresh
        self.db.stop()

    def _run(self, job_id):
        return jobs.run_job(job_id, sleep=lambda _s: None)

    def test_enqueue_returns_a_queued_job(self):
        job, created = jobs.enqueue("refresh_all")
        self.assertTrue(created)
        self.assertEqual(job["status"], "queued")
        self.assertTrue(job["active"])

    def test_second_enqueue_returns_the_running_job_instead_of_starting_another(self):
        """Pressing 刷新 twice must not double the request rate against Google."""
        first, created_first = jobs.enqueue("refresh_all")
        second, created_second = jobs.enqueue("refresh_all")
        self.assertTrue(created_first)
        self.assertFalse(created_second)
        self.assertEqual(first["id"], second["id"])
        with database.get_session() as session:
            self.assertEqual(session.query(database.ScanJob).count(), 1)

    def test_a_different_kind_is_also_refused_while_one_is_active(self):
        # One worker, one endpoint being rate-limited: kind is irrelevant.
        jobs.enqueue("refresh_all")
        _, created = jobs.enqueue("refresh_board", {"board": "全年"})
        self.assertFalse(created)

    def test_run_covers_tracked_routes_but_never_scan_owned_rows(self):
        job, _ = jobs.enqueue("refresh_all")
        done = self._run(job["id"])
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["total"], 3)
        self.assertEqual(done["done"], 3)
        self.assertNotIn("TPE-KIX-2027-03-01-OW", self.scanner.calls)

    def test_board_scoped_job_only_touches_that_board(self):
        with database.get_session() as session:
            session.add(make_flight("TPE-ICN-2027-02-02", destination="ICN", board="過年"))
            session.commit()
        job, _ = jobs.enqueue("refresh_board", {"board": "過年"})
        done = self._run(job["id"])
        self.assertEqual(done["total"], 1)
        self.assertEqual(self.scanner.calls, ["TPE-ICN-2027-02-02"])

    def test_failures_are_counted_and_recorded_with_their_category(self):
        self.scanner.outcomes["TPE-NRT-2027-01-11"] = scan_ops.ScanOutcome(
            "TPE-NRT-2027-01-11", "TPE → NRT", False, source_health.RATE_LIMITED,
            "HTTP 429", last_known={"price_twd": 8000, "observed_at": "2026-08-01T00:00:00+00:00"},
        )
        job, _ = jobs.enqueue("refresh_all")
        done = self._run(job["id"])
        self.assertEqual(done["done"], 2)
        self.assertEqual(done["failed"], 1)
        failure = next(e for e in done["errors"] if e["flight_id"] == "TPE-NRT-2027-01-11")
        self.assertEqual(failure["category"], source_health.RATE_LIMITED)
        self.assertTrue(failure["retryable"])
        # The last good price rides along so the UI can say what it is still showing.
        self.assertEqual(failure["last_known"]["price_twd"], 8000)

    def test_no_flights_counts_as_skipped_not_failed(self):
        """「票尚未開賣」 is not a failure of ours and must not read like one."""
        self.scanner.outcomes["TPE-NRT-2027-01-12"] = scan_ops.ScanOutcome(
            "TPE-NRT-2027-01-12", "TPE → NRT", False, source_health.NOT_ON_SALE,
        )
        job, _ = jobs.enqueue("refresh_all")
        done = self._run(job["id"])
        self.assertEqual(done["failed"], 0)
        self.assertEqual(done["skipped"], 1)
        self.assertEqual(done["status"], "done")
        entry = next(e for e in done["errors"] if e["flight_id"] == "TPE-NRT-2027-01-12")
        self.assertFalse(entry["retryable"])

    def test_cancel_stops_between_routes_and_leaves_finished_work_intact(self):
        job, _ = jobs.enqueue("refresh_all")
        job_id = job["id"]

        scanner = self.scanner
        original = scanner.__call__

        def cancel_after_first(flight_id, **kwargs):
            result = original(flight_id, **kwargs)
            if len(scanner.calls) == 1:
                jobs.request_cancel(job_id)
            return result

        scan_ops.refresh_flight = cancel_after_first
        jobs.scan_ops.refresh_flight = cancel_after_first

        done = self._run(job_id)
        self.assertEqual(done["status"], "cancelled")
        self.assertEqual(done["done"], 1)
        self.assertEqual(len(scanner.calls), 1)   # stopped, did not run the rest

    def test_cancelling_a_queued_job_never_runs_it(self):
        job, _ = jobs.enqueue("refresh_all")
        cancelled = jobs.request_cancel(job["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(self._run(job["id"])["status"], "cancelled")
        self.assertEqual(self.scanner.calls, [])

    def test_a_job_left_running_by_a_crash_is_reconciled_not_left_blocking(self):
        """Otherwise a killed process blocks every future refresh as a duplicate."""
        job, _ = jobs.enqueue("refresh_all")
        with database.get_session() as session:
            row = session.get(database.ScanJob, job["id"])
            row.status = "running"
            row.started_at = datetime.now(timezone.utc) - timedelta(hours=5)
            session.commit()

        self.assertEqual(jobs.reconcile_stale_jobs(), 1)
        self.assertEqual(jobs.get_job(job["id"])["status"], "failed")
        # And a new refresh is accepted again.
        _, created = jobs.enqueue("refresh_all")
        self.assertTrue(created)

    def test_progress_percent_tracks_processed_over_total(self):
        job, _ = jobs.enqueue("refresh_all")
        done = self._run(job["id"])
        self.assertEqual(done["processed"], 3)
        self.assertEqual(done["percent"], 100)
        self.assertIsNotNone(done["finished_at"])
        self.assertFalse(done["active"])

    def test_retry_failed_job_only_visits_the_ids_it_was_given(self):
        job, _ = jobs.enqueue("retry_failed", {"flight_ids": ["TPE-NRT-2027-01-10"]})
        done = self._run(job["id"])
        self.assertEqual(done["total"], 1)
        self.assertEqual(self.scanner.calls, ["TPE-NRT-2027-01-10"])


if __name__ == "__main__":
    unittest.main()
