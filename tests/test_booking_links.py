"""Every price the UI shows must come with a link that actually goes somewhere.

A tracked fare with a dead or wrong booking link is worse than no link: you act
on it, land on an empty Google Flights search, and lose the fare you were told
about. The links are built from route + date + currency in three places
(scan_ops, api, the migration backfill) and they must agree.
"""

import base64
import re
import sys
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import api  # noqa: E402
import database  # noqa: E402
import scan_ops  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
from _dbfixture import TempDatabase, add_price, make_flight  # noqa: E402


def decoded_payload(url):
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    return base64.b64decode(query["tfs"][0])


class LinkShapeTests(unittest.TestCase):
    def test_one_way_link_encodes_origin_destination_and_date(self):
        url = scan_ops.search_results_url("TPE", "NRT", "2027-01-15", None, "TWD")
        self.assertTrue(url.startswith("https://www.google.com/travel/flights/search?tfs="))
        self.assertIn("curr=TWD", url)
        self.assertEqual(urllib.parse.urlparse(url).fragment, "")
        payload = decoded_payload(url)
        self.assertIn(b"TPE", payload)
        self.assertIn(b"NRT", payload)
        self.assertIn(b"2027-01-15", payload)
        self.assertNotIn(b"2027-01-22", payload)

    def test_round_trip_link_encodes_the_return_leg(self):
        url = scan_ops.search_results_url("TPE", "NRT", "2027-01-15", "2027-01-22", "TWD")
        payload = decoded_payload(url)
        self.assertEqual(payload.count(b"TPE"), 2)
        self.assertEqual(payload.count(b"NRT"), 2)
        self.assertIn(b"2027-01-15", payload)
        self.assertIn(b"2027-01-22", payload)

    def test_the_two_builders_agree(self):
        """api and scan_ops build the same link; a divergence is a silent bug."""
        for return_date in (None, "2027-01-22"):
            self.assertEqual(
                scan_ops.search_results_url("TPE", "NRT", "2027-01-15", return_date, "TWD"),
                api._search_results_url("TPE", "NRT", "2027-01-15", return_date, "TWD"),
            )

    def test_currency_is_url_encoded_not_interpolated_raw(self):
        url = api._search_results_url("TPE", "NRT", "2027-01-15", None, "a b&c")
        self.assertNotIn(" ", url)
        self.assertNotIn("&c#", url)

    def test_missing_currency_falls_back_to_twd_rather_than_none(self):
        url = scan_ops.search_results_url("TPE", "NRT", "2027-01-15", None, None)
        self.assertIn("curr=TWD", url)
        self.assertNotIn("None", url)

    def test_gf_link_redirect_uses_the_same_stable_search_format(self):
        response = TestClient(api.app).get(
            "/api/gf-link?origin=TPE&dest=NRT&date=2027-01-15&return_date=2027-01-22",
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)
        location = response.headers["location"]
        self.assertIn("/travel/flights/search?tfs=", location)
        decoded = decoded_payload(location)
        self.assertIn(b"TPE", decoded)
        self.assertIn(b"NRT", decoded)
        self.assertIn(b"2027-01-15", decoded)
        self.assertIn(b"2027-01-22", decoded)


class ServedLinkTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-links-")
        self.db.start()
        now = datetime.now(timezone.utc)
        with database.get_session() as session:
            session.add(make_flight("TPE-NRT-2027-01-15", return_date="2027-01-22"))
            add_price(session, "TPE-NRT-2027-01-15", 8800, now - timedelta(hours=3))
            # A row from before booking_url existed.
            session.add(database.PriceHistory(
                flight_id="TPE-NRT-2027-01-15",
                timestamp=now - timedelta(days=5),
                best_price=9200, airline="CI", booking_url=None,
            ))
            session.commit()
        self.client = TestClient(api.app)

    def tearDown(self):
        self.db.stop()

    def test_every_served_history_row_has_a_usable_link(self):
        payload = self.client.get("/api/flights/TPE-NRT-2027-01-15/history").json()
        self.assertTrue(payload["history"])
        for row in payload["history"]:
            self.assertTrue(row["booking_url"].startswith("https://www.google.com/travel/flights"))
            decoded = decoded_payload(row["booking_url"])
            self.assertIn(b"TPE", decoded)
            self.assertIn(b"NRT", decoded)
            self.assertIn(b"2027-01-15", decoded)

    def test_the_headline_price_always_carries_a_link(self):
        """This is the one a person actually clicks."""
        payload = self.client.get("/api/flights/TPE-NRT-2027-01-15/history").json()
        decoded = decoded_payload(payload["current_price"]["booking_url"])
        self.assertIn(b"2027-01-22", decoded)

    def test_today_cards_link_to_the_same_route_and_dates_they_advertise(self):
        import today as today_mod

        with database.get_session() as session:
            for price in (9000, 6000):
                add_price(session, "TPE-NRT-2027-01-15", price,
                          datetime.now(timezone.utc) - timedelta(hours=1))
            session.commit()
        for card in today_mod.opportunities()["all"]:
            self.assertIsNotNone(card["booking_url"])
            decoded = decoded_payload(card["booking_url"])
            self.assertIn(card["origin"].encode(), decoded)
            self.assertIn(card["destination"].encode(), decoded)
            self.assertIn(card["date"].encode(), decoded)

    def test_link_fragment_contains_no_unencoded_whitespace(self):
        payload = self.client.get("/api/flights/TPE-NRT-2027-01-15/history").json()
        for row in payload["history"]:
            parsed = urllib.parse.urlparse(row["booking_url"])
            self.assertEqual(parsed.netloc, "www.google.com")
            self.assertFalse(re.search(r"\s", row["booking_url"]))


if __name__ == "__main__":
    unittest.main()
