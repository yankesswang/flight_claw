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


class Migrations028To033Tests(unittest.TestCase):
    """Verify migrations 028..033 schema additions, defaults, indexes, and idempotency."""

    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-m028-033-")
        self.db.start()

    def tearDown(self):
        self.db.stop()

    def test_all_new_tables_columns_and_indexes_exist(self):
        with database.engine.begin() as conn:
            tables = {
                r[0] for r in conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type='table'")
                )
            }
            indexes = {
                r[0] for r in conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type='index'")
                )
            }
            trip_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(trips)"))}
            prop_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(stay_properties)"))}
            content_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(stay_property_content)"))}
            spq_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(stay_property_quotes)"))}
            sq_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(stay_quotes)"))}
            exp_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(trip_expenses)"))}

        self.assertLessEqual(
            {
                "user_memory", "trip_memory", "trip_retrospectives",
                "trip_shopping", "flight_status_cache", "restaurant_guides",
                "trip_shares", "trip_share_votes", "proactive_suggestions", "mcp_servers",
            },
            tables,
        )
        self.assertLessEqual(
            {
                "ix_stay_prop_canonical",
                "ix_stay_quotes_cell_bucket",
                "ix_trip_memory_trip_key",
                "ix_trip_expenses_client_ref",
                "ix_trip_shopping_trip",
                "ix_rest_guides_city",
                "ix_share_votes_token",
                "ix_proactive_dedup",
            },
            indexes,
        )
        self.assertLessEqual({"open_jaw_return_origin", "multi_city_json", "trip_type"}, trip_cols)
        self.assertLessEqual(
            {"brand_tier", "opened_year", "renovated_year", "room_sqm", "canonical_key"},
            prop_cols,
        )
        self.assertLessEqual(
            {"aspect_scores_json", "red_flags_json", "vlm_interior_json", "amenities_json"},
            content_cols,
        )
        self.assertLessEqual(
            {"smoking", "bed_type", "bath_type", "terms_hash", "day_bucket"},
            spq_cols,
        )
        self.assertIn("day_bucket", sq_cols)
        self.assertIn("client_ref", exp_cols)

    def test_028_to_033_are_strictly_idempotent(self):
        with database.engine.begin() as conn:
            for version, _name, fn in migrations.MIGRATIONS:
                if version >= 28:
                    fn(conn)
                    fn(conn)

        with database.engine.begin() as conn:
            conn.execute(text("DELETE FROM schema_version WHERE version >= 28"))
        applied = migrations.run_migrations(database.engine)
        self.assertEqual(
            applied,
            [f"{v:03d}_{n}" for v, n, _ in migrations.MIGRATIONS if v >= 28],
        )

    def test_trip_expenses_client_ref_partial_unique_index(self):
        """Multiple NULL client_ref rows are allowed per trip, while duplicate non-NULL (trip_id, client_ref) fail."""
        from datetime import datetime, timezone
        from sqlalchemy.exc import IntegrityError
        import trip_models

        now = datetime.now(timezone.utc)
        with database.get_session() as session:
            session.add(trip_models.Trip(
                id="t-idemp", name="Idemp", origin="TPE", destination="NRT",
                depart_date="2027-03-01", return_date="2027-03-05",
            ))
            session.add(trip_models.TripExpense(
                trip_id="t-idemp", title="Cash 1", amount=100.0, currency="TWD",
                amount_twd=100.0, client_ref=None, created_at=now, updated_at=now,
            ))
            session.add(trip_models.TripExpense(
                trip_id="t-idemp", title="Cash 2", amount=200.0, currency="TWD",
                amount_twd=200.0, client_ref=None, created_at=now, updated_at=now,
            ))
            session.add(trip_models.TripExpense(
                trip_id="t-idemp", title="Offline 1", amount=300.0, currency="TWD",
                amount_twd=300.0, client_ref="mob-uuid-1", created_at=now, updated_at=now,
            ))
            session.commit()

        # Same client_ref on a DIFFERENT trip is fine
        with database.get_session() as session:
            session.add(trip_models.Trip(
                id="t-idemp-2", name="Idemp 2", origin="TPE", destination="KIX",
                depart_date="2027-04-01", return_date="2027-04-05",
            ))
            session.add(trip_models.TripExpense(
                trip_id="t-idemp-2", title="Offline other trip", amount=300.0, currency="TWD",
                amount_twd=300.0, client_ref="mob-uuid-1", created_at=now, updated_at=now,
            ))
            session.commit()

        # Duplicate (trip_id, client_ref) must raise IntegrityError
        with self.assertRaises(IntegrityError):
            with database.get_session() as session:
                session.add(trip_models.TripExpense(
                    trip_id="t-idemp", title="Offline dup", amount=300.0, currency="TWD",
                    amount_twd=300.0, client_ref="mob-uuid-1", created_at=now, updated_at=now,
                ))
                session.commit()


class PreV028UpgradeTests(unittest.TestCase):
    """Verify backward compatibility when upgrading a v027 database with existing rows."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="flightclaw-prev028-")
        self.path = os.path.join(self.tmp, "prev028.db")
        conn = sqlite3.connect(self.path)
        conn.executescript(
            """
            CREATE TABLE schema_version (
                version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL
            );
            CREATE TABLE cities (
                code VARCHAR PRIMARY KEY, name VARCHAR NOT NULL, name_en VARCHAR,
                country VARCHAR, region VARCHAR, lat FLOAT, lon FLOAT, tz VARCHAR
            );
            CREATE TABLE stay_properties (
                id VARCHAR PRIMARY KEY, provider VARCHAR NOT NULL, provider_id VARCHAR NOT NULL,
                city_code VARCHAR NOT NULL, area_id VARCHAR, name VARCHAR NOT NULL,
                name_en VARCHAR, stars FLOAT, rating FLOAT, review_count INTEGER,
                lat FLOAT, lon FLOAT, walk_min INTEGER, deep_link TEXT, photo_url TEXT,
                updated_at DATETIME
            );
            CREATE TABLE stay_property_content (
                property_id VARCHAR PRIMARY KEY, address TEXT, description TEXT,
                images_json TEXT, reviews_json TEXT, rating FLOAT, review_count INTEGER,
                fetched_at DATETIME
            );
            CREATE TABLE stay_property_quotes (
                id INTEGER PRIMARY KEY AUTOINCREMENT, property_id VARCHAR NOT NULL,
                checkin VARCHAR NOT NULL, nights INTEGER NOT NULL, adults INTEGER DEFAULT 2,
                rooms INTEGER DEFAULT 1, room_type VARCHAR, price FLOAT, currency VARCHAR,
                price_twd FLOAT, fx_rate FLOAT, fx_source VARCHAR, tax_included INTEGER,
                refundable INTEGER, free_cancel_until VARCHAR, breakfast INTEGER,
                provider VARCHAR, source VARCHAR, fetched_at DATETIME
            );
            CREATE TABLE stay_quotes (
                id INTEGER PRIMARY KEY AUTOINCREMENT, city_code VARCHAR NOT NULL,
                area_id VARCHAR, checkin VARCHAR NOT NULL, nights INTEGER NOT NULL,
                adults INTEGER DEFAULT 2, tier_key VARCHAR NOT NULL, p25 FLOAT, p50 FLOAT,
                p75 FLOAT, sample_count INTEGER DEFAULT 0, currency VARCHAR, p50_twd FLOAT,
                fx_rate FLOAT, fx_source VARCHAR, provider VARCHAR, fetched_at DATETIME
            );
            CREATE TABLE trips (
                id VARCHAR PRIMARY KEY, name VARCHAR NOT NULL, origin VARCHAR NOT NULL,
                destination VARCHAR NOT NULL, city_code VARCHAR, depart_date VARCHAR NOT NULL,
                return_date VARCHAR, adults INTEGER DEFAULT 2, rooms INTEGER DEFAULT 1,
                status VARCHAR DEFAULT 'planning', flight_id VARCHAR, stay_track_id VARCHAR,
                booked_at DATETIME, booked_flight_twd FLOAT, booked_stay_twd FLOAT,
                pnr VARCHAR, airline VARCHAR, platform VARCHAR, outbound_dep VARCHAR,
                outbound_arr VARCHAR, inbound_dep VARCHAR, inbound_arr VARCHAR,
                outbound_terminal VARCHAR, stay_name VARCHAR, stay_free_cancel_until VARCHAR,
                cost_overrides_json TEXT, travelers_json TEXT, notes TEXT,
                created_at DATETIME, updated_at DATETIME
            );
            CREATE TABLE trip_expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT, trip_id VARCHAR NOT NULL,
                spent_on VARCHAR, category VARCHAR DEFAULT 'other', title VARCHAR NOT NULL,
                amount FLOAT NOT NULL, currency VARCHAR DEFAULT 'TWD', amount_twd FLOAT NOT NULL,
                fx_rate FLOAT, fx_source VARCHAR, paid_by VARCHAR, split_json TEXT,
                note TEXT, created_at DATETIME, updated_at DATETIME
            );

            INSERT INTO cities (code, name) VALUES ('TYO', '東京');
            INSERT INTO stay_properties (id, provider, provider_id, city_code, name)
                VALUES ('booking:1', 'booking', '1', 'TYO', 'Legacy Hotel');
            INSERT INTO stay_property_quotes (property_id, checkin, nights, adults, price)
                VALUES ('booking:1', '2027-02-01', 3, 2, 3200.0);
            INSERT INTO stay_quotes (city_code, checkin, nights, adults, tier_key, p50)
                VALUES ('TYO', '2027-02-01', 3, 2, '3s_8.0_double', 3500.0);
            INSERT INTO trips (id, name, origin, destination, depart_date, return_date)
                VALUES ('trip-legacy', '東京舊趟', 'TPE', 'NRT', '2027-02-01', '2027-02-05');
            INSERT INTO trip_expenses (trip_id, title, amount, amount_twd)
                VALUES ('trip-legacy', '車票', 500, 500);
            """
        )
        for v in range(1, 28):
            conn.execute(
                "INSERT INTO schema_version (version, name, applied_at) VALUES (?, ?, ?)",
                (v, f"m{v}", "2026-01-01T00:00:00Z"),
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

    def test_pre_v028_rows_get_defaults_and_new_tables(self):
        applied = database.init_db()
        self.assertEqual(
            applied,
            [f"{v:03d}_{n}" for v, n, _ in migrations.MIGRATIONS if v >= 28],
        )
        self.assertEqual(migrations.pending(database.engine), [])

        with database.engine.begin() as conn:
            trip_row = conn.execute(
                text("SELECT trip_type, open_jaw_return_origin, multi_city_json FROM trips WHERE id='trip-legacy'")
            ).first()
            self.assertEqual(trip_row.trip_type, "roundtrip")
            self.assertIsNone(trip_row.open_jaw_return_origin)
            self.assertIsNone(trip_row.multi_city_json)

            spq_row = conn.execute(
                text("SELECT day_bucket, terms_hash FROM stay_property_quotes WHERE property_id='booking:1'")
            ).first()
            self.assertEqual(spq_row.day_bucket, "all")
            self.assertIsNone(spq_row.terms_hash)

            sq_row = conn.execute(
                text("SELECT day_bucket FROM stay_quotes WHERE city_code='TYO'")
            ).first()
            self.assertEqual(sq_row.day_bucket, "all")

            exp_row = conn.execute(
                text("SELECT client_ref FROM trip_expenses WHERE trip_id='trip-legacy'")
            ).first()
            self.assertIsNone(exp_row.client_ref)


if __name__ == "__main__":
    unittest.main()
