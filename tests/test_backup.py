"""Backup, retention, export — and the restore that has to actually work.

The specific hazard with SQLite in WAL mode is that the newest writes live in
flights.db-wal, not in flights.db. A backup taken with `cp` of just the main
file is missing exactly the data you would most want back. So the property
worth testing is not "a file appeared" but "restoring the file returns the rows
that were written last".
"""

import gzip
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import backup  # noqa: E402
import database  # noqa: E402

from _dbfixture import TempDatabase, add_price, make_flight  # noqa: E402


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-backup-")
        self.root = self.db.start()
        self.backup_dir = os.path.join(self.root, "backups")
        os.environ["FLIGHTCLAW_BACKUP_DIR"] = self.backup_dir
        with database.get_session() as session:
            session.add(make_flight("TPE-NRT-2027-01-15", target_price=8000))
            add_price(session, "TPE-NRT-2027-01-15", 8800,
                      datetime.now(timezone.utc) - timedelta(days=1))
            session.commit()

    def tearDown(self):
        os.environ.pop("FLIGHTCLAW_BACKUP_DIR", None)
        self.db.stop()

    def test_a_snapshot_contains_writes_that_were_still_in_the_wal(self):
        """The whole reason for the checkpoint: copying flights.db alone loses these."""
        with database.get_session() as session:
            add_price(session, "TPE-NRT-2027-01-15", 7100, datetime.now(timezone.utc))
            session.commit()

        created = backup.create_backup()
        restored = os.path.join(self.root, "restored.db")
        with gzip.open(created["path"], "rb") as src, open(restored, "wb") as dst:
            shutil.copyfileobj(src, dst)

        conn = sqlite3.connect(restored)
        prices = {row[0] for row in conn.execute("SELECT best_price FROM price_history")}
        conn.close()
        self.assertIn(7100, prices)
        self.assertIn(8800, prices)

    def test_snapshots_are_compressed(self):
        created = backup.create_backup()
        self.assertTrue(created["path"].endswith(".db.gz"))
        self.assertGreater(created["raw_bytes"], created["size_bytes"])

    def test_status_reports_the_newest_snapshot_and_its_age(self):
        self.assertFalse(backup.status()["healthy"])
        backup.create_backup()
        state = backup.status()
        self.assertTrue(state["healthy"])
        self.assertEqual(state["count"], 1)
        self.assertLess(state["age_hours"], 1)

    def test_retention_keeps_recent_days_then_one_per_week_and_month(self):
        """A mistake noticed in November must still be undoable from March."""
        os.makedirs(self.backup_dir, exist_ok=True)
        base = datetime(2026, 8, 20, 3, 30)
        stamps = (
            [base - timedelta(days=n) for n in range(10)]        # 10 recent days
            + [base - timedelta(weeks=n) for n in range(1, 8)]   # 8 weeks back
            + [base - timedelta(days=30 * n) for n in range(1, 15)]  # 14 months back
        )
        for stamp in stamps:
            name = f"{backup.PREFIX}{stamp.strftime(backup.STAMP_FORMAT)}{backup.SUFFIX}"
            Path(self.backup_dir, name).write_bytes(b"x")

        result = backup.prune()
        kept = len(result["kept"])
        self.assertGreater(len(result["removed"]), 0)
        # Never more than daily + weekly + monthly allowances.
        self.assertLessEqual(
            kept, backup.KEEP_DAILY + backup.KEEP_WEEKLY + backup.KEEP_MONTHLY,
        )
        # The newest KEEP_DAILY are always among the survivors.
        newest = sorted(stamps, reverse=True)[: backup.KEEP_DAILY]
        for stamp in newest:
            name = f"{backup.PREFIX}{stamp.strftime(backup.STAMP_FORMAT)}{backup.SUFFIX}"
            self.assertIn(name, result["kept"])

    def test_prune_ignores_files_it_did_not_write(self):
        os.makedirs(self.backup_dir, exist_ok=True)
        stray = Path(self.backup_dir, "notes.txt")
        stray.write_text("keep me")
        backup.create_backup()
        backup.prune()
        self.assertTrue(stray.exists())

    def test_csv_export_carries_provenance_columns(self):
        import csv

        rows = list(csv.DictReader(io.StringIO(backup.export_csv())))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["flight_id"], "TPE-NRT-2027-01-15")
        for column in ("currency", "price_twd", "fx_rate", "fx_source", "source"):
            self.assertIn(column, rows[0])

    def test_json_export_is_parseable_and_timestamped(self):
        payload = json.loads(backup.export_json())
        self.assertIn("exported_at", payload)
        self.assertEqual(len(payload["rows"]), 1)

    def test_export_of_an_empty_database_still_produces_a_header(self):
        with database.get_session() as session:
            session.query(database.PriceHistory).delete()
            session.commit()
        text = backup.export_csv()
        self.assertTrue(text.startswith("flight_id,"))

    def test_history_thinning_is_off_unless_asked_for(self):
        """Deleting observations is irreversible; it must never be a default."""
        result = backup.prune_price_history()
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(result["keep_days"], 0)

    def test_history_thinning_keeps_the_cheapest_row_per_route_per_day(self):
        old_day = datetime.now(timezone.utc) - timedelta(days=200)
        with database.get_session() as session:
            for price in (9000, 8000, 8500):
                add_price(session, "TPE-NRT-2027-01-15", price, old_day)
            session.commit()

        result = backup.prune_price_history(keep_days=90)
        self.assertEqual(result["deleted"], 2)
        with database.get_session() as session:
            remaining = [
                row.best_price for row in session.query(database.PriceHistory)
                .filter(database.PriceHistory.timestamp < datetime.now(timezone.utc) - timedelta(days=100))
                .all()
            ]
        self.assertEqual(remaining, [8000])   # the day's low, which every chart reads

    def test_restore_instructions_cover_the_wal_files(self):
        """Leaving a stale -wal behind silently reapplies the old database."""
        text = backup.RESTORE_INSTRUCTIONS
        self.assertIn("flights.db-wal", text)
        self.assertIn("gunzip", text)


if __name__ == "__main__":
    unittest.main()
