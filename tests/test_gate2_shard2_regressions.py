"""Regression tests discovered during Gate 2 Shard 2 empirical probing."""

from __future__ import annotations

import unittest

from fastapi.testclient import TestClient

from tests._dbfixture import TempDatabase


class ExpenseHttpIdempotencyRegressionTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-g2s2-")
        self.db.start()
        import api
        import trips

        self.client = TestClient(api.app)
        self.trips = trips

    def tearDown(self):
        self.db.stop()

    def test_post_expense_preserves_client_ref_and_deduplicates_retries(self):
        trip = self.trips.create("TPE", "NRT", "2027-05-01", "2027-05-05", name="Idempotency Test")
        trip_id = trip["id"]

        payload = {
            "title": "一蘭拉麵",
            "amount": 1200,
            "currency": "JPY",
            "category": "food",
            "spent_on": "2027-05-02",
            "client_ref": "exp-mobile-retry-001",
        }
        r1 = self.client.post(f"/api/trips/{trip_id}/expenses", json=payload)
        self.assertIn(r1.status_code, (200, 201), r1.text)
        b1 = r1.json()
        self.assertEqual(b1["expense"]["client_ref"], "exp-mobile-retry-001")

        r2 = self.client.post(f"/api/trips/{trip_id}/expenses", json=payload)
        self.assertIn(r2.status_code, (200, 201), r2.text)
        b2 = r2.json()
        self.assertEqual(b2["expense"]["id"], b1["expense"]["id"])
        self.assertTrue(b2.get("deduplicated"))

        ledger = self.client.get(f"/api/trips/{trip_id}/expenses").json()
        self.assertEqual(len(ledger["expenses"]), 1)


if __name__ == "__main__":
    unittest.main()
