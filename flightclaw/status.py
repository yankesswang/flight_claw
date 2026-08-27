"""System status: one place that can answer 「昨晚的掃描跑完了嗎？」.

Schedule state used to live in three places that never agreed — launchd plists
(when it should run), files under logs/ (what happened), and scan_status.sh
(a grep over those logs). None was reachable from the app, so the UI could not
tell you whether the prices on screen came from a complete scan, a scan that
died half-way, or a scan that never started. That is the difference between a
number you can spend money on and one you cannot.

Every scheduled entry point now writes a `job_runs` row when it finishes, and
this module reads only that table plus the health records the scan already
keeps. `scripts/scan_status.sh` remains for the terminal; it is no longer the
only way to find out.
"""

from __future__ import annotations

import json
from datetime import datetime, time as dtime, timedelta, timezone

try:
    from . import backup as backup_mod
    from . import fx, fx_track, jobs, migrations, notify, source_health
    from . import database as db
    from .database import JobRun, PriceHistory, TrackedFlight, get_session
    from .scripts.env_config import env_str
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import backup as backup_mod
    import fx
    import fx_track
    import jobs
    import migrations
    import notify
    import source_health
    import database as db
    from database import JobRun, PriceHistory, TrackedFlight, get_session
    from env_config import env_str

# Kind → (display name, env var holding "HH:MM", default matching the shipped
# launchd plists). Changing a schedule means editing the plist AND this default,
# so the env var exists to keep them in one place on an install that differs.
SCHEDULES = {
    "daily_check": ("每日追蹤刷新", "FLIGHTCLAW_SCHEDULE_DAILY_CHECK", "09:00"),
    "rolling_scan": ("全年掃描", "FLIGHTCLAW_SCHEDULE_SCAN", "04:30"),
    "backup": ("資料庫備份", "FLIGHTCLAW_SCHEDULE_BACKUP", "03:30"),
    # 排在全年掃描之後，不是同時：兩者共用同一個家用 IP，搶在一起會讓機票掃描
    # 看起來像被限流 —— 那正是這個專案花最多力氣讓它變得看得懂的那個症狀。
    "stay_scan": ("住宿掃描", "FLIGHTCLAW_SCHEDULE_STAY_SCAN", "05:30"),
    # 匯率只有一天一個收盤價，抓早了拿到的是前一天的數字。排在其他工作之後，
    # 因為它打的是完全不同的來源（Yahoo），不會跟票價掃描搶同一個限流桶。
    "fx_check": ("匯率追蹤", "FLIGHTCLAW_SCHEDULE_FX_CHECK", "08:30"),
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value):
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


# ---------- recording ----------

def record_run(
    kind: str,
    status: str,
    started_at: datetime,
    ok_count: int = 0,
    skipped_count: int = 0,
    failed_count: int = 0,
    rate_limited_count: int = 0,
    error: str | None = None,
    failures: list[dict] | None = None,
    meta: dict | None = None,
) -> int:
    """Persist the outcome of one scheduled run. Returns its row id."""
    with get_session() as session:
        row = JobRun(
            kind=kind,
            status=status,
            started_at=started_at,
            finished_at=_now(),
            ok_count=ok_count,
            skipped_count=skipped_count,
            failed_count=failed_count,
            rate_limited_count=rate_limited_count,
            error=error,
            failures_json=json.dumps(failures or [], ensure_ascii=False),
            meta_json=json.dumps(meta or {}, ensure_ascii=False),
        )
        session.add(row)
        session.commit()
        return row.id


def _serialize_run(row: JobRun) -> dict:
    started = _aware(row.started_at)
    finished = _aware(row.finished_at)
    return {
        "id": row.id,
        "kind": row.kind,
        "status": row.status,
        "started_at": started.isoformat() if started else None,
        "finished_at": finished.isoformat() if finished else None,
        "duration_seconds": int((finished - started).total_seconds()) if started and finished else None,
        "ok_count": row.ok_count or 0,
        "skipped_count": row.skipped_count or 0,
        "failed_count": row.failed_count or 0,
        "rate_limited_count": row.rate_limited_count or 0,
        "error": row.error,
        "failures": json.loads(row.failures_json) if row.failures_json else [],
        "meta": json.loads(row.meta_json) if row.meta_json else {},
    }


def last_run(kind: str) -> dict | None:
    with get_session() as session:
        row = (
            session.query(JobRun)
            .filter(JobRun.kind == kind)
            .order_by(JobRun.started_at.desc())
            .first()
        )
        return _serialize_run(row) if row else None


def recent_runs(limit: int = 20, kind: str | None = None) -> list[dict]:
    with get_session() as session:
        query = session.query(JobRun)
        if kind:
            query = query.filter(JobRun.kind == kind)
        rows = query.order_by(JobRun.started_at.desc()).limit(max(1, min(limit, 100))).all()
        return [_serialize_run(row) for row in rows]


# ---------- schedule ----------

def _next_occurrence(hhmm: str, now_local: datetime) -> datetime | None:
    try:
        hour, minute = (int(part) for part in hhmm.split(":", 1))
        target = dtime(hour=hour, minute=minute)
    except (ValueError, TypeError):
        return None
    candidate = now_local.replace(
        hour=target.hour, minute=target.minute, second=0, microsecond=0
    )
    if candidate <= now_local:
        candidate += timedelta(days=1)
    return candidate


def schedule_status() -> list[dict]:
    """Every scheduled job: when it last ran, how it went, when it runs next."""
    now_local = datetime.now().astimezone()
    out = []
    for kind, (label, env_var, default) in SCHEDULES.items():
        at = env_str(env_var, default)
        run = last_run(kind)
        next_at = _next_occurrence(at, now_local)
        overdue = False
        if run and run["started_at"]:
            last_started = datetime.fromisoformat(run["started_at"])
            # Daily jobs: anything over 36h since the last start means a run was
            # missed, whatever the log says.
            overdue = (_now() - last_started) > timedelta(hours=36)
        else:
            overdue = True
        out.append({
            "kind": kind,
            "label": label,
            "at": at,
            "next_run_at": next_at.isoformat() if next_at else None,
            "last_run": run,
            "overdue": overdue,
            "healthy": bool(run and run["status"] in ("ok", "partial") and not overdue),
        })
    return out


# ---------- data freshness ----------

def data_freshness() -> dict:
    """How old the newest price in the DB is — the honest 「資料多久前更新」."""
    with get_session() as session:
        newest = (
            session.query(PriceHistory.timestamp)
            .order_by(PriceHistory.timestamp.desc())
            .first()
        )
        total_rows = session.query(PriceHistory).count()
        tracked = (
            session.query(TrackedFlight)
            .filter(~TrackedFlight.id.like("%-OW"))
            .count()
        )
        scan_rows = (
            session.query(TrackedFlight)
            .filter(TrackedFlight.id.like("%-OW"))
            .count()
        )
    newest_ts = _aware(newest[0]) if newest and newest[0] else None
    age = int((_now() - newest_ts).total_seconds()) if newest_ts else None
    return {
        "newest_price_at": newest_ts.isoformat() if newest_ts else None,
        "age_seconds": age,
        "price_rows": total_rows,
        "tracked_routes": tracked,
        "scan_routes": scan_rows,
    }


def database_status() -> dict:
    import os

    path = db.DB_PATH
    size = os.path.getsize(path) if os.path.exists(path) else 0
    wal = path + "-wal"
    return {
        "path": path,
        "size_bytes": size,
        "wal_bytes": os.path.getsize(wal) if os.path.exists(wal) else 0,
        "schema_version": migrations.current_version(db.engine),
        "pending_migrations": migrations.pending(db.engine),
    }


def rate_limit_counts(hours: int = 24) -> dict:
    """429/soft-block totals over the window, from the scheduled runs' own tally."""
    cutoff = _now() - timedelta(hours=hours)
    with get_session() as session:
        rows = session.query(JobRun).filter(JobRun.started_at >= cutoff).all()
    return {
        "window_hours": hours,
        "rate_limited": sum(row.rate_limited_count or 0 for row in rows),
        "failed": sum(row.failed_count or 0 for row in rows),
        "runs": len(rows),
    }


def failed_items(limit: int = 50) -> list[dict]:
    """Everything the most recent run of each kind failed on — 「重跑失敗項目」.

    Deliberately reads only the newest run per kind: re-running last week's
    failures would fire off a pile of requests for routes that have since
    succeeded, which is the opposite of what the button is for.
    """
    out: list[dict] = []
    for kind in SCHEDULES:
        run = last_run(kind)
        if not run:
            continue
        for failure in run.get("failures", []):
            if failure.get("retryable") is False:
                continue
            out.append({**failure, "kind": kind, "run_id": run["id"]})
    return out[:limit]


def snapshot() -> dict:
    """Everything the 系統狀態 page renders, in one call."""
    return {
        "generated_at": _now().isoformat(),
        "schedules": schedule_status(),
        "freshness": data_freshness(),
        "sources": source_health.all_sources(),
        "fx": fx.status(),
        "fx_tracking": fx_track.status(),
        "telegram": notify.health(),
        "backup": backup_mod.status(),
        "database": database_status(),
        "rate_limits": rate_limit_counts(),
        "active_job": jobs.active_job(),
        "recent_jobs": jobs.recent_jobs(limit=5),
        "failed_items": failed_items(),
    }
