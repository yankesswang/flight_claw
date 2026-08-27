"""Daily SQLite backup with grandfather-father-son retention, plus export.

SQLite is the right call for one person, but "the data lives in one file and
nothing copies it" is not a storage strategy — it is a single `rm` away from
losing years of price history that cannot be re-fetched, because Google will
not tell you what a fare was last March.

Three things matter here and each one is a bug if skipped:

  * **Checkpoint first.** In WAL mode the newest writes live in `flights.db-wal`,
    not in `flights.db`. Copying only the main file yields a backup missing the
    most recent data — precisely the data you would most want back.
  * **Use SQLite\'s own backup API**, not `cp`. A file copy taken while a scan
    is mid-transaction can be torn; `sqlite3.Connection.backup()` is consistent
    against concurrent writers.
  * **Retention that keeps old shapes.** 7 daily / 4 weekly / 12 monthly means a
    mistake noticed in November can still be undone from a snapshot in March,
    without keeping 365 copies of a growing database.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import os
import shutil
import sqlite3
import tempfile
from datetime import datetime, timezone

# The module, not its attributes: database.engine / DB_PATH / DATA_DIR are
# rebindable (a test harness or a second instance points them elsewhere), and a
# `from database import engine` copy would keep this module writing — and
# pruning — against whichever database happened to be loaded first.
try:
    from . import database as db
    from .database import PriceHistory, TrackedFlight, get_session
    from .scripts.env_config import env_int, env_str
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import database as db
    from database import PriceHistory, TrackedFlight, get_session
    from env_config import env_int, env_str

_BACKUP_SUBDIR = "backups"
PREFIX = "flights-"
# Snapshots are gzipped: the live DB is ~240MB and mostly price_history,
# which compresses roughly 6:1. Uncompressed, a full 23-snapshot retention
# set would be 5.5GB of a laptop's disk for one hobby app.
SUFFIX = ".db.gz"
STAMP_FORMAT = "%Y%m%d-%H%M%S"

KEEP_DAILY = 7
KEEP_WEEKLY = 4
KEEP_MONTHLY = 12


def backup_dir() -> str:
    """Where snapshots go. `FLIGHTCLAW_BACKUP_DIR` moves them off this disk."""
    configured = env_str("FLIGHTCLAW_BACKUP_DIR")
    if configured:
        return os.path.expanduser(configured)
    return os.path.join(db.DATA_DIR, _BACKUP_SUBDIR)


def _stamp_of(path: str) -> datetime | None:
    name = os.path.basename(path)
    if not name.startswith(PREFIX) or not name.endswith(SUFFIX):
        return None
    try:
        return datetime.strptime(name[len(PREFIX):-len(SUFFIX)], STAMP_FORMAT)
    except ValueError:
        return None


def checkpoint() -> dict:
    """Fold the WAL back into the main database file before copying it."""
    with db.engine.begin() as conn:
        raw = conn.connection.driver_connection
        row = raw.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    # (busy, log_pages, checkpointed_pages) — busy=1 means a reader held it up
    # and some frames stayed in the WAL. The backup API below is still
    # consistent in that case; the checkpoint is an optimisation, not the
    # correctness mechanism.
    return {"busy": row[0], "wal_pages": row[1], "checkpointed": row[2]} if row else {}


def create_backup(now: datetime | None = None) -> dict:
    """Take one consistent snapshot. Returns its metadata."""
    now = now or datetime.now()
    target_dir = backup_dir()
    os.makedirs(target_dir, exist_ok=True)
    checkpoint_info = checkpoint()

    path = os.path.join(target_dir, f"{PREFIX}{now.strftime(STAMP_FORMAT)}{SUFFIX}")
    # Two steps because sqlite3.backup() needs a real database file to write
    # into: snapshot to a temp file in the same directory (so the later move
    # never crosses filesystems), then compress it into place.
    handle, temp_path = tempfile.mkstemp(suffix=".db", dir=target_dir)
    os.close(handle)
    try:
        source = sqlite3.connect(db.DB_PATH)
        try:
            dest = sqlite3.connect(temp_path)
            try:
                source.backup(dest)
            finally:
                dest.close()
        finally:
            source.close()
        raw_bytes = os.path.getsize(temp_path)
        with open(temp_path, "rb") as fin, gzip.open(path, "wb", compresslevel=6) as fout:
            shutil.copyfileobj(fin, fout, length=1024 * 1024)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)

    size = os.path.getsize(path)
    return {
        "path": path,
        "name": os.path.basename(path),
        "size_bytes": size,
        "raw_bytes": raw_bytes,
        "compression_ratio": round(raw_bytes / size, 1) if size else None,
        "created_at": now.astimezone().isoformat(),
        "checkpoint": checkpoint_info,
    }


def list_backups() -> list[dict]:
    """Newest first."""
    target_dir = backup_dir()
    if not os.path.isdir(target_dir):
        return []
    out = []
    for name in os.listdir(target_dir):
        path = os.path.join(target_dir, name)
        stamp = _stamp_of(path)
        if stamp is None or not os.path.isfile(path):
            continue
        out.append({
            "name": name,
            "path": path,
            "size_bytes": os.path.getsize(path),
            "created_at": stamp.astimezone().isoformat(),
            "stamp": stamp,
        })
    out.sort(key=lambda item: item["stamp"], reverse=True)
    for item in out:
        item.pop("stamp")
    return out


def _keepers(stamps: list[datetime]) -> set[datetime]:
    """Which snapshots survive: newest N days, then one per week, one per month.

    Bucketing by (iso week) and (year, month) and keeping the newest in each
    means retention degrades gracefully — miss a few nights and you still keep
    one snapshot per week rather than losing that week entirely.
    """
    keep: set[datetime] = set()
    ordered = sorted(stamps, reverse=True)
    keep.update(ordered[:KEEP_DAILY])

    seen_weeks: set[tuple] = set()
    for stamp in ordered:
        key = stamp.isocalendar()[:2]
        if key not in seen_weeks:
            seen_weeks.add(key)
            if len(seen_weeks) <= KEEP_WEEKLY:
                keep.add(stamp)

    seen_months: set[tuple] = set()
    for stamp in ordered:
        key = (stamp.year, stamp.month)
        if key not in seen_months:
            seen_months.add(key)
            if len(seen_months) <= KEEP_MONTHLY:
                keep.add(stamp)
    return keep


def prune(dry_run: bool = False) -> dict:
    """Apply retention. Returns what was kept and what was removed."""
    target_dir = backup_dir()
    if not os.path.isdir(target_dir):
        return {"kept": [], "removed": []}
    entries = []
    for name in os.listdir(target_dir):
        path = os.path.join(target_dir, name)
        stamp = _stamp_of(path)
        if stamp is not None and os.path.isfile(path):
            entries.append((stamp, path))
    keep = _keepers([stamp for stamp, _ in entries])
    removed, kept = [], []
    for stamp, path in entries:
        if stamp in keep:
            kept.append(os.path.basename(path))
            continue
        removed.append(os.path.basename(path))
        if not dry_run:
            try:
                os.remove(path)
            except OSError:
                pass
    return {"kept": sorted(kept, reverse=True), "removed": sorted(removed, reverse=True)}


def run_daily(now: datetime | None = None) -> dict:
    """Backup, then apply retention. Invoked by the nightly scheduler.

    History thinning runs *before* the snapshot when it is enabled, so the
    snapshot reflects the state you would restore to rather than carrying rows
    the next boot deletes anyway.
    """
    thinned = prune_price_history()
    created = create_backup(now=now)
    pruned = prune()
    return {
        "created": created,
        "pruned": pruned,
        "retained": len(pruned["kept"]),
        "history_thinned": thinned,
    }


def status() -> dict:
    """Backup health for the status page: is there a recent, non-empty snapshot?"""
    backups = list_backups()
    latest = backups[0] if backups else None
    age_hours = None
    if latest:
        created = datetime.fromisoformat(latest["created_at"])
        age_hours = round((datetime.now().astimezone() - created).total_seconds() / 3600, 1)
    return {
        "directory": backup_dir(),
        "count": len(backups),
        "latest": latest,
        "age_hours": age_hours,
        # A backup older than ~36h means the nightly job has missed a run.
        "healthy": bool(latest and age_hours is not None and age_hours <= 36),
        "total_bytes": sum(item["size_bytes"] for item in backups),
        "retention": {"daily": KEEP_DAILY, "weekly": KEEP_WEEKLY, "monthly": KEEP_MONTHLY},
    }


# ---------- export ----------

def export_rows() -> list[dict]:
    """Flat tracked-route + price-history rows, one per observation."""
    with get_session() as session:
        flights = {f.id: f for f in session.query(TrackedFlight).all()}
        history = (
            session.query(PriceHistory)
            .order_by(PriceHistory.flight_id, PriceHistory.timestamp)
            .all()
        )
        rows = []
        for entry in history:
            flight = flights.get(entry.flight_id)
            if flight is None:
                continue
            rows.append({
                "flight_id": entry.flight_id,
                "origin": flight.origin,
                "destination": flight.destination,
                "depart_date": flight.date,
                "return_date": flight.return_date,
                "board": flight.board,
                "cabin": flight.cabin,
                "target_price": flight.target_price,
                "observed_at": entry.timestamp.isoformat() if entry.timestamp else None,
                "price": entry.best_price,
                "currency": entry.currency,
                "price_twd": entry.price_twd,
                "fx_rate": entry.fx_rate,
                "fx_source": entry.fx_source,
                "source": entry.source,
                "airline": entry.airline,
                "booking_url": entry.booking_url,
            })
        return rows


def export_csv() -> str:
    rows = export_rows()
    fields = list(rows[0].keys()) if rows else [
        "flight_id", "origin", "destination", "depart_date", "return_date",
        "board", "cabin", "target_price", "observed_at", "price", "currency",
        "price_twd", "fx_rate", "fx_source", "source", "airline", "booking_url",
    ]
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields)
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


def export_json() -> str:
    return json.dumps(
        {
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "rows": export_rows(),
        },
        ensure_ascii=False,
        indent=2,
    )


def prune_price_history(keep_days: int | None = None) -> dict:
    """Thin out old observations, keeping one per route per day.

    Price history is the only table that grows without bound (a year-long scan
    writes tens of thousands of rows a month). Intraday granularity is useful
    for a week and useless for a year, so beyond the window we keep the day's
    cheapest observation per route — which is the figure every chart and every
    「歷史最低」 calculation actually reads — and drop the rest.
    """
    # Off unless asked for: deleting observations is irreversible and this is
    # the one table Google will never re-serve. Set FLIGHTCLAW_HISTORY_KEEP_DAYS
    # when the file size starts to matter.
    keep_days = keep_days if keep_days is not None else env_int("FLIGHTCLAW_HISTORY_KEEP_DAYS", 0)
    if keep_days <= 0:
        return {"deleted": 0, "keep_days": keep_days}
    with db.engine.begin() as conn:
        raw = conn.connection.driver_connection
        cutoff = f"-{int(keep_days)} days"
        before = raw.execute("SELECT COUNT(*) FROM price_history").fetchone()[0]
        raw.execute(
            """
            DELETE FROM price_history
             WHERE timestamp < datetime('now', ?)
               AND id NOT IN (
                   SELECT id FROM (
                       SELECT id,
                              ROW_NUMBER() OVER (
                                  PARTITION BY flight_id, date(timestamp)
                                  ORDER BY best_price ASC, timestamp ASC
                              ) AS rn
                         FROM price_history
                        WHERE timestamp < datetime('now', ?)
                   ) WHERE rn = 1
               )
            """,
            (cutoff, cutoff),
        )
        after = raw.execute("SELECT COUNT(*) FROM price_history").fetchone()[0]
    return {"deleted": before - after, "remaining": after, "keep_days": keep_days}


RESTORE_INSTRUCTIONS = """\
還原步驟（約 30 秒，不需要任何工具）：

1. 停掉服務，確認沒有掃描在跑：
   launchctl unload ~/Library/LaunchAgents/com.flightclaw.*.plist
   pkill -f 'api.py' ; pkill -f scan_fullyear.py

2. 把現在這份先留著（還原失敗時還回得去）：
   mv flightclaw/data/flights.db flightclaw/data/flights.db.before-restore

3. WAL 與 shm 檔屬於舊資料庫，一併移走，否則 SQLite 會拿舊的 WAL 套到新檔上：
   rm -f flightclaw/data/flights.db-wal flightclaw/data/flights.db-shm

4. 解壓縮要還原的快照（快照是 gzip 的）：
   gunzip -c flightclaw/data/backups/flights-YYYYMMDD-HHMMSS.db.gz > flightclaw/data/flights.db

5. 啟動服務。schema migration 會自動補上快照缺少的欄位：
   ./start.sh
"""
