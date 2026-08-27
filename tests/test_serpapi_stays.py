"""SerpApi Google Hotels provider contract and parsing."""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))

from stays import providers  # noqa: E402
from stays.serpapi import SerpApiProvider  # noqa: E402


PROPERTY = {
    "name": "Hotel FlightClaw Tokyo",
    "property_token": "token-123",
    "hotel_class": 4,
    "overall_rating": 4.4,
    "reviews": 812,
    "gps_coordinates": {"latitude": 35.6812, "longitude": 139.7671},
    "rate_per_night": {
        "extracted_lowest": 4200,
        "extracted_before_taxes_fees": 3700,
    },
    "total_rate": {
        "extracted_lowest": 12600,
        "extracted_before_taxes_fees": 11100,
    },
    "amenities": ["Free Wi-Fi", "Free breakfast"],
    "images": [{"thumbnail": "https://images.example/hotel.jpg"}],
    "prices": [{"source": "Official site", "link": "https://hotel.example/book"}],
}


class SerpApiProviderTests(unittest.TestCase):
    def setUp(self):
        self.provider = SerpApiProvider()

    def test_capabilities_are_honest_about_cancellation(self):
        self.assertIn(providers.CITY_BAND, self.provider.capabilities)
        self.assertIn(providers.TAX_BREAKDOWN, self.provider.capabilities)
        self.assertNotIn(providers.FREE_CANCEL, self.provider.capabilities)

    def test_configured_requires_key(self):
        with patch.dict(os.environ, {"SERPAPI_API_KEY": ""}):
            self.assertFalse(self.provider.configured())
        with patch.dict(os.environ, {"SERPAPI_API_KEY": "secret"}):
            self.assertTrue(self.provider.configured())

    @patch("stays.serpapi.get_json")
    def test_properties_normalise_google_rating_prices_and_links(self, get_json):
        get_json.return_value = {
            "search_metadata": {"google_hotels_url": "https://google.example/hotels"},
            "properties": [dict(PROPERTY)],
        }
        with patch.dict(os.environ, {"SERPAPI_API_KEY": "secret"}):
            pairs = self.provider.properties("TYO", "2027-02-04", 3, 2, limit=5)

        self.assertEqual(len(pairs), 1)
        prop, quote = pairs[0]
        self.assertEqual(prop.id, "serpapi:TYO@token-123")
        self.assertEqual(prop.rating, 8.8)
        self.assertEqual(prop.review_count, 812)
        self.assertEqual(prop.photo_url, "https://images.example/hotel.jpg")
        self.assertEqual(prop.deep_link, "https://hotel.example/book")
        self.assertEqual(quote.price, 4200)
        self.assertEqual(quote.total, 12600)
        self.assertTrue(quote.tax_included)
        self.assertTrue(quote.breakfast)
        self.assertIsNone(quote.refundable)

        _, params = get_json.call_args.args
        self.assertEqual(params["engine"], "google_hotels")
        self.assertEqual(params["q"], "Tokyo hotels")
        self.assertEqual(params["check_out_date"], "2027-02-07")
        self.assertEqual(params["currency"], "TWD")
        self.assertNotIn("no_cache", params)

    @patch("stays.serpapi.get_json")
    def test_property_quote_uses_property_token(self, get_json):
        get_json.return_value = dict(PROPERTY)
        with patch.dict(os.environ, {"SERPAPI_API_KEY": "secret"}):
            quote = self.provider.property_quote(
                "TYO@token-123", "2027-02-04", 3, 2, currency="TWD"
            )
        self.assertIsNotNone(quote)
        _, params = get_json.call_args.args
        self.assertEqual(params["property_token"], "token-123")

    @patch("stays.serpapi.get_json")
    def test_missing_tax_breakdown_stays_unknown(self, get_json):
        row = dict(PROPERTY)
        row["rate_per_night"] = {"extracted_lowest": 4200}
        row["total_rate"] = {"extracted_lowest": 12600}
        get_json.return_value = {"properties": [row]}
        with patch.dict(os.environ, {"SERPAPI_API_KEY": "secret"}):
            _, quote = self.provider.properties("TYO", "2027-02-04", 3, 2)[0]
        self.assertIsNone(quote.tax_included)


if __name__ == "__main__":
    unittest.main()
