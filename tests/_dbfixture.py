"""Shared temp-database harness for the tests added with the reliability work.

Every module here needs the same thing: a real SQLite file (WAL, migrations
applied, airports seeded) that is thrown away afterwards. The existing tests
each rolled their own copy of this; centralising it means a new table or PRAGMA
only has to be taught to one place.

Isolation deliberately happens in setUpClass rather than at import: pytest runs
every test file in one process, and rebinding database.engine at import time
leaves earlier-imported modules pointing at a database that no longer exists.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

from sqlalchemy import create_engine, event

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT / "flightclaw", ROOT / "flightclaw" / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import database  # noqa: E402
import scan_ops  # noqa: E402

# 這兩個模組只是為了**把它們的表註冊進 Base.metadata**：`init_db()` 建的是
# 「目前已經 import 進來的模型」，而正式環境一定會走到 api.py 把全部載齊。
# 少了它們，測試用的 DB 缺 trips／itinerary 那幾張表，而缺的那張只在某個測試
# 剛好走到那條路徑時才炸 —— 例如 `trips.delete()` 會順手清掉當地行程
# （itinerary.purge），它是延後 import 的，所以在 create_all 之後才註冊，
# 於是那張表永遠不存在。這種缺陷長得像「那個測試壞了」，不像「fixture 少建表」。
import itinerary_models  # noqa: E402,F401
import trip_models  # noqa: E402,F401

_UNSET = object()


class TempDatabase:
    """Swap database.engine onto a throwaway file for the life of a test class."""

    def __init__(self, prefix="flightclaw-test-"):
        self.prefix = prefix
        self._saved = None
        self._saved_maps = None
        self._tmp = None

    def start(self):
        # 測試絕不打付費 API。`.env` 會被 env_config 自動載入，所以只要開發機上
        # 有 COMPOSIO_API_KEY，排程器就會在測試裡送出真的計費請求 —— 一次跑完
        # 整個 suite 就是一張帳單，而且沒有人會發現，因為測試還是綠的。
        # 用得起 TempDatabase 就代表這是測試環境，這裡把地圖釘死關閉。
        self._saved_maps = os.environ.get("FLIGHTCLAW_MAPS_ENABLED")
        os.environ["FLIGHTCLAW_MAPS_ENABLED"] = "0"
        self._saved = (database.engine, database.DATA_DIR, database.DB_PATH)
        self._tmp = tempfile.mkdtemp(prefix=self.prefix)
        database.DATA_DIR = self._tmp
        database.DB_PATH = os.path.join(self._tmp, "flights.db")
        database.engine = create_engine(
            f"sqlite:///{database.DB_PATH}",
            connect_args={"check_same_thread": False, "timeout": 30},
        )
        event.listen(
            database.engine, "connect",
            lambda conn, _rec: conn.execute("PRAGMA journal_mode=WAL"),
        )
        database.init_db()
        return self._tmp

    def stop(self):
        database.engine.dispose()
        database.engine, database.DATA_DIR, database.DB_PATH = self._saved
        if self._saved_maps is None:
            os.environ.pop("FLIGHTCLAW_MAPS_ENABLED", None)
        else:
            os.environ["FLIGHTCLAW_MAPS_ENABLED"] = self._saved_maps
        shutil.rmtree(self._tmp, ignore_errors=True)


def make_flight(flight_id, origin="TPE", destination="NRT", date="2027-01-15",
                return_date=None, target_price=None, board="全年", currency="TWD"):
    from datetime import datetime, timezone

    return database.TrackedFlight(
        id=flight_id, origin=origin, destination=destination, date=date,
        return_date=return_date, cabin="ECONOMY", stops="ANY",
        target_price=target_price, currency=currency, board=board,
        added_at=datetime.now(timezone.utc),
    )


def add_price(session, flight_id, price, when, currency="TWD", source="scan",
              price_twd=None, fx_rate=1.0, fx_source="identity", booking_url=_UNSET):
    """Write one observation the way the app writes it, links included.

    A placeholder URL here would let a broken link ship: the tests that check
    what a person actually clicks would be asserting against the fixture rather
    than against the code. Pass booking_url=None to simulate a legacy row.
    """
    if booking_url is _UNSET:
        flight = session.get(database.TrackedFlight, flight_id)
        booking_url = scan_ops.search_results_url(
            flight.origin, flight.destination, flight.date, flight.return_date, currency,
        ) if flight else None
    session.add(database.PriceHistory(
        flight_id=flight_id, timestamp=when, best_price=price, airline="CI",
        booking_url=booking_url,
        currency=currency, price_twd=price_twd if price_twd is not None else price,
        fx_rate=fx_rate, fx_source=fx_source, source=source,
    ))
