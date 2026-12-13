"""P0-1: Anchor-Date x Flex-Duration Scan & Watch tests."""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(Path(__file__).parent))

from _dbfixture import TempDatabase, add_price, make_flight  # noqa: E402
import airports  # noqa: E402
import database  # noqa: E402
import scan_ops  # noqa: E402
import source_health  # noqa: E402
import watches  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from routes_watches import router  # noqa: E402

NOW = datetime(2026, 11, 16, 8, tzinfo=timezone.utc)


class _Seg:
    def __init__(self, airline, dep_h, arr_h):
        self.airline = type("A", (), {"value": airline, "name": airline})()
        self.flight_number = "101"
        self.departure_airport = type("AP", (), {"value": "TPE"})()
        self.arrival_airport = type("AP", (), {"value": "NRT"})()
        self.departure_datetime = datetime(2027, 2, 1, dep_h, 0)
        self.arrival_datetime = datetime(2027, 2, 1, arr_h, 0)


class _FliResult:
    def __init__(self, price, airline="EVA Air", dep_h=9, arr_h=13):
        self.price = float(price)
        self.duration = 240
        self.stops = 0
        self.legs = [_Seg(airline, dep_h, arr_h)]


class AnchorFlexScanTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-flex-")
        self.db.start()
        airports.refresh()
        app = FastAPI()
        app.include_router(router)
        self.client = TestClient(app)

    def tearDown(self):
        airports.refresh()
        self.db.stop()

    def _seed_ow(self, origin, dest, day, price, airline="China Airlines"):
        fid = f"{origin}-{dest}-{day}-OW"
        with database.get_session() as s:
            s.add(make_flight(fid, origin=origin, destination=dest, date=day))
            s.flush()
            add_price(s, fid, price, NOW, booking_url=None)
            row = s.query(database.PriceHistory).filter_by(flight_id=fid).first()
            row.airline = airline
            s.commit()

    def _seed_stay_band(self, city_code, checkin, nights, p50_twd):
        with database.get_session() as s:
            s.add(database.StayQuote(
                city_code=city_code,
                checkin=checkin,
                nights=nights,
                adults=2,
                tier_key="3star+|rating8+|double",
                p25=p50_twd * 0.85,
                p50=p50_twd,
                p75=p50_twd * 1.2,
                sample_count=12,
                currency="TWD",
                p50_twd=p50_twd,
                provider="demo",
                fetched_at=NOW,
            ))
            s.commit()

    def test_watch_spec_anchor_validation_and_persistence(self):
        # Bare targeted watch without scope must still fail with 422
        self.assertEqual(
            self.client.post("/api/watches", json={"name": "x", "mode": "targeted"}).status_code,
            422,
        )
        # Invalid min > max or missing anchor_side
        self.assertEqual(
            self.client.post("/api/watches", json={
                "name": "flex", "mode": "targeted",
                "anchor_date": "2027-02-01", "anchor_side": "depart",
                "min_days": 8, "max_days": 4,
            }).status_code,
            422,
        )
        self.assertEqual(
            self.client.post("/api/watches", json={
                "name": "flex", "mode": "targeted",
                "anchor_date": "2027-02-01",
            }).status_code,
            422,
        )
        # Valid anchor_date watch satisfies mode="targeted"
        resp = self.client.post("/api/watches", json={
            "name": "二月彈性東京",
            "mode": "targeted",
            "origin": "TPE",
            "destinations": ["NRT"],
            "trip_type": "roundtrip",
            "anchor_date": "2027-02-01",
            "anchor_side": "depart",
            "min_days": 4,
            "max_days": 7,
            "airline_tier": "FSC",
            "tiered_stats": True,
        })
        self.assertEqual(resp.status_code, 201)
        data = resp.json()
        self.assertEqual(data["anchor_date"], "2027-02-01")
        self.assertEqual(data["anchor_side"], "depart")
        self.assertEqual((data["min_days"], data["max_days"]), (4, 7))
        self.assertTrue(data["tiered_stats"])
        reloaded = watches.list_watches()[0]
        self.assertEqual(reloaded["anchor_date"], "2027-02-01")
        self.assertEqual(reloaded["airline_tier"], "FSC")

    def test_anchor_depart_flex_scan_computes_flight_plus_stay_net_savings(self):
        # Depart fixed 2027-02-01 (OW = 6,000)
        # Return options:
        # 4d (2027-02-05): ret OW = 6,000 => flight 12,000 + stay (4 * 3,000 = 12,000) = 24,000 (baseline)
        # 5d (2027-02-06): ret OW = 2,400 => flight  8,400 + stay (5 * 3,000 = 15,000) = 23,400 (net save +600!)
        # 6d (2027-02-07): ret OW = 5,500 => flight 11,500 + stay (6 * 3,000 = 18,000) = 29,500 (net -5,500)
        self._seed_ow("TPE", "NRT", "2027-02-01", 6000, "EVA Air")
        self._seed_ow("NRT", "TPE", "2027-02-05", 6000, "EVA Air")
        self._seed_ow("NRT", "TPE", "2027-02-06", 2400, "EVA Air")
        self._seed_ow("NRT", "TPE", "2027-02-07", 5500, "EVA Air")
        for n in (4, 5, 6):
            self._seed_stay_band("TYO", "2027-02-01", n, 3000)

        res = watches.anchor_flex_scan(
            "TPE", "NRT", "2027-02-01", "depart", 4, 6,
            include_stay_band=True, verify_top_k=0,
        )
        self.assertEqual(res["baseline_days"], 4)
        self.assertEqual(res["best_flight_days"], 5)
        self.assertEqual(res["best_net_days"], 5)
        self.assertEqual(res["best_net_total_twd"], 23400)
        self.assertEqual(res["best_net_savings_twd"], 600)

        by_days = {r["days"]: r for r in res["rows"]}
        self.assertEqual(by_days[5]["flight_delta_twd"], -3600)
        self.assertEqual(by_days[5]["stay_delta_twd"], 3000)
        self.assertEqual(by_days[5]["net_delta_twd"], -600)
        self.assertEqual(by_days[5]["net_savings_twd"], 600)

        # Without stay band: purely flight delta
        flight_only = watches.anchor_flex_scan(
            "TPE", "NRT", "2027-02-01", "depart", 4, 6,
            include_stay_band=False, verify_top_k=0,
        )
        f_by_days = {r["days"]: r for r in flight_only["rows"]}
        self.assertIsNone(f_by_days[5]["stay_total_twd"])
        self.assertEqual(f_by_days[5]["net_savings_twd"], 3600)

    def test_anchor_return_side_and_per_night_stay_bands(self):
        # Fixed return 2027-02-10
        self._seed_ow("NRT", "TPE", "2027-02-10", 5000, "China Airlines")
        self._seed_ow("TPE", "NRT", "2027-02-06", 7000, "China Airlines")  # 4d
        self._seed_ow("TPE", "NRT", "2027-02-05", 3500, "China Airlines")  # 5d
        for day, rate in [
            ("2027-02-05", 2800),
            ("2027-02-06", 2800),
            ("2027-02-07", 2800),
            ("2027-02-08", 2800),
            ("2027-02-09", 2800),
        ]:
            self._seed_stay_band("TYO", day, 1, rate)

        res = watches.anchor_flex_scan(
            "TPE", "NRT", "2027-02-10", "return", 4, 5,
            include_stay_band=True, verify_top_k=0,
        )
        by_days = {r["days"]: r for r in res["rows"]}
        self.assertEqual(by_days[4]["depart_date"], "2027-02-06")
        self.assertEqual(by_days[4]["return_date"], "2027-02-10")
        self.assertEqual(by_days[4]["stay_total_twd"], 11200)
        self.assertEqual(by_days[5]["depart_date"], "2027-02-05")
        self.assertEqual(by_days[5]["stay_total_twd"], 14000)
        self.assertEqual(res["best_net_days"], 5)
        self.assertEqual(by_days[5]["net_savings_twd"], 700)

    def test_top3_verification_and_test_mode_fail_closed(self):
        self._seed_ow("TPE", "NRT", "2027-02-01", 5000, "EVA Air")
        for days, ret_day, p in [
            (3, "2027-02-04", 7000),
            (4, "2027-02-05", 4000),
            (5, "2027-02-06", 3000),
            (6, "2027-02-07", 4500),
            (7, "2027-02-08", 8000),
        ]:
            self._seed_ow("NRT", "TPE", ret_day, p, "EVA Air")

        # Unpatched in FLIGHTCLAW_TEST_MODE=1 must fail fast without hitting live fli
        unpatched = watches.anchor_flex_scan(
            "TPE", "NRT", "2027-02-01", "depart", 3, 7,
            include_stay_band=False, verify_top_k=3,
        )
        self.assertEqual(unpatched["verified_count"], 0)
        for r in unpatched["rows"]:
            self.assertFalse(r["verified"])

        # Patched _attempt_leg verifies ONLY top-3 cheapest durations (days 5, 4, 6)
        calls = []
        real_attempt_leg = scan_ops._attempt_leg
        try:
            def fake_leg(origin, dest, day, cabin, stops):
                calls.append((origin, dest, day))
                if origin == "TPE":
                    return source_health.OK, _FliResult(4800, "EVA Air", dep_h=9, arr_h=13), "TWD", None
                return source_health.OK, _FliResult(3200, "EVA Air", dep_h=18, arr_h=21), "TWD", None

            scan_ops._attempt_leg = fake_leg
            verified = watches.anchor_flex_scan(
                "TPE", "NRT", "2027-02-01", "depart", 3, 7,
                include_stay_band=False, verify_top_k=3,
            )
        finally:
            scan_ops._attempt_leg = real_attempt_leg

        self.assertEqual(verified["verified_count"], 3)
        by_days = {r["days"]: r for r in verified["rows"]}
        for d in (4, 5, 6):
            self.assertTrue(by_days[d]["verified"])
            self.assertEqual(by_days[d]["verified_flight_twd"], 8000)
            self.assertIsNotNone(by_days[d]["value_score"])
            self.assertEqual(by_days[d]["usable_play_hours"], 19.0)  # (22-13) + (18-8)
        for d in (3, 7):
            self.assertFalse(by_days[d]["verified"])
        # Shared outbound leg (2027-02-01) cached: 1 outbound + 3 return = 4 calls
        self.assertEqual(len(calls), 4)

    def test_flex_scan_endpoint_and_tool_specs(self):
        self._seed_ow("TPE", "NRT", "2027-02-01", 5000, "EVA Air")
        self._seed_ow("NRT", "TPE", "2027-02-05", 4500, "EVA Air")
        self._seed_ow("NRT", "TPE", "2027-02-06", 4000, "EVA Air")

        r = self.client.post("/api/watches/flex-scan", json={
            "origin": "TPE",
            "destination": "NRT",
            "anchor_date": "2027-02-01",
            "anchor_side": "depart",
            "min_days": 4,
            "max_days": 5,
            "include_stay_band": True,
            "verify_top_k": 0,
        })
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["best_flight_days"], 5)
        self.assertEqual(body["best_flight_twd"], 9000)

        # Invalid range returns 422
        bad = self.client.post("/api/watches/flex-scan", json={
            "origin": "TPE", "destination": "NRT",
            "anchor_date": "2027-02-01", "anchor_side": "depart",
            "min_days": 7, "max_days": 3,
        })
        self.assertEqual(bad.status_code, 422)

        # Domain-local TOOL_SPECS contract
        self.assertEqual(len(watches.TOOL_SPECS), 1)
        spec = watches.TOOL_SPECS[0]
        self.assertEqual(spec["schema"]["function"]["name"], "anchor_flex_scan")
        self.assertFalse(spec["mutating"])
        tool_out = spec["impl"]("TPE", "NRT", "2027-02-01", "depart", 4, 5, True, 0)
        self.assertEqual(tool_out["best_flight_days"], 5)


if __name__ == "__main__":
    unittest.main()
