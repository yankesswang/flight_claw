"""Telegram delivery, with the send result recorded rather than swallowed.

daily_check printed "發送失敗" to a log file nobody reads and carried on. For a
tool whose entire value is telling you when to buy, a notification channel that
has quietly been broken for a week is worse than no channel — you think you are
covered. Every send now lands in `alert_log` with its outcome, and the status
page reads that table.
"""

from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

try:
    from .database import AlertLog, get_session
    from .scripts.env_config import env_str
except ImportError:  # loaded via sys.path, which is how every entry point runs
    from database import AlertLog, get_session
    from env_config import env_str

TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def credentials() -> tuple[str, str]:
    return env_str("TELEGRAM_TOKEN"), env_str("ADMIN_ID")


def configured() -> bool:
    token, chat_id = credentials()
    return bool(token and chat_id)


def _quiet_defer(url, **kw):
    """靜音時段（預設 23:00–07:00）把推播排進佇列，07:00 再送；見 Arthur_App/scripts/lib/quiet_hours.py。"""
    try:
        import sys as _sys
        from pathlib import Path as _P
        _lib = str(_P.home() / "Projects" / "Arthur_App" / "scripts" / "lib")
        if _lib not in _sys.path:
            _sys.path.append(_lib)
        from quiet_hours import maybe_defer
        return maybe_defer(url, **kw)
    except Exception:
        return False


def send(text: str, timeout: int = 10) -> tuple[bool, str | None]:
    """Send one message. Returns (delivered, error). Never raises."""
    token, chat_id = credentials()
    if not token or not chat_id:
        return False, "未設定 TELEGRAM_TOKEN / ADMIN_ID"
    body = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if _quiet_defer(TELEGRAM_API.format(token=token), json=body, label="flight_claw"):
        return True, None
    payload = json.dumps(body).encode()
    req = urllib.request.Request(
        TELEGRAM_API.format(token=token),
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return True, None
            return False, f"HTTP {resp.status}"
    except Exception as exc:
        return False, str(exc)


def record(flight_id: str, tier: int, tag: str | None, price: float | None,
           delivered: bool, error: str | None = None, kind: str = "flight") -> None:
    """Log one send. `flight_id` is the subject id — a StayTrack id when
    kind='stay'; see database.AlertLog for why one table carries both."""
    with get_session() as session:
        session.add(AlertLog(
            flight_id=flight_id, kind=kind, sent_at=_now(), tier=tier, tag=tag,
            price=price, delivered=1 if delivered else 0, error=error,
        ))
        session.commit()


def sent_today(flight_id: str, now: datetime | None = None) -> int:
    """Deliveries for this route since local midnight — enforces max_per_day.

    Local, not UTC: 「每天最多一次」 means the day you are living in, and a UTC
    boundary at 08:00 Taipei would let a morning and an evening alert both
    count as "today" on one side and split across two on the other.
    """
    now = now or datetime.now()
    midnight_local = datetime(now.year, now.month, now.day)
    cutoff = midnight_local.astimezone().astimezone(timezone.utc)
    with get_session() as session:
        rows = (
            session.query(AlertLog)
            .filter(AlertLog.flight_id == flight_id, AlertLog.delivered == 1)
            .all()
        )
    return sum(1 for row in rows if _aware(row.sent_at) and _aware(row.sent_at) >= cutoff)


def last_alert(flight_id: str):
    with get_session() as session:
        row = (
            session.query(AlertLog)
            .filter(AlertLog.flight_id == flight_id, AlertLog.delivered == 1)
            .order_by(AlertLog.sent_at.desc())
            .first()
        )
        # Detach a plain snapshot: callers read .tier/.price after the session
        # closes, which would otherwise raise DetachedInstanceError.
        if row is None:
            return None
        return SimpleNamespace(tier=row.tier or 0, price=row.price,
                               sent_at=_aware(row.sent_at), tag=row.tag)


def _aware(value: datetime | None) -> datetime | None:
    """Normalise a stored timestamp to UTC-aware.

    alert_log holds a mix: rows written through SQLAlchemy come back naive,
    while the ones the upgrade migration inserted carry an offset. Comparing
    the two raises TypeError, which took the whole system status page down —
    so every comparison goes through here.
    """
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def health(window_hours: int = 168) -> dict:
    """Delivery health over the last week, for the system status page."""
    cutoff = _now() - timedelta(hours=window_hours)
    with get_session() as session:
        rows = [
            row for row in session.query(AlertLog).all()
            if _aware(row.sent_at) and _aware(row.sent_at) >= cutoff
        ]
        delivered = [row for row in rows if row.delivered]
        failures = [row for row in rows if not row.delivered]
        last_failure = max(failures, key=lambda row: _aware(row.sent_at), default=None)
        last_ok = max(delivered, key=lambda row: _aware(row.sent_at), default=None)
        return {
            "configured": configured(),
            "window_hours": window_hours,
            "delivered": len(delivered),
            "failed": len(failures),
            "last_ok_at": _aware(last_ok.sent_at).isoformat() if last_ok else None,
            "last_failure_at": _aware(last_failure.sent_at).isoformat() if last_failure else None,
            "last_error": last_failure.error if last_failure else None,
            "healthy": configured() and not failures,
        }
