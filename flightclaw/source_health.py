"""Failure classification and per-source health, so a dead source is visible.

The single most misleading thing this app could show was an empty result: a
Google soft-block, a dead network, and "this route genuinely has no flights on
sale yet" all rendered as the same blank. You cannot tell from the UI whether
to retry, wait, or stop watching. Worse, the scan would keep hammering a source
that had already stopped answering.

So every fetch attempt is classified into one of a handful of categories and
recorded against the source that served it. A run of hard failures pauses the
source for a cooldown rather than burning the rest of the scan on it, and the
status page can say 「Google 今天回了 12 次 429」 instead of nothing.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

try:
    from .database import SourceHealth, get_session
except ImportError:  # loaded via sys.path, which is how every entry point runs
    from database import SourceHealth, get_session

# ---------- categories ----------
# Ordered roughly by "how much this tells us to back off".
OK = "ok"
RATE_LIMITED = "rate_limited"       # HTTP 429 / explicit throttle
SOFT_BLOCKED = "soft_blocked"       # empty responses in a streak — throttled without saying so
CONNECTION = "connection"           # DNS/TLS/timeout/socket — our side or the network
NO_FLIGHTS = "no_flights"           # answered fine, nothing matched the filters
NOT_ON_SALE = "not_on_sale"         # departure too far out for tickets to exist yet
INVALID_PRICE = "invalid_price"     # answered, but the price was 0/None/nonsense
ERROR = "error"                     # anything unclassified

# Categories that mean "the source is unhealthy", as opposed to "the route has
# nothing". Only these count toward a pause — otherwise scanning a year of
# dates that are not yet on sale would bench a perfectly healthy source.
UNHEALTHY = {RATE_LIMITED, SOFT_BLOCKED, CONNECTION, ERROR}

CATEGORY_LABELS = {
    OK: "正常",
    RATE_LIMITED: "被限流 (429)",
    SOFT_BLOCKED: "疑似軟限流（連續空回應）",
    CONNECTION: "連線失敗",
    NO_FLIGHTS: "查無班次",
    NOT_ON_SALE: "票尚未開賣",
    INVALID_PRICE: "價格無效",
    ERROR: "未分類錯誤",
}

# After this many consecutive unhealthy results, stop asking for a while.
PAUSE_AFTER_FAILURES = 6
PAUSE_SECONDS = 900          # 15 minutes
MAX_PAUSE_SECONDS = 3600

# Tickets generally are not loaded this far ahead, so an empty response beyond
# the horizon is "not on sale yet", not "no flights".
ON_SALE_HORIZON_DAYS = 330


def _now() -> datetime:
    return datetime.now(timezone.utc)


def classify_exception(exc: BaseException) -> str:
    """Map a transport failure onto a category the UI can act on."""
    text = f"{type(exc).__name__}: {exc}".lower()
    if "429" in text or "too many requests" in text or "rate limit" in text:
        return RATE_LIMITED
    if any(k in text for k in (
        "timeout", "timed out", "connection", "ssl", "dns", "resolve",
        "unreachable", "reset by peer", "broken pipe", "proxy",
    )):
        return CONNECTION
    return ERROR


def classify_empty(depart_date: str | None, now: datetime | None = None) -> str:
    """An empty result means different things near and far from today.

    Airlines load inventory roughly 11 months out. An empty answer for a date
    beyond that is expected and should never be reported as a failure — a
    yearlong scan would otherwise be mostly "errors" every night.
    """
    now = now or _now()
    if not depart_date:
        return NO_FLIGHTS
    try:
        depart = datetime.strptime(depart_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return NO_FLIGHTS
    if (depart - now).days > ON_SALE_HORIZON_DAYS:
        return NOT_ON_SALE
    return NO_FLIGHTS


def label(category: str) -> str:
    return CATEGORY_LABELS.get(category, category)


def _row(session, name: str) -> SourceHealth:
    row = session.get(SourceHealth, name)
    if row is None:
        row = SourceHealth(name=name)
        session.add(row)
    return row


def record_ok(name: str) -> None:
    """A successful fetch: clear the failure streak and lift any pause."""
    with get_session() as session:
        row = _row(session, name)
        row.ok_count = (row.ok_count or 0) + 1
        row.consecutive_failures = 0
        row.last_ok_at = _now()
        row.last_category = OK
        row.paused_until = None
        session.commit()


def record_failure(name: str, category: str, message: str | None = None) -> dict:
    """Record one failure; pause the source if the streak is long enough.

    Returns the resulting health row as a dict so a caller can log or surface
    "paused until …" without a second query.
    """
    with get_session() as session:
        row = _row(session, name)
        row.fail_count = (row.fail_count or 0) + 1
        row.last_fail_at = _now()
        row.last_category = category
        row.last_error = (message or "")[:500] or None
        if category in UNHEALTHY:
            row.consecutive_failures = (row.consecutive_failures or 0) + 1
            if row.consecutive_failures >= PAUSE_AFTER_FAILURES:
                # Back off harder the longer it stays broken, capped so the
                # source is always retried within the hour.
                extra = row.consecutive_failures - PAUSE_AFTER_FAILURES
                seconds = min(PAUSE_SECONDS * (2 ** extra), MAX_PAUSE_SECONDS)
                row.paused_until = _now() + timedelta(seconds=seconds)
        else:
            # "No flights on this date" says nothing about the source's health.
            row.consecutive_failures = 0
        session.commit()
        return _serialize(row)


def paused_until(name: str) -> datetime | None:
    with get_session() as session:
        row = session.get(SourceHealth, name)
        if not row or not row.paused_until:
            return None
        until = row.paused_until
        if until.tzinfo is None:
            until = until.replace(tzinfo=timezone.utc)
        return until if until > _now() else None


def is_paused(name: str) -> bool:
    return paused_until(name) is not None


def reset(name: str) -> None:
    """Clear a pause by hand — the 「重試」 button on the status page."""
    with get_session() as session:
        row = session.get(SourceHealth, name)
        if row:
            row.paused_until = None
            row.consecutive_failures = 0
            session.commit()


def _serialize(row: SourceHealth) -> dict:
    def iso(value):
        return value.isoformat() if value else None

    until = row.paused_until
    if until is not None and until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    total = (row.ok_count or 0) + (row.fail_count or 0)
    return {
        "name": row.name,
        "ok_count": row.ok_count or 0,
        "fail_count": row.fail_count or 0,
        "success_rate": round((row.ok_count or 0) / total * 100, 1) if total else None,
        "consecutive_failures": row.consecutive_failures or 0,
        "last_ok_at": iso(row.last_ok_at),
        "last_fail_at": iso(row.last_fail_at),
        "last_category": row.last_category,
        "last_category_label": label(row.last_category) if row.last_category else None,
        "last_error": row.last_error,
        "paused_until": iso(until),
        "paused": bool(until and until > _now()),
        "healthy": not (until and until > _now()) and (row.consecutive_failures or 0) == 0,
    }


def all_sources() -> list[dict]:
    with get_session() as session:
        rows = session.query(SourceHealth).order_by(SourceHealth.name).all()
        return [_serialize(row) for row in rows]
