"""Background scan jobs: one SQLite queue, one worker thread.

「刷新所有價格」ran inline in the POST handler. Each tracked route costs one
Google Flights round-trip, so a dozen routes held the browser (and any reverse
proxy) for a minute or more, and there was nothing stopping you from firing a
second refresh on top of the first — doubling request volume against the one
endpoint that rate-limits hardest.

Redis and Celery would be absurd for a single-user tool, but "run it in the
request" is not the only alternative. A `scan_jobs` table plus one daemon
thread gives everything that actually matters here:

  * the POST returns a job id immediately
  * progress (done / failed / current route) is queryable
  * a duplicate refresh returns the *running* job instead of starting another
  * cancellation is cooperative and takes effect between routes
  * a crash mid-scan leaves a visible `running` row, reconciled on next boot,
    instead of the work silently vanishing
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

try:
    from . import scan_ops, usage
    from .database import ScanJob, TrackedFlight, get_session
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import scan_ops
    import usage
    from database import ScanJob, TrackedFlight, get_session

ACTIVE_STATUSES = ("queued", "running")
TERMINAL_STATUSES = ("done", "failed", "cancelled")
SUPPORTED_KINDS = (
    "refresh_all",
    "refresh_flight",
    "refresh_board",
    "retry_failed",
    "refresh_stays",
    "guardian_check",
    "flight_status_check",
)

# Pause between routes. Sequential + spaced is deliberate: the bottleneck is
# Google's rate limiter, not our CPU, and a personal install refreshing a dozen
# routes gains nothing from parallelism except a faster path to a 429.
ROUTE_PAUSE_SECONDS = 2.0

# A `running` row older than this with no live worker is treated as abandoned
# (process killed mid-scan) and marked failed at startup.
STALE_RUNNING_AFTER = timedelta(hours=2)

# Tests drive run_job() directly and must not race a live worker for the same
# queued row. Production leaves this on; api.py starts the worker explicitly.
AUTOSTART_WORKER = True

_worker: threading.Thread | None = None
_worker_lock = threading.Lock()
_wake = threading.Event()
_stop = threading.Event()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value):
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def serialize(job: ScanJob) -> dict:
    def iso(v):
        v = _aware(v)
        return v.isoformat() if v else None

    total = job.total or 0
    done = job.done or 0
    failed = job.failed or 0
    skipped = job.skipped or 0
    processed = done + failed + skipped
    started = _aware(job.started_at)
    finished = _aware(job.finished_at)
    elapsed = None
    if started:
        elapsed = int(((finished or _now()) - started).total_seconds())
    return {
        "id": job.id,
        "kind": job.kind,
        "status": job.status,
        "params": json.loads(job.params_json) if job.params_json else {},
        "total": total,
        "done": done,
        "failed": failed,
        "skipped": skipped,
        "processed": processed,
        "percent": round(processed / total * 100) if total else 0,
        "current": job.current,
        "cancel_requested": bool(job.cancel_requested),
        "error": job.error,
        "errors": json.loads(job.errors_json) if job.errors_json else [],
        "created_at": iso(job.created_at),
        "started_at": iso(job.started_at),
        "finished_at": iso(job.finished_at),
        "elapsed_seconds": elapsed,
        "active": job.status in ACTIVE_STATUSES,
    }


# ---------- queue API ----------

def active_job(kind: str | None = None) -> dict | None:
    """The queued/running job, optionally filtered by kind.

    Only ever one runs at a time (single worker), so this doubles as the
    duplicate check: enqueue consults it before creating anything.
    """
    with get_session() as session:
        query = session.query(ScanJob).filter(ScanJob.status.in_(ACTIVE_STATUSES))
        if kind:
            query = query.filter(ScanJob.kind == kind)
        job = query.order_by(ScanJob.created_at.asc()).first()
        return serialize(job) if job else None


def get_job(job_id: str) -> dict | None:
    with get_session() as session:
        job = session.get(ScanJob, job_id)
        return serialize(job) if job else None


def recent_jobs(limit: int = 10) -> list[dict]:
    with get_session() as session:
        rows = (
            session.query(ScanJob)
            .order_by(ScanJob.created_at.desc())
            .limit(max(1, min(limit, 50)))
            .all()
        )
        return [serialize(row) for row in rows]


def enqueue(kind: str, params: dict | None = None) -> tuple[dict, bool]:
    """Queue a job. Returns (job, created).

    `created=False` means an equivalent job was already in flight and *that*
    one is returned — pressing 刷新 twice must not double the request rate.
    """
    existing = active_job()
    if existing:
        return existing, False

    job_id = f"{kind}-{uuid.uuid4().hex[:10]}"
    with get_session() as session:
        job = ScanJob(
            id=job_id,
            kind=kind,
            status="queued",
            params_json=json.dumps(params or {}, ensure_ascii=False),
            created_at=_now(),
        )
        session.add(job)
        session.commit()
        payload = serialize(job)
    if AUTOSTART_WORKER:
        ensure_worker()
        _wake.set()
    return payload, True


def request_cancel(job_id: str) -> dict | None:
    """Ask a job to stop. The worker notices between routes, not mid-request."""
    with get_session() as session:
        job = session.get(ScanJob, job_id)
        if not job:
            return None
        if job.status == "queued":
            job.status = "cancelled"
            job.finished_at = _now()
            job.current = None
        elif job.status == "running":
            job.cancel_requested = 1
        session.commit()
        return serialize(job)


def reconcile_stale_jobs() -> int:
    """Mark abandoned `running` rows as failed. Called once at startup.

    Without this a process killed mid-scan leaves a row that blocks every
    future refresh as a "duplicate" forever.
    """
    cutoff = _now() - STALE_RUNNING_AFTER
    changed = 0
    with get_session() as session:
        rows = session.query(ScanJob).filter(ScanJob.status.in_(ACTIVE_STATUSES)).all()
        for job in rows:
            started = _aware(job.started_at) or _aware(job.created_at)
            if job.status == "running" or (started and started < cutoff):
                job.status = "failed"
                job.error = "程序在掃描途中結束（重啟後標記為失敗）"
                job.finished_at = _now()
                job.current = None
                changed += 1
        if changed:
            session.commit()
    return changed


# ---------- worker ----------

def _flight_ids_for(kind: str, params: dict) -> list[str]:
    """Which routes this job covers. Scan-owned '-OW' rows are never included.

    Those thousands of rows belong to the nightly full-year scan; refreshing
    them from a UI button would multiply request volume ~17x, which is what
    drove the 429s that made this whole subsystem necessary.
    """
    with get_session() as session:
        query = session.query(TrackedFlight.id).filter(~TrackedFlight.id.like("%-OW"))
        if kind == "refresh_flight" and params.get("flight_id"):
            query = query.filter(TrackedFlight.id == params["flight_id"])
        elif kind == "refresh_board" and params.get("board"):
            query = query.filter(TrackedFlight.board == params["board"])
        elif kind == "retry_failed" and params.get("flight_ids"):
            query = query.filter(TrackedFlight.id.in_(params["flight_ids"]))
        return [row[0] for row in query.order_by(TrackedFlight.added_at.desc()).all()]


def _update(job_id: str, **fields):
    with get_session() as session:
        job = session.get(ScanJob, job_id)
        if not job:
            return None
        for key, value in fields.items():
            setattr(job, key, value)
        session.commit()
        return serialize(job)


def _cancel_requested(job_id: str) -> bool:
    with get_session() as session:
        job = session.get(ScanJob, job_id)
        return bool(job and job.cancel_requested)


def run_job(job_id: str, sleep=time.sleep) -> dict | None:
    """Execute one job to completion. Public so tests can drive it directly."""
    with get_session() as session:
        job = session.get(ScanJob, job_id)
        if not job or job.status != "queued":
            return serialize(job) if job else None
        params = json.loads(job.params_json) if job.params_json else {}
        kind = job.kind

    if kind == "refresh_stays":
        return _run_stay_job(job_id, params, sleep)
    if kind == "guardian_check":
        return _run_guardian_job(job_id, params)
    if kind == "flight_status_check":
        return _run_flight_status_job(job_id, params)

    flight_ids = _flight_ids_for(kind, params)
    _update(job_id, status="running", started_at=_now(), total=len(flight_ids),
            done=0, failed=0, skipped=0, errors_json="[]")

    errors: list[dict] = []
    done = failed = skipped = 0
    source = "manual_refresh"

    for index, flight_id in enumerate(flight_ids):
        if _cancel_requested(job_id):
            _update(job_id, status="cancelled", finished_at=_now(), current=None,
                    errors_json=json.dumps(errors, ensure_ascii=False))
            return get_job(job_id)

        # `sleep` is threaded all the way down: refresh_flight's own retry
        # backoff can be 15s, and a job that ignores the injected sleep is both
        # untestable and unable to react to a cancel while it waits.
        outcome = scan_ops.refresh_flight(flight_id, source=source, sleep=sleep)
        _update(job_id, current=outcome.route)
        if outcome.ok:
            done += 1
        elif outcome.category in (scan_ops.source_health.NO_FLIGHTS,
                                  scan_ops.source_health.NOT_ON_SALE):
            # Not a failure of ours: the route simply has nothing to sell yet.
            skipped += 1
            errors.append({
                "flight_id": flight_id, "route": outcome.route,
                "category": outcome.category,
                "category_label": scan_ops.source_health.label(outcome.category),
                "message": outcome.message, "retryable": False,
            })
        else:
            failed += 1
            errors.append({
                "flight_id": flight_id, "route": outcome.route,
                "category": outcome.category,
                "category_label": scan_ops.source_health.label(outcome.category),
                "message": outcome.message, "retryable": True,
                "last_known": outcome.last_known,
            })
        _update(job_id, done=done, failed=failed, skipped=skipped,
                errors_json=json.dumps(errors, ensure_ascii=False))

        if index < len(flight_ids) - 1 and not _cancel_requested(job_id):
            sleep(ROUTE_PAUSE_SECONDS)

    status = "done" if failed == 0 else "failed" if done == 0 else "done"
    _update(job_id, status=status, finished_at=_now(), current=None,
            errors_json=json.dumps(errors, ensure_ascii=False))
    return get_job(job_id)


def _run_guardian_job(job_id: str, params: dict) -> dict | None:
    """Run proactive rain-backup & stay-rebook guardian checks in the job worker."""
    try:
        from . import guardian
    except ImportError:
        import guardian  # type: ignore

    _update(job_id, status="running", started_at=_now(), total=1,
            done=0, failed=0, skipped=0, errors_json="[]", current="出遊護航檢查")
    try:
        trip_id = params.get("trip_id")
        if trip_id:
            res = guardian.check_trip(
                str(trip_id), notify_user=bool(params.get("notify_user", False)),
            )
            if res.get("error"):
                _update(job_id, status="failed", failed=1, error=res["error"],
                        finished_at=_now(), current=None)
                return get_job(job_id)
        else:
            guardian.run_checks(
                within_days=int(params.get("within_days") or 16),
                notify_user=bool(params.get("notify_user", True)),
            )
        _update(job_id, status="done", done=1, finished_at=_now(), current=None)
    except Exception as exc:  # noqa: BLE001
        _update(job_id, status="failed", failed=1, error=str(exc),
                finished_at=_now(), current=None)
    return get_job(job_id)


def _run_flight_status_job(job_id: str, params: dict) -> dict | None:
    """Run AeroDataBox / FlightAware live flight status checks in the job worker."""
    try:
        from . import flight_status
    except ImportError:
        import flight_status  # type: ignore

    _update(job_id, status="running", started_at=_now(), total=1,
            done=0, failed=0, skipped=0, errors_json="[]", current="即時航班動態檢查")
    try:
        trip_id = params.get("trip_id")
        fn = params.get("flight_number")
        fdate = params.get("flight_date")
        if trip_id:
            res = flight_status.check_trip(
                str(trip_id),
                flight_number=fn,
                flight_date=fdate,
                force=bool(params.get("force", False)),
                notify_user=bool(params.get("notify_user", True)),
            )
            if res.get("error"):
                _update(job_id, status="failed", failed=1, error=res["error"],
                        finished_at=_now(), current=None)
                return get_job(job_id)
        elif fn and fdate:
            flight_status.get_status(
                str(fn), str(fdate),
                force=bool(params.get("force", False)),
                notify_user=bool(params.get("notify_user", True)),
            )
        else:
            with usage.attribute("daily_check"):
                flight_status.check_upcoming(
                    within_hours=int(params.get("within_hours") or 24),
                )
        _update(job_id, status="done", done=1, finished_at=_now(), current=None)
    except Exception as exc:  # noqa: BLE001
        _update(job_id, status="failed", failed=1, error=str(exc),
                finished_at=_now(), current=None)
    return get_job(job_id)



def _run_stay_job(job_id: str, params: dict, sleep=time.sleep) -> dict | None:
    """Stay refresh, running through the same queue as flight refreshes.

    Reusing this table rather than building a second queue is the whole point:
    duplicate protection, cooperative cancel, progress polling and the
    restart-reconciliation of abandoned `running` rows all already exist and
    all apply unchanged. A parallel stay queue would have to re-earn each of
    them, and would drift on the first one somebody forgot.

    Imported lazily so a misconfigured stay provider cannot stop flight jobs
    from running — the two features share a worker, not a fate.
    """
    try:
        from .stays import scan as stay_scan
    except ImportError:
        from stays import scan as stay_scan  # type: ignore

    # 兩種來源共用這個 worker，但在花費頁上不該混為一談：「填滿螢幕上這幾格」
    # 是使用者按的，夜間掃描是它自己跑的。同樣是查 SerpApi，歸戶不同。
    if params.get("cells"):
        # An explicit "fill what is on screen" request. Bounded by the caller
        # and by MAX_FILL_CELLS; it does not consult the nightly plan.
        queue = stay_scan.cells_from_specs(params["cells"])[:stay_scan.MAX_FILL_CELLS]
        planned = {"queue": queue, "skipped_for_budget": [], "budget": len(queue)}
        actor = "stay_search"
    else:
        planned = stay_scan.plan(budget=params.get("budget"))
        queue = planned["queue"]
        actor = "stay_scan"
    _update(job_id, status="running", started_at=_now(), total=len(queue),
            done=0, failed=0, skipped=0, errors_json="[]")

    errors: list[dict] = []
    done = failed = skipped = 0

    # Budget truncation is recorded as a visible row, not dropped. A short run
    # that just shows less data is indistinguishable from a dead source, which
    # is the confusion source_health exists to end.
    for label in planned["skipped_for_budget"]:
        errors.append({"flight_id": None, "route": label.label(),
                       "category": "budget", "category_label": "超出今日預算",
                       "message": f"今日預算 {planned['budget']} 已用完", "retryable": True})

    for index, cell in enumerate(queue):
        if _cancel_requested(job_id):
            _update(job_id, status="cancelled", finished_at=_now(), current=None,
                    errors_json=json.dumps(errors, ensure_ascii=False))
            return get_job(job_id)

        _update(job_id, current=cell.label())
        with usage.attribute(actor, cell.city_code):
            outcome = stay_scan.refresh_cell(cell)
        if outcome["ok"]:
            done += 1
        elif outcome["category"] in ("no_flights", "not_on_sale"):
            skipped += 1
            errors.append({"flight_id": None, "route": outcome["cell"],
                           "category": outcome["category"],
                           "category_label": "查無房價",
                           "message": outcome["message"], "retryable": False})
        else:
            failed += 1
            errors.append({"flight_id": None, "route": outcome["cell"],
                           "category": outcome["category"],
                           "category_label": outcome["category"],
                           "message": outcome["message"], "retryable": True})
        _update(job_id, done=done, failed=failed, skipped=skipped,
                errors_json=json.dumps(errors, ensure_ascii=False))
        if index < len(queue) - 1 and not _cancel_requested(job_id):
            sleep(ROUTE_PAUSE_SECONDS)

    status = "done" if failed == 0 else "failed" if done == 0 else "done"
    _update(job_id, status=status, finished_at=_now(), current=None,
            errors_json=json.dumps(errors, ensure_ascii=False))
    return get_job(job_id)


def _next_queued() -> str | None:
    with get_session() as session:
        job = (
            session.query(ScanJob)
            .filter(ScanJob.status == "queued")
            .order_by(ScanJob.created_at.asc())
            .first()
        )
        return job.id if job else None


def _worker_loop():
    """Drain the queue until stopped.

    Every failure mode is caught, including the queue poll itself: an
    unhandled exception here does not crash loudly, it silently ends the only
    thread that runs scans, and 刷新 then appears to work while nothing ever
    happens. A transient 'database is locked' must cost a retry, not the
    feature.
    """
    while not _stop.is_set():
        job_id = None
        try:
            job_id = _next_queued()
            if job_id is None:
                _wake.wait(timeout=5)
                _wake.clear()
                continue
            run_job(job_id)
        except Exception as exc:
            if job_id:
                try:
                    _update(job_id, status="failed", error=str(exc),
                            finished_at=_now(), current=None)
                except Exception:
                    pass  # the DB is what failed; recording the failure would too
            # Back off briefly so a persistent fault does not spin the CPU.
            _stop.wait(timeout=2.0)


def ensure_worker():
    """Start the single worker thread if it isn't running. Idempotent."""
    global _worker
    with _worker_lock:
        if _worker is not None and _worker.is_alive():
            return _worker
        _stop.clear()
        _worker = threading.Thread(target=_worker_loop, name="flightclaw-jobs", daemon=True)
        _worker.start()
        return _worker


def stop_worker(timeout: float = 5.0):
    _stop.set()
    _wake.set()
    with _worker_lock:
        if _worker is not None:
            _worker.join(timeout=timeout)
