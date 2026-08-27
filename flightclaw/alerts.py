"""Per-route notification rules, moved out of module constants.

scripts/daily_check.py decided who got notified with three globals: drop ≥ 8%,
BUY_NOW always fires, target price always fires — one policy for every route,
editable only by editing Python. That is wrong in both directions. A route you
are watching for one specific fare wants 「低於目標價才吵我」 and nothing else;
a speculative one wants to hear about every new low. And nothing ever stopped a
departed flight from notifying forever.

Rules now live per route in `alert_rules`, with sane defaults matching the old
global behaviour so nothing changes until you edit a route. `data/alert_state.json`
is superseded by `alert_log`, which can answer 「今天發過幾次」 rather than only
「上次是哪一級」.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

try:
    from . import notify
    from .database import AlertRule, get_session
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import notify
    from database import AlertRule, get_session

# Priority tiers — a route that qualifies on several conditions reports the
# most actionable one, so the digest never says "跌 9%" about a fare that has
# actually hit your target.
# Distinguishes "caller passed no last-alert" from "caller passed None meaning
# there genuinely isn't one" — the latter must skip the DB lookup.
_UNSET = object()

TIER_TARGET = 3
TIER_BUY = 2
TIER_NEW_LOW = 1
TIER_DROP = 1

DEFAULTS = {
    "on_target": True,
    "on_drop_pct": 8.0,
    "on_new_low": False,
    "on_buy_now": True,
    "max_per_day": 1,
    "paused": False,
    "auto_archive": True,
}


@dataclass
class Decision:
    """Whether to notify about one route right now, and why (or why not)."""

    fire: bool
    tier: int = 0
    tag: str = ""
    reason: str = ""

    def as_dict(self) -> dict:
        return {"fire": self.fire, "tier": self.tier, "tag": self.tag, "reason": self.reason}


def _serialize(rule: AlertRule) -> dict:
    return {
        "flight_id": rule.flight_id,
        "on_target": bool(rule.on_target),
        "on_drop_pct": rule.on_drop_pct,
        "on_new_low": bool(rule.on_new_low),
        "on_buy_now": bool(rule.on_buy_now),
        "max_per_day": rule.max_per_day if rule.max_per_day is not None else 1,
        "paused": bool(rule.paused),
        "auto_archive": bool(rule.auto_archive),
        "updated_at": rule.updated_at.isoformat() if rule.updated_at else None,
    }


def get_rule(flight_id: str) -> dict:
    """This route's rules, falling back to the shipped defaults."""
    with get_session() as session:
        rule = session.get(AlertRule, flight_id)
        if rule is None:
            return {"flight_id": flight_id, **DEFAULTS, "updated_at": None, "default": True}
        payload = _serialize(rule)
        payload["default"] = False
        return payload


def rules_for(flight_ids) -> dict[str, dict]:
    """Rules for many routes in one query, defaults filled in for the rest.

    The tracked list serialises hundreds of routes per request; asking per
    route turned one page load into hundreds of round-trips to SQLite.
    """
    ids = list(flight_ids)
    if not ids:
        return {}
    with get_session() as session:
        rows = session.query(AlertRule).filter(AlertRule.flight_id.in_(ids)).all()
        found = {row.flight_id: {**_serialize(row), "default": False} for row in rows}
    return {
        flight_id: found.get(
            flight_id,
            {"flight_id": flight_id, **DEFAULTS, "updated_at": None, "default": True},
        )
        for flight_id in ids
    }


def ensure_rule(flight_id: str) -> dict:
    """Create the row with defaults if this route has none yet."""
    with get_session() as session:
        rule = session.get(AlertRule, flight_id)
        if rule is None:
            rule = AlertRule(
                flight_id=flight_id,
                on_target=int(DEFAULTS["on_target"]),
                on_drop_pct=DEFAULTS["on_drop_pct"],
                on_new_low=int(DEFAULTS["on_new_low"]),
                on_buy_now=int(DEFAULTS["on_buy_now"]),
                max_per_day=DEFAULTS["max_per_day"],
                paused=int(DEFAULTS["paused"]),
                auto_archive=int(DEFAULTS["auto_archive"]),
            )
            session.add(rule)
            session.commit()
        return _serialize(rule)


def set_rule(flight_id: str, **fields) -> dict:
    """Patch one route's rules; unknown keys are ignored, absent keys unchanged."""
    allowed = set(DEFAULTS)
    with get_session() as session:
        rule = session.get(AlertRule, flight_id)
        if rule is None:
            rule = AlertRule(flight_id=flight_id)
            for key, value in DEFAULTS.items():
                setattr(rule, key, int(value) if isinstance(value, bool) else value)
            session.add(rule)
        for key, value in fields.items():
            if key not in allowed or value is None:
                continue
            if key == "on_drop_pct":
                # 0 or negative means "don't watch percentage drops at all".
                rule.on_drop_pct = float(value) if float(value) > 0 else None
            elif key == "max_per_day":
                rule.max_per_day = max(0, int(value))
            elif isinstance(DEFAULTS[key], bool):
                setattr(rule, key, 1 if value else 0)
            else:
                setattr(rule, key, value)
        rule.updated_at = datetime.now(timezone.utc)
        session.commit()
        return _serialize(rule)


def clear_drop_rule(flight_id: str) -> dict:
    return set_rule(flight_id, on_drop_pct=0)


def is_archived(depart_date: str | None, rule: dict, now: datetime | None = None) -> bool:
    """Departed and auto-archive on → stop scanning and notifying this route."""
    if not rule.get("auto_archive") or not depart_date:
        return False
    now = now or datetime.now(timezone.utc)
    try:
        depart = datetime.strptime(depart_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return False
    return depart.date() < now.date()


def evaluate(
    flight_id: str,
    price: float,
    prev_price: float | None,
    advice: dict,
    target_price: float | None,
    depart_date: str | None = None,
    rule: dict | None = None,
    history_low: float | None = None,
    sent_today: int | None = None,
    last_sent=_UNSET,
    now: datetime | None = None,
) -> Decision:
    """Decide whether this route earns a notification right now.

    Conditions are checked most-actionable first and the first match wins, so
    a fare that hit your target is reported as 達標 rather than as a 12% drop.
    """
    rule = rule or get_rule(flight_id)

    if rule.get("paused"):
        return Decision(False, reason="此追蹤的通知已暫停")
    if is_archived(depart_date, rule, now=now):
        return Decision(False, reason="出發日已過，已自動封存")

    cap = rule.get("max_per_day", 1)
    if cap:
        used = notify.sent_today(flight_id) if sent_today is None else sent_today
        if used >= cap:
            return Decision(False, reason=f"今日已發送 {used}/{cap} 則，達上限")

    matched: Decision | None = None
    if rule.get("on_target") and target_price and price <= target_price:
        matched = Decision(True, TIER_TARGET, "🎯達標", "低於你設定的目標價")
    elif rule.get("on_buy_now") and advice.get("action") == "BUY_NOW":
        matched = Decision(True, TIER_BUY, f"🔥可買{advice.get('score', 0)}", "建議指標翻到可買")
    elif rule.get("on_new_low") and history_low is not None and price < history_low:
        matched = Decision(True, TIER_NEW_LOW, "🆕新低", "刷新觀測期間最低價")
    else:
        drop_pct = rule.get("on_drop_pct")
        if drop_pct and prev_price and prev_price > 0:
            change = ((prev_price - price) / prev_price) * 100
            if change >= drop_pct:
                matched = Decision(True, TIER_DROP, f"📉跌{change:.0f}%",
                                   f"單次下降 {change:.1f}%，超過 {drop_pct:.0f}% 門檻")

    if matched is None:
        return Decision(False, reason="沒有符合的通知條件")

    return _suppress_repeat(flight_id, matched, price, last_sent=last_sent)


def _suppress_repeat(flight_id: str, decision: Decision, price: float,
                     last_sent=_UNSET) -> Decision:
    """Stay quiet about a condition that has already been reported and not improved.

    A route sitting below its target for two weeks satisfies the condition
    every single day. Firing daily is how you learn to ignore the channel —
    which costs you the one alert that mattered. So a repeat only speaks up
    when it escalates (a higher-priority condition) or when the price makes a
    fresh low below whatever was last announced.

    max_per_day is a separate, blunter cap: this is about the same *news*,
    that is about volume.
    """
    previous = notify.last_alert(flight_id) if last_sent is _UNSET else last_sent
    if previous is None:
        return decision

    prev_tier = previous.tier or 0
    prev_price = previous.price
    is_new_low = prev_price is not None and price < prev_price

    if decision.tier > prev_tier:
        return decision  # escalated — genuinely new information
    if is_new_low:
        return Decision(True, decision.tier, decision.tag + "・再低",
                        decision.reason + "，且低於上次通知的價格")
    return Decision(False, reason="與上次通知相同且沒有更低，本次不重複通知")


def describe(rule: dict) -> str:
    """One line the tracking card can show: what will actually notify you."""
    if rule.get("paused"):
        return "通知已暫停"
    parts = []
    if rule.get("on_target"):
        parts.append("低於目標價")
    if rule.get("on_buy_now"):
        parts.append("建議可買")
    if rule.get("on_new_low"):
        parts.append("創新低")
    if rule.get("on_drop_pct"):
        parts.append(f"單日跌超過 {rule['on_drop_pct']:.0f}%")
    if not parts:
        return "沒有啟用任何通知條件"
    cap = rule.get("max_per_day", 1)
    suffix = f"，每天最多 {cap} 次" if cap else ""
    return "、".join(parts) + suffix
