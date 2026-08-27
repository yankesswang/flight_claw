"""Per-route notification rules, and the two things that keep them quiet.

Two independent brakes, easy to conflate:

  * max_per_day  — a volume cap, "don't send me more than N a day"
  * repeat suppression — a *news* filter: a route that has sat below its target
    for a week satisfies the condition daily, and firing daily is how you learn
    to ignore the channel

They compose, and both must survive being moved out of the module constants
that used to encode them.
"""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import alerts  # noqa: E402
import database  # noqa: E402
import notify  # noqa: E402

from _dbfixture import TempDatabase, make_flight  # noqa: E402

BUY = {"action": "BUY_NOW", "score": 72}
WAIT = {"action": "WAIT", "score": 12}


class _Sent:
    """Stand-in for an alert_log row."""

    def __init__(self, tier, price):
        self.tier = tier
        self.price = price


class RuleDefaultTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-alerts-")
        self.db.start()
        with database.get_session() as session:
            session.add(make_flight("TPE-NRT-2027-01-15", target_price=8000))
            session.commit()

    def tearDown(self):
        self.db.stop()

    def test_defaults_reproduce_the_old_global_policy(self):
        """Nothing may change for existing routes until someone edits one."""
        rule = alerts.get_rule("TPE-NRT-2027-01-15")
        self.assertTrue(rule["on_target"])
        self.assertTrue(rule["on_buy_now"])
        self.assertEqual(rule["on_drop_pct"], 8.0)     # was _DROP_THRESHOLD_PCT
        self.assertFalse(rule["on_new_low"])
        self.assertEqual(rule["max_per_day"], 1)
        self.assertTrue(rule["default"])

    def test_setting_a_rule_persists_and_stops_being_a_default(self):
        alerts.set_rule("TPE-NRT-2027-01-15", on_new_low=True, max_per_day=3)
        rule = alerts.get_rule("TPE-NRT-2027-01-15")
        self.assertTrue(rule["on_new_low"])
        self.assertEqual(rule["max_per_day"], 3)
        self.assertFalse(rule["default"])

    def test_zero_drop_pct_disables_the_condition(self):
        """A null would be indistinguishable from 'leave unchanged'."""
        rule = alerts.set_rule("TPE-NRT-2027-01-15", on_drop_pct=0)
        self.assertIsNone(rule["on_drop_pct"])
        self.assertNotIn("跌", alerts.describe(alerts.get_rule("TPE-NRT-2027-01-15")))

    def test_rules_for_batches_lookups_and_fills_in_defaults(self):
        alerts.set_rule("TPE-NRT-2027-01-15", on_new_low=True)
        rules = alerts.rules_for(["TPE-NRT-2027-01-15", "TPE-XXX-2027-01-01"])
        self.assertTrue(rules["TPE-NRT-2027-01-15"]["on_new_low"])
        self.assertTrue(rules["TPE-XXX-2027-01-01"]["default"])

    def test_describe_states_what_will_actually_notify_you(self):
        text = alerts.describe(alerts.get_rule("TPE-NRT-2027-01-15"))
        self.assertIn("低於目標價", text)
        self.assertIn("每天最多 1 次", text)
        paused = alerts.set_rule("TPE-NRT-2027-01-15", paused=True)
        self.assertEqual(alerts.describe(alerts.get_rule("TPE-NRT-2027-01-15")), "通知已暫停")
        self.assertTrue(paused["paused"])


class EvaluationTests(unittest.TestCase):
    """No DB needed: rules and last-sent state are both injected."""

    def _eval(self, price, prev=None, advice=None, target=None, rule=None,
              low=None, sent_today=0, last=None, depart="2027-01-15"):
        merged = {**alerts.DEFAULTS, **(rule or {})}
        return alerts.evaluate(
            "flight", price, prev, advice or WAIT, target,
            depart_date=depart, rule=merged, history_low=low,
            sent_today=sent_today, last_sent=last,
        )

    def test_target_outranks_everything_else(self):
        """A fare that hit your target must not be reported as 'down 12%'."""
        decision = self._eval(7000, prev=8000, advice=BUY, target=7500)
        self.assertTrue(decision.fire)
        self.assertEqual(decision.tier, alerts.TIER_TARGET)
        self.assertIn("達標", decision.tag)

    def test_buy_now_fires_when_no_target_is_set(self):
        decision = self._eval(9000, prev=9100, advice=BUY)
        self.assertTrue(decision.fire)
        self.assertEqual(decision.tier, alerts.TIER_BUY)

    def test_percentage_drop_uses_the_route_s_own_threshold(self):
        loose = self._eval(9000, prev=9500, rule={"on_drop_pct": 3})   # 5.3% drop
        strict = self._eval(9000, prev=9500, rule={"on_drop_pct": 20})
        self.assertTrue(loose.fire)
        self.assertFalse(strict.fire)

    def test_new_low_only_fires_when_the_route_asked_for_it(self):
        off = self._eval(7000, prev=7100, low=7500)
        on = self._eval(7000, prev=7100, low=7500, rule={"on_new_low": True, "on_drop_pct": 0})
        self.assertFalse(off.fire)
        self.assertTrue(on.fire)
        self.assertIn("新低", on.tag)

    def test_paused_route_never_fires(self):
        decision = self._eval(1, prev=99999, advice=BUY, target=100, rule={"paused": True})
        self.assertFalse(decision.fire)
        self.assertIn("暫停", decision.reason)

    def test_departed_route_with_auto_archive_stops_notifying(self):
        yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
        decision = self._eval(1, prev=99999, target=100, depart=yesterday)
        self.assertFalse(decision.fire)
        self.assertIn("封存", decision.reason)

    def test_auto_archive_can_be_turned_off(self):
        yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
        decision = self._eval(1, prev=99999, target=100, depart=yesterday,
                              rule={"auto_archive": False})
        self.assertTrue(decision.fire)

    def test_daily_cap_blocks_further_sends(self):
        under = self._eval(7000, target=8000, sent_today=0, rule={"max_per_day": 2})
        at_cap = self._eval(7000, target=8000, sent_today=2, rule={"max_per_day": 2})
        self.assertTrue(under.fire)
        self.assertFalse(at_cap.fire)
        self.assertIn("上限", at_cap.reason)

    def test_cap_of_zero_means_unlimited(self):
        decision = self._eval(7000, target=8000, sent_today=99, rule={"max_per_day": 0})
        self.assertTrue(decision.fire)

    def test_same_news_twice_stays_quiet(self):
        """Below target for a week satisfies the rule daily; it isn't news daily."""
        decision = self._eval(7000, target=8000, last=_Sent(alerts.TIER_TARGET, 7000))
        self.assertFalse(decision.fire)
        self.assertIn("不重複", decision.reason)

    def test_a_fresh_low_below_the_last_alert_speaks_up_again(self):
        decision = self._eval(6500, target=8000, last=_Sent(alerts.TIER_TARGET, 7000))
        self.assertTrue(decision.fire)
        self.assertIn("再低", decision.tag)

    def test_escalating_to_a_higher_tier_speaks_up_even_at_the_same_price(self):
        decision = self._eval(7000, target=8000, last=_Sent(alerts.TIER_DROP, 7000))
        self.assertTrue(decision.fire)
        self.assertEqual(decision.tier, alerts.TIER_TARGET)


class DeliveryRecordTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-notify-")
        self.db.start()

    def tearDown(self):
        self.db.stop()

    def test_failed_sends_are_recorded_and_do_not_count_toward_the_daily_cap(self):
        """A notification that never arrived must not use up today's quota."""
        notify.record("flight", 3, "🎯達標", 7000, delivered=False, error="HTTP 502")
        self.assertEqual(notify.sent_today("flight"), 0)
        health = notify.health()
        self.assertEqual(health["failed"], 1)
        self.assertEqual(health["last_error"], "HTTP 502")
        self.assertFalse(health["healthy"])

    def test_successful_sends_count_and_report_healthy(self):
        notify.record("flight", 3, "🎯達標", 7000, delivered=True)
        self.assertEqual(notify.sent_today("flight"), 1)
        self.assertEqual(notify.health()["delivered"], 1)

    def test_send_without_credentials_reports_the_reason_instead_of_raising(self):
        import os

        saved = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("ADMIN_ID")
        os.environ["TELEGRAM_TOKEN"] = ""
        os.environ["ADMIN_ID"] = ""
        try:
            delivered, error = notify.send("hello")
            self.assertFalse(delivered)
            self.assertIn("TELEGRAM_TOKEN", error)
        finally:
            for key, value in zip(("TELEGRAM_TOKEN", "ADMIN_ID"), saved):
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


if __name__ == "__main__":
    unittest.main()
