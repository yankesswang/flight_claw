"""Full offline test suite for P1-8: Full MCP Server & SQLite tracking bridge."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone

from tests._dbfixture import TempDatabase, add_price, make_flight


def _run(coro):
    return asyncio.run(coro)


def _fake_flight(price: float = 12500.0, airline_name: str = "EVA_AIR", flight_no: str = "BR198"):
    airline = types.SimpleNamespace(name=airline_name, value=airline_name)
    dep_ap = types.SimpleNamespace(name="TPE", value="TPE")
    arr_ap = types.SimpleNamespace(name="NRT", value="NRT")
    leg = types.SimpleNamespace(
        airline=airline,
        flight_number=flight_no,
        departure_airport=dep_ap,
        arrival_airport=arr_ap,
        departure_datetime=datetime(2027, 3, 10, 9, 0),
        arrival_datetime=datetime(2027, 3, 10, 13, 15),
    )
    return types.SimpleNamespace(
        price=price,
        duration=195,
        stops=0,
        legs=[leg],
    )


class McpServerFullTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-mcp-full-")
        self.db.start()
        self._saved_env = {
            k: os.environ.get(k)
            for k in ("FLIGHTCLAW_MCP_BACKEND", "FLIGHTCLAW_MCP_LEGACY_JSON")
        }
        os.environ.pop("FLIGHTCLAW_MCP_LEGACY_JSON", None)
        os.environ["FLIGHTCLAW_MCP_BACKEND"] = "sqlite"

        import api
        import database
        import fx
        import fx_track
        import helpers
        import server
        import tool_registry
        import tracking

        self.api = api
        self.database = database
        self.fx = fx
        self.fx_track = fx_track
        self.helpers = helpers
        self.server = server
        self.tool_registry = tool_registry
        self.tracking = tracking

        self._orig_fx_rates = fx.rates
        self._orig_fx_track_rates = fx_track.fx.rates
        fx.rates = lambda: dict(fx.DEFAULT_TWD_RATES)
        fx_track.fx.rates = lambda: dict(fx.DEFAULT_TWD_RATES)

        self._orig_server_search = server.search_with_currency
        self._orig_tracking_search = tracking.search_with_currency
        self._orig_api_search = api.search_with_currency
        self._orig_search_dates = server.SearchDates

    def tearDown(self):
        self.fx.rates = self._orig_fx_rates
        self.fx_track.fx.rates = self._orig_fx_track_rates
        self.server.search_with_currency = self._orig_server_search
        self.tracking.search_with_currency = self._orig_tracking_search
        self.api.search_with_currency = self._orig_api_search
        self.server.SearchDates = self._orig_search_dates
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.db.stop()

    # ---------- Registration & Collision Resolution ----------

    def test_all_registry_tools_and_collision_aliases_registered(self):
        self.tool_registry.ensure_populated()
        tools = _run(self.server.mcp.list_tools())
        names = {t.name for t in tools}

        legacy = {
            "search_flights", "search_dates", "book_flight",
            "track_flight", "check_prices", "list_tracked", "remove_tracked",
        }
        self.assertTrue(legacy.issubset(names), f"Missing legacy tools: {legacy - names}")

        aliases = {"fc_search_flights", "fc_track_flight", "fc_list_tracked"}
        self.assertTrue(aliases.issubset(names), f"Missing collision aliases: {aliases - names}")

        expected_non_colliding = {
            (s.get("function") or {}).get("name")
            for s in self.tool_registry.TOOL_SCHEMAS
        } - {"search_flights", "track_flight", "list_tracked"}
        self.assertTrue(
            expected_non_colliding.issubset(names),
            f"Missing registry tools: {expected_non_colliding - names}",
        )
        # 7 legacy + all registry tools (with 3 colliding exposed via fc_*)
        self.assertGreaterEqual(len(names), len(self.tool_registry.TOOL_SCHEMAS) + 7)

    # ---------- Legacy 7 Tools Compatibility ----------

    def test_legacy_search_dates_and_book_tools_return_strings(self):
        self.server.search_with_currency = lambda _f, top_n=5: ([(_fake_flight(9800), "tok123")], "TWD")
        out_search = self.server.search_flights(
            origin="TPE", destination="NRT", date="2027-03-10", results=3,
        )
        self.assertIsInstance(out_search, str)
        self.assertIn("TPE -> NRT on 2027-03-10", out_search)
        self.assertIn("Book: https://www.google.com/travel/flights/booking?tfs=tok123", out_search)

        class _StubDates:
            def search(self, _filters):
                return [
                    types.SimpleNamespace(date=datetime(2027, 3, 10), price=310),
                    types.SimpleNamespace(date=datetime(2027, 3, 12), price=290),
                ]

        self.server.SearchDates = _StubDates
        out_dates = self.server.search_dates(
            origin="TPE", destination="NRT", from_date="2027-03-10", to_date="2027-03-15",
        )
        self.assertIsInstance(out_dates, str)
        self.assertIn("Cheapest: $290", out_dates)

        out_book = self.server.book_flight(
            booking_token="tok123", passenger_first_name="Ming", passenger_email="m@example.com",
        )
        self.assertIsInstance(out_book, str)
        self.assertIn("Booking URL:", out_book)
        self.assertIn("First name: Ming", out_book)

    def test_legacy_json_fallback_mode_works_standalone(self):
        orig_tracked_file = self.helpers.TRACKED_FILE
        with tempfile.TemporaryDirectory() as tmpdir:
            self.helpers.TRACKED_FILE = os.path.join(tmpdir, "tracked.json")
            os.environ["FLIGHTCLAW_MCP_LEGACY_JSON"] = "1"
            try:
                prices = [10000.0, 8500.0]
                self.tracking.search_with_currency = lambda _f, top_n=1: (
                    [(_fake_flight(prices.pop(0)), "tok")],
                    "TWD",
                )

                res_track = _run(self.server.mcp.call_tool("track_flight", {
                    "origin": "TPE", "destination": "KIX", "date": "2027-04-01", "target_price": 9000,
                }))
                txt_track = res_track[0][0].text
                self.assertIn("Tracking TPE-KIX-2027-04-01", txt_track)
                self.assertTrue(os.path.exists(self.helpers.TRACKED_FILE))

                res_check = _run(self.server.mcp.call_tool("check_prices", {"threshold": 10.0}))
                txt_check = res_check[0][0].text
                self.assertIn("PRICE DROP", txt_check)
                self.assertIn("TARGET REACHED", txt_check)

                res_list = _run(self.server.mcp.call_tool("list_tracked", {}))
                self.assertIn("TPE -> KIX | 2027-04-01", res_list[0][0].text)

                res_rm = _run(self.server.mcp.call_tool("remove_tracked", {"route_id": "TPE-KIX-2027-04-01"}))
                self.assertIn("Removed TPE-KIX-2027-04-01", res_rm[0][0].text)
            finally:
                self.helpers.TRACKED_FILE = orig_tracked_file

    # ---------- SQLite Tracking Bridge ----------

    def test_tracking_sqlite_bridge_crud_and_alerts(self):
        quotes = [15000.0, 12000.0]
        self.tracking.search_with_currency = lambda _f, top_n=1: (
            [(_fake_flight(quotes.pop(0)), "tok")],
            "TWD",
        )

        # 1. track_flight writes TrackedFlight + PriceHistory into SQLite
        res_add = _run(self.server.mcp.call_tool("track_flight", {
            "origin": "TPE", "destination": "NRT", "date": "2027-05-01", "target_price": 12500,
        }))
        self.assertIn("Tracking TPE-NRT-2027-05-01", res_add[0][0].text)

        with self.database.get_session() as session:
            row = session.get(self.database.TrackedFlight, "TPE-NRT-2027-05-01")
            self.assertIsNotNone(row)
            self.assertEqual(len(row.price_history), 1)
            self.assertEqual(row.price_history[0].best_price, 15000.0)

        # 2. list_tracked reads directly from SQLite
        res_list = _run(self.server.mcp.call_tool("list_tracked", {}))
        self.assertIn("TPE -> NRT | 2027-05-01", res_list[0][0].text)
        self.assertIn("1 flight(s) tracked.", res_list[0][0].text)

        # 3. check_prices appends PriceHistory and reports drop + target reached
        res_check = _run(self.server.mcp.call_tool("check_prices", {"threshold": 10.0}))
        chk_txt = res_check[0][0].text
        self.assertIn("DOWN", chk_txt)
        self.assertIn("PRICE DROP", chk_txt)
        self.assertIn("TARGET REACHED", chk_txt)

        with self.database.get_session() as session:
            row = session.get(self.database.TrackedFlight, "TPE-NRT-2027-05-01")
            self.assertEqual(len(row.price_history), 2)

        # 4. remove_tracked deletes from SQLite
        res_rm = _run(self.server.mcp.call_tool("remove_tracked", {"route_id": "TPE-NRT-2027-05-01"}))
        self.assertIn("Removed TPE-NRT-2027-05-01", res_rm[0][0].text)
        with self.database.get_session() as session:
            self.assertIsNone(session.get(self.database.TrackedFlight, "TPE-NRT-2027-05-01"))

    # ---------- Registry Tools & fc_* Collision Aliases Execution ----------

    def test_registry_tools_and_fc_aliases_execute_cleanly(self):
        # resolve_airports
        res_ap = _run(self.server.mcp.call_tool("resolve_airports", {"query": "東京"}))
        ap_data = json.loads(res_ap[0][0].text)
        codes = {m["code"] for m in ap_data.get("matches", [])}
        self.assertTrue({"NRT", "HND"} & codes)

        # create_trip + get_trip_overview + add_trip_expense + get_trip_budget + manage_trip_checklist
        res_trip = _run(self.server.mcp.call_tool("create_trip", {
            "destination": "KIX",
            "depart_date": "2027-06-01",
            "return_date": "2027-06-05",
            "name": "關西測試行",
            "adults": 2,
        }))
        trip_payload = json.loads(res_trip[0][0].text)
        trip_id = trip_payload["trip_id"]

        res_exp = _run(self.server.mcp.call_tool("add_trip_expense", {
            "trip_id": trip_id,
            "title": "一蘭拉麵",
            "amount": 2000,
            "currency": "JPY",
            "category": "food",
        }))
        exp_payload = json.loads(res_exp[0][0].text)
        self.assertTrue(exp_payload.get("ok"))

        res_budget = _run(self.server.mcp.call_tool("get_trip_budget", {"trip_id": trip_id}))
        budget_payload = json.loads(res_budget[0][0].text)
        self.assertGreater(budget_payload["total_twd"], 0)
        self.assertEqual(budget_payload["recent_expenses"][0]["title"], "一蘭拉麵")

        res_ov = _run(self.server.mcp.call_tool("get_trip_overview", {"trip_id": trip_id}))
        ov_payload = json.loads(res_ov[0][0].text)
        self.assertEqual(ov_payload["trip_id"], trip_id)

        res_chk = _run(self.server.mcp.call_tool("manage_trip_checklist", {
            "trip_id": trip_id, "action": "add", "label": "買日本網卡",
        }))
        chk_payload = json.loads(res_chk[0][0].text)
        self.assertTrue(chk_payload.get("ok"))

        # fc_search_flights, fc_track_flight, fc_list_tracked (the 3 collision aliases)
        self.api.search_with_currency = lambda _f, top_n=5, interactive=False: (
            [(_fake_flight(11200), "tok-fc")],
            "TWD",
        )
        res_fc_search = _run(self.server.mcp.call_tool("fc_search_flights", {
            "origin": "TPE", "destination": "KIX", "date": "2027-06-01", "limit": 2,
        }))
        fc_search_data = json.loads(res_fc_search[0][0].text)
        self.assertEqual(fc_search_data["options"][0]["price_twd"], 11200)

        res_fc_track = _run(self.server.mcp.call_tool("fc_track_flight", {
            "origin": "TPE", "destination": "KIX", "date": "2027-06-01", "target_price": 12000,
        }))
        fc_track_data = json.loads(res_fc_track[0][0].text)
        self.assertTrue(fc_track_data.get("ok"))

        res_fc_list = _run(self.server.mcp.call_tool("fc_list_tracked", {}))
        fc_list_data = json.loads(res_fc_list[0][0].text)
        self.assertEqual(fc_list_data["count"], 1)

    # ---------- MCP Resources ----------

    def test_mcp_resources_read_cleanly_offline(self):
        # Seed a trip + flight price history for resources
        res_trip = _run(self.server.mcp.call_tool("create_trip", {
            "destination": "NRT",
            "depart_date": "2027-07-10",
            "return_date": "2027-07-15",
            "name": "東京資源測試",
        }))
        trip_id = json.loads(res_trip[0][0].text)["trip_id"]

        with self.database.get_session() as session:
            session.add(make_flight(
                "TPE-NRT-2027-07-10",
                origin="TPE", destination="NRT", date="2027-07-10", target_price=11000,
            ))
            now = datetime.now(timezone.utc)
            add_price(session, "TPE-NRT-2027-07-10", 13000, now - timedelta(days=1))
            add_price(session, "TPE-NRT-2027-07-10", 10500, now)
            session.commit()

        # 1. trip://{trip_id}/overview
        r_trip = _run(self.server.mcp.read_resource(f"trip://{trip_id}/overview"))
        trip_data = json.loads(r_trip[0].content)
        self.assertEqual(trip_data["trip"]["id"], trip_id)
        self.assertIn("checklist", trip_data)

        # 2. itinerary://{trip_id}/plan
        r_itin = _run(self.server.mcp.read_resource(f"itinerary://{trip_id}/plan"))
        itin_data = json.loads(r_itin[0].content)
        self.assertEqual(itin_data["trip"]["id"], trip_id)
        self.assertIn("days", itin_data)

        # 3. deals://opportunities
        r_deals = _run(self.server.mcp.read_resource("deals://opportunities"))
        deals_data = json.loads(r_deals[0].content)
        self.assertIn("headline", deals_data)
        self.assertGreaterEqual(deals_data["count"], 1)

        # 4. fx://rates
        r_fx = _run(self.server.mcp.read_resource("fx://rates"))
        fx_data = json.loads(r_fx[0].content)
        self.assertIn("JPY", fx_data["rates"])
        self.assertIn("status", fx_data)


if __name__ == "__main__":
    unittest.main()
