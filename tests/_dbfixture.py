"""Shared temp-database harness for the tests added with the reliability work.

Every module here needs the same thing: a real SQLite file (WAL, migrations
applied, airports seeded) that is thrown away afterwards. The existing tests
each rolled their own copy of this; centralising it means a new table or PRAGMA
only has to be taught to one place.

Isolation deliberately happens in setUpClass rather than at import: pytest runs
every test file in one process, and rebinding database.engine at import time
leaves earlier-imported modules pointing at a database that no longer exists.
"""

import importlib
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
import env_config  # noqa: E402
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

_SCRUBBED_ENV_KEYS = (
    "COMPOSIO_API_KEY",
    "SERPAPI_API_KEY",
    "OPENAI_API_KEY",
    "AMADEUS_CLIENT_ID",
    "AMADEUS_CLIENT_SECRET",
    "TRAVELPAYOUTS_TOKEN",
    "TAVILY_API_KEY",
    "BRAVE_API_KEY",
    "FIRECRAWL_API_KEY",
    "AERODATABOX_API_KEY",
    "FLIGHTAWARE_API_KEY",
    "TELEGRAM_TOKEN",
    "ADMIN_ID",
    "GOOGLE_MAPS_EMBED_KEY",
)


class TempDatabase:
    """Swap database.engine onto a throwaway file for the life of a test class."""

    def __init__(self, prefix="flightclaw-test-"):
        self.prefix = prefix
        self._saved = None
        self._saved_env = None
        self._tmp = None

    def start(self):
        # 測試絕不打付費 API。先呼叫所有可能模組別名的 load_env() 讓 .env 只載入一次，
        # 再快照並清除所有付費外部金鑰與釘死 test mode / maps=0，避免後續 env_str()
        # 首次觸發 load_env() 又把 .env 裡的真實金鑰塞回來。
        for mod_name in ("env_config", "scripts.env_config", "flightclaw.scripts.env_config"):
            try:
                mod = sys.modules.get(mod_name) or importlib.import_module(mod_name)
                mod.load_env()
            except ImportError:
                pass
        keys_to_snapshot = ("FLIGHTCLAW_TEST_MODE", "FLIGHTCLAW_MAPS_ENABLED", *_SCRUBBED_ENV_KEYS)
        self._saved_env = {k: os.environ.get(k, _UNSET) for k in keys_to_snapshot}
        os.environ["FLIGHTCLAW_TEST_MODE"] = "1"
        os.environ["FLIGHTCLAW_MAPS_ENABLED"] = "0"
        for k in _SCRUBBED_ENV_KEYS:
            os.environ.pop(k, None)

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
        if self._saved_env is not None:
            for k, old in self._saved_env.items():
                if old is _UNSET:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = old
            self._saved_env = None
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
