"""P0-2 & P1-3: LCC vs FSC Tiered Baselines, Modified Z-score, All-in Moat & Schedule CP Score tests."""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(Path(__file__).parent))

from _dbfixture import TempDatabase, add_price, make_flight  # noqa: E402
import advice  # noqa: E402
import airlines  # noqa: E402
import airports  # noqa: E402
import database  # noqa: E402
import scan_ops  # noqa: E402
import signals  # noqa: E402
import source_health  # noqa: E402
import watches  # noqa: E402

NOW = datetime(2026, 11, 16, 8, tzinfo=timezone.utc)


class _Row:
    def __init__(self, timestamp, price, airline=None):
        self.timestamp = timestamp
        self.best_price = price
        self.airline = airline


class AirlinePolicyAndTierTests(unittest.TestCase):
    def test_airline_policy_csv_columns_and_lookups(self):
        airlines.refresh_policy()
        eva = airlines.policy("EVA Air")
        self.assertIsNotNone(eva)
        self.assertEqual(eva["type"], "FSC")
        self.assertEqual(eva["bag_fee_twd"], 0)
        self.assertEqual(eva["seat_fee_twd"], 0)
        self.assertEqual(eva["brand_tier"], "premium_fsc")
        self.assertGreaterEqual(eva["ontime_score"], 0.85)

        tiger = airlines.policy("台灣虎航")
        self.assertIsNotNone(tiger)
        self.assertEqual(tiger["type"], "LCC")
        self.assertGreaterEqual(tiger["bag_fee_twd"], 1400)
        self.assertGreater(tiger["seat_fee_twd"], 0)
        self.assertEqual(tiger["brand_tier"], "lcc")

        # Composite RT carrier tier
        self.assertEqual(airlines.tier_of("EVA Air / Japan Airlines"), "FSC")
        self.assertEqual(airlines.tier_of("Tigerair Taiwan / Peach Aviation"), "LCC")
        self.assertEqual(airlines.tier_of("EVA Air / Tigerair Taiwan"), "hybrid")

        # All-in price includes bag + seat for LCC
        self.assertEqual(
            airlines.all_in_price_twd(6000, "Tigerair Taiwan"),
            6000 + tiger["bag_fee_twd"] + tiger["seat_fee_twd"],
        )
        self.assertEqual(airlines.all_in_price_twd(9500, "EVA Air"), 9500)


class TieredStatsAndMoatTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-tiered-")
        self.db.start()
        airports.refresh()

    def tearDown(self):
        airports.refresh()
        self.db.stop()

    def _seed_series(self, fid, pairs, destination="NRT", date="2027-01-15", return_date=None):
        with database.get_session() as s:
            s.add(make_flight(fid, destination=destination, date=date, return_date=return_date))
            s.flush()
            for i, (price, carrier) in enumerate(pairs):
                when = NOW - timedelta(days=len(pairs) - 1 - i)
                add_price(s, fid, price, when)
                row = s.query(database.PriceHistory).filter_by(flight_id=fid).order_by(
                    database.PriceHistory.id.desc()
                ).first()
                row.airline = carrier
            s.commit()

    def test_modified_z_score_math(self):
        # Prices = [10000, 10200, 10400, 10600, 10800] -> M = 10400, MAD = 200
        # For x = 9500: Z = 0.6745 * (9500 - 10400) / 200 = -3.03525
        z = advice.modified_z_score(9500, [10000, 10200, 10400, 10600, 10800])
        self.assertEqual(z["median"], 10400)
        self.assertEqual(z["mad"], 200)
        self.assertAlmostEqual(z["z_score"], -3.035, places=2)

        # Flat baseline (MAD=0) clamps denominator to 1.0
        z_flat = advice.modified_z_score(9000, [10000, 10000, 10000, 10000])
        self.assertEqual(z_flat["mad"], 0)
        self.assertLess(z_flat["z_score"], -2.0)

    def test_tiered_watch_separates_fsc_and_lcc_thresholds(self):
        # Mixed history on same flight: 4 LCC days around 6000 + 4 FSC days around 12000, latest FSC 10800 (10% dip!)
        mixed_fsc = [
            (6000, "Tigerair Taiwan"), (6000, "Tigerair Taiwan"),
            (6000, "Tigerair Taiwan"), (6000, "Tigerair Taiwan"),
            (12000, "EVA Air"), (12000, "EVA Air"),
            (12000, "EVA Air"), (12000, "EVA Air"),
            (10800, "EVA Air"),
        ]
        self._seed_series("fsc-dip", mixed_fsc)

        # Pure LCC series with 12% dip (7000 -> 6160): should NOT fire under LCC 20% threshold
        lcc_small_dip = [(7000, "Tigerair Taiwan")] * 4 + [(6160, "Tigerair Taiwan")]
        self._seed_series("lcc-noise", lcc_small_dip, destination="KIX")

        # Pure LCC series with 25% dip (8000 -> 6000): SHOULD fire under LCC 20% threshold
        lcc_big_dip = [(8000, "Tigerair Taiwan")] * 4 + [(6000, "Tigerair Taiwan")]
        self._seed_series("lcc-real", lcc_big_dip, destination="FUK")

        # Tight-variance FSC series with 6% dip but strong Modified Z <= -2.0 (M=11025, MAD=75, Z=-5.6)
        fsc_z_dip = [
            (10900, "China Airlines"), (11000, "China Airlines"),
            (11050, "China Airlines"), (11150, "China Airlines"),
            (10400, "China Airlines"),
        ]
        self._seed_series("fsc-z", fsc_z_dip, destination="CTS")

        watches.save_watch(watches.WatchSpec(
            name="分層追蹤",
            tiered_stats=True,
            min_discount_pct=15,
            min_saving_twd=500,
        ))
        dash = watches.dashboard(NOW)["watches"][0]
        by_id = {c["flight_id"]: c for c in dash["cards"]}

        # Under flat baseline, mixed FSC median would be 9000 (10800 looks +20% expensive!),
        # but tiered_stats separates FSC baseline = 12000 -> 10% dip triggers FSC >= 8% threshold!
        self.assertEqual(by_id["fsc-dip"]["tier_baseline_twd"], 12000)
        self.assertTrue(by_id["fsc-dip"]["special_low"])

        self.assertFalse(by_id["lcc-noise"]["special_low"])
        self.assertTrue(by_id["lcc-real"]["special_low"])
        self.assertTrue(by_id["fsc-z"]["special_low"])
        self.assertLessEqual(by_id["fsc-z"]["tier_modified_z"], -2.0)

        # Airline tier filter on WatchSpec
        watches.save_watch(watches.WatchSpec(name="只看傳統", airline_tier="FSC"))
        fsc_only = watches.dashboard(NOW)["watches"][1]["cards"]
        self.assertEqual({c["flight_id"] for c in fsc_only}, {"fsc-dip", "fsc-z"})

    def test_fsc_moat_recommendation_on_dashboard_and_signals(self):
        # FSC EVA Air 8,500 (all-in 8,500) vs LCC Tigerair 6,800 (all-in 6,800+1,800+600=9,200) -> gap -700 <= 2000
        self._seed_series("fsc-nrt", [(10000, "EVA Air")] * 4 + [(8500, "EVA Air")], destination="NRT")
        self._seed_series("lcc-nrt", [(9000, "Tigerair Taiwan")] * 4 + [(6800, "Tigerair Taiwan")], destination="NRT")

        watches.save_watch(watches.WatchSpec(name="MOAT", tiered_stats=True))
        cards = watches.dashboard(NOW)["watches"][0]["cards"]
        lcc_card = next(c for c in cards if c["flight_id"] == "lcc-nrt")
        self.assertIn("fsc_moat", lcc_card)
        self.assertTrue(lcc_card["fsc_moat"]["recommended"])
        self.assertEqual(lcc_card["fsc_moat"]["gap_twd"], -700)

        # Direct comparison helper beyond moat threshold (> 2000) returns None
        self.assertIsNone(advice.compare_fsc_lcc_moat(12500, "EVA Air", 6800, "Tigerair Taiwan"))

        # Signals collect emits FSC_MOAT when both FSC and LCC are tracked on the same route
        collected = signals.collect(NOW)
        moat_sigs = [s for s in collected if s["kind"] == signals.FSC_MOAT]
        self.assertEqual(len(moat_sigs), 1)
        self.assertIn("傳統航空", moat_sigs[0]["why_now"])

    def test_advice_tiered_mode_and_signals_tiered_mode(self):
        rows = [
            _Row(NOW - timedelta(days=5), 6000, "Tigerair Taiwan"),
            _Row(NOW - timedelta(days=4), 12000, "EVA Air"),
            _Row(NOW - timedelta(days=3), 12000, "EVA Air"),
            _Row(NOW - timedelta(days=2), 12000, "EVA Air"),
            _Row(NOW - timedelta(days=1), 12000, "EVA Air"),
            _Row(NOW, 10800, "EVA Air"),
        ]
        res = advice.build_price_advice("2027-01-15", None, rows, now=NOW, airline="EVA Air", tiered=True)
        self.assertEqual(res["tiered"]["tier"], "FSC")
        self.assertEqual(res["tiered"]["tier_median_twd"], 12000)
        self.assertTrue(res["tiered"]["is_good_deal"])

        # signals.flight_signals tiered=True
        fl = make_flight("TPE-NRT-2027-01-15")
        series = [(r.timestamp, r.best_price, r.airline) for r in rows]
        sigs = signals.flight_signals(fl, series, {"on_target": True, "on_new_low": True}, NOW, tiered=True)
        self.assertTrue(any(s.kind == signals.NEW_LOW_30D and "Modified Z=" in s.why_now for s in sigs))


class ScheduleAndBrandValueScoreTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-cp-")
        self.db.start()

    def tearDown(self):
        self.db.stop()

    def test_usable_play_hours_and_redeye_penalty(self):
        # Day 1 arrive 10:00 -> 22-10 = 12h; Last day depart 20:00 -> 20-8 = 12h => 24h, no red-eye
        good = advice.schedule_utility(
            outbound_dep="06:30", outbound_arr="10:00",
            inbound_dep="20:00", inbound_arr="22:30",
        )
        self.assertEqual(good["usable_play_hours"], 24.0)
        self.assertFalse(good["is_redeye"])
        self.assertEqual(good["redeye_penalty"], 0.0)

        # Red-eye 02:10 departure -> 05:59 boundary and 23:30 arrival
        redeye = advice.schedule_utility(
            outbound_dep="02:10", outbound_arr="06:10",
            inbound_dep="23:30", inbound_arr="03:00",
        )
        self.assertTrue(redeye["is_redeye"])
        self.assertEqual(redeye["redeye_penalty"], 15.0)

    def test_composite_value_score_ranks_daytime_fsc_above_redeye_lcc(self):
        # Option A: Starlux Airlines (premium_fsc), NT$11,000, golden 09:00->13:00 / 19:00->22:00
        # Option B: Tigerair Taiwan (lcc), NT$8,800 base (+2400 bag/seat = 11,200 all-in), red-eye 02:00->06:00 / 07:00->10:00
        ranked = advice.rank_flight_options([
            {
                "id": "lcc-redeye",
                "price_twd": 8800,
                "airline": "Tigerair Taiwan",
                "outbound_dep": "02:00", "outbound_arr": "06:00",
                "inbound_dep": "07:00", "inbound_arr": "10:00",
            },
            {
                "id": "fsc-golden",
                "price_twd": 11000,
                "airline": "Starlux Airlines",
                "outbound_dep": "09:00", "outbound_arr": "13:00",
                "inbound_dep": "19:00", "inbound_arr": "22:00",
            },
        ])
        self.assertEqual(ranked[0]["id"], "fsc-golden")
        self.assertGreater(ranked[0]["value_score"], ranked[1]["value_score"])
        self.assertTrue(ranked[1]["is_redeye"])
        self.assertEqual(ranked[1]["all_in_twd"], 11200)
        self.assertEqual(ranked[0]["all_in_twd"], 11000)

    def test_scan_ops_refresh_attaches_schedule_value_score(self):
        class _Seg:
            def __init__(self, airline, dep_h, arr_h):
                self.airline = type("A", (), {"value": airline, "name": "BR"})()
                self.flight_number = "198"
                self.departure_airport = type("AP", (), {"value": "TPE"})()
                self.arrival_airport = type("AP", (), {"value": "NRT"})()
                self.departure_datetime = datetime(2027, 1, 15, dep_h, 0)
                self.arrival_datetime = datetime(2027, 1, 15, arr_h, 0)

        class _Flight:
            def __init__(self, price, airline, dep_h, arr_h):
                self.price = price
                self.duration = 240
                self.stops = 0
                self.legs = [_Seg(airline, dep_h, arr_h)]

        with database.get_session() as s:
            s.add(make_flight("TPE-NRT-RT", return_date="2027-01-20"))
            s.commit()

        real_leg = scan_ops._attempt_leg
        real_official = scan_ops.cheaper_official_price
        try:
            scan_ops.cheaper_official_price = lambda *a, **k: None
            scan_ops._attempt_leg = lambda o, d, dt, c, st: (
                source_health.OK,
                _Flight(5000.0, "EVA Air", 9, 13) if o == "TPE" else _Flight(5000.0, "EVA Air", 18, 21),
                "TWD",
                None,
            )
            outcome = scan_ops.refresh_flight("TPE-NRT-RT", sleep=lambda _s: None)
        finally:
            scan_ops._attempt_leg = real_leg
            scan_ops.cheaper_official_price = real_official

        self.assertTrue(outcome.ok)
        self.assertIsNotNone(outcome.value_score)
        self.assertEqual(outcome.schedule["usable_play_hours"], 19.0)
        self.assertEqual(outcome.schedule["brand_tier"], "premium_fsc")


if __name__ == "__main__":
    unittest.main()
