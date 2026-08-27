"""Schema migrations run once, in order, and can adopt a pre-existing database.

The thing worth pinning down is not that migrations work on a fresh DB — that
is the easy case — but that they are safe to re-run and that a database created
before this module existed gets brought forward without losing data. Both
matter the first time anyone restores a backup.
"""

import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))

import database  # noqa: E402
import migrations  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402


class MigrationRunnerTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-migrations-")
        self.db.start()

    def tearDown(self):
        self.db.stop()

    def test_fresh_database_ends_at_the_latest_version(self):
        latest = max(v for v, _, _ in migrations.MIGRATIONS)
        self.assertEqual(migrations.current_version(database.engine), latest)
        self.assertEqual(migrations.pending(database.engine), [])

    def test_running_again_applies_nothing(self):
        """init_db() runs on every process start — it must be free the second time."""
        self.assertEqual(migrations.run_migrations(database.engine), [])
        self.assertEqual(database.init_db(), [])

    def test_history_lists_every_applied_step_in_order(self):
        history = migrations.history(database.engine)
        self.assertEqual([h["version"] for h in history],
                         sorted(h["version"] for h in history))
        self.assertEqual(len(history), len(migrations.MIGRATIONS))
        self.assertTrue(all(h["known"] for h in history))

    def test_a_partially_migrated_database_resumes_from_where_it_stopped(self):
        with database.engine.begin() as conn:
            conn.execute(text("DELETE FROM schema_version WHERE version >= 6"))
        applied = migrations.run_migrations(database.engine)
        # Derived from MIGRATIONS rather than spelled out: the assertion is
        # 「從第 6 步接著跑，一步不漏也一步不重」, and a hardcoded list turns every
        # future migration into a failing test that says nothing about that.
        self.assertEqual(
            applied,
            [f"{v:03d}_{n}" for v, n, _ in migrations.MIGRATIONS if v >= 6],
        )


class LegacyDatabaseAdoptionTests(unittest.TestCase):
    """A database from before migrations existed must be adopted, not rebuilt."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="flightclaw-legacy-")
        self.path = os.path.join(self.tmp, "legacy.db")
        # The shape init_db() produced before this refactor: no schema_version,
        # no provenance columns, price_history rows carrying only a bare price.
        conn = sqlite3.connect(self.path)
        conn.executescript(
            """
            CREATE TABLE tracked_flights (
                id VARCHAR PRIMARY KEY, origin VARCHAR, destination VARCHAR,
                date VARCHAR, return_date VARCHAR, cabin VARCHAR, stops VARCHAR,
                target_price FLOAT, currency VARCHAR, added_at DATETIME
            );
            CREATE TABLE price_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT, flight_id VARCHAR,
                timestamp DATETIME, best_price FLOAT, airline VARCHAR
            );
            INSERT INTO tracked_flights VALUES
                ('TPE-NRT-2027-01-15', 'TPE', 'NRT', '2027-01-15', NULL,
                 'ECONOMY', 'ANY', NULL, 'JPY', '2026-01-01 00:00:00');
            INSERT INTO price_history (flight_id, timestamp, best_price, airline)
                VALUES ('TPE-NRT-2027-01-15', '2026-01-02 00:00:00', 42000, 'JL');
            """
        )
        conn.commit()
        conn.close()

        self.saved = (database.engine, database.DATA_DIR, database.DB_PATH)
        database.DATA_DIR = self.tmp
        database.DB_PATH = self.path
        database.engine = create_engine(
            f"sqlite:///{self.path}", connect_args={"check_same_thread": False},
        )

    def tearDown(self):
        database.engine.dispose()
        database.engine, database.DATA_DIR, database.DB_PATH = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_legacy_database_is_upgraded_without_losing_rows(self):
        database.init_db()

        self.assertEqual(migrations.pending(database.engine), [])
        with database.get_session() as session:
            rows = session.query(database.PriceHistory).all()
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row.best_price, 42000)
            # Provenance is backfilled from the parent flight, which is exactly
            # the assumption the display path was already making silently.
            self.assertEqual(row.currency, "JPY")
            self.assertEqual(row.source, "legacy")
            # Migration 002 gives every historical row a usable booking link.
        self.assertIn("/travel/flights/search?tfs=", row.booking_url)

    def test_new_columns_and_tables_exist_after_adoption(self):
        database.init_db()
        with database.engine.begin() as conn:
            cols = {r[1] for r in conn.execute(text("PRAGMA table_info(price_history)"))}
            tables = {
                r[0] for r in conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type='table'")
                )
            }
        self.assertLessEqual({"currency", "price_twd", "fx_rate", "fx_source", "source"}, cols)
        self.assertLessEqual({"scan_jobs", "job_runs", "source_health", "alert_rules", "alert_log"}, tables)


if __name__ == "__main__":
    unittest.main()
