"""Regression tests for vacation-table ordering before the top-N cap."""

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import api  # noqa: E402
import database  # noqa: E402
import jobs  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from _dbfixture import TempDatabase, add_price, make_flight  # noqa: E402


class VacationTableSortTests(unittest.TestCase):
    def setUp(self):
        self._autostart = jobs.AUTOSTART_WORKER
        jobs.AUTOSTART_WORKER = False
        self.db = TempDatabase(prefix="flightclaw-vacation-sort-")
        self.db.start()
        self.client = TestClient(api.app)

        now = datetime.now(timezone.utc)
        legs = [
            ("TPE-NRT-2027-01-29-OW", "TPE", "NRT", "2027-01-29", 5000),
            # The 11-night trip is cheapest and wins the ordinary top=1 cap.
            ("NRT-TPE-2027-02-09-OW", "NRT", "TPE", "2027-02-09", 4000),
            # The interval also contains a 16-night trip, but it is expensive.
            ("NRT-TPE-2027-02-14-OW", "NRT", "TPE", "2027-02-14", 20000),
        ]
        with database.get_session() as session:
            for flight_id, origin, destination, date, price in legs:
                session.add(make_flight(
                    flight_id, origin=origin, destination=destination, date=date,
                ))
            session.flush()
            for flight_id, _origin, _destination, _date, price in legs:
                add_price(session, flight_id, price, now)
            session.commit()

    def tearDown(self):
        jobs.AUTOSTART_WORKER = self._autostart
        self.db.stop()

    def test_nights_desc_sorts_before_top_cap(self):
        common = {
            "dest": "NRT",
            "start": "2027-01-29",
            "end": "2027-02-14",
            "depart_from": "2027-01-29",
            "depart_to": "2027-02-14",
            "top": 1,
        }

        response = self.client.get("/api/vacations", params=common)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["top_deals"][0]["nights"], 11)

        response = self.client.get("/api/vacations", params={
            **common, "sort_by": "nights", "sort_dir": "desc",
        })
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        # Calendar/map data stays cheapest-first while the table gets the true
        # longest trip available inside the selected interval.
        self.assertEqual(payload["top_deals"][0]["nights"], 11)
        self.assertEqual(payload["table_deals"][0]["nights"], 16)

    def test_rejects_unknown_server_sort(self):
        response = self.client.get("/api/vacations", params={"sort_by": "bogus"})
        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
