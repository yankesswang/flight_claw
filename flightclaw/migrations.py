"""Versioned schema migrations for the SQLite database.

`init_db()` used to be a growing pile of `PRAGMA table_info` checks and
`ALTER TABLE`s that re-ran on every single process start — API server,每個
排程腳本、每次手動 CLI。That worked, but it had three problems worth fixing
before the schema grows any further:

  * 每次啟動都重跑一次全表 UPDATE（booking_url 回填掃過整張 price_history）
  * 沒有任何地方記錄「這個 DB 走到哪一版」，備份還原後無從判斷
  * 新增欄位得自己記得寫 PRAGMA 檢查，漏了就在別台機器炸掉

So: one `schema_version` table, one ordered list, each step runs exactly once
and is recorded. Every migration is *also* written to be idempotent, because
this file has to be able to adopt the databases that already exist — a DB from
before this module can be stamped by simply running everything from 001.

Adding a migration: append to `MIGRATIONS` with the next number. Never edit or
renumber a migration that has shipped; write a new one instead.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import text


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _columns(conn, table: str) -> set[str]:
    rows = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
    return {row[1] for row in rows}


def _table_exists(conn, table: str) -> bool:
    row = conn.execute(
        text("SELECT name FROM sqlite_master WHERE type='table' AND name=:t"),
        {"t": table},
    ).first()
    return row is not None


def _add_column(conn, table: str, column: str, ddl: str):
    """ALTER TABLE ... ADD COLUMN, skipped when the column is already there."""
    if not _table_exists(conn, table):
        return  # create_all() will build it with the column already present
    if column in _columns(conn, table):
        return
    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))


# ---------- individual migrations ----------

def _m001_baseline(conn):
    """No-op marker for databases created by `Base.metadata.create_all`.

    Tables themselves are still declared in SQLAlchemy models and created by
    create_all; migrations only carry the changes create_all cannot express
    (column adds on existing tables, data backfills, seeds).
    """


def _m002_price_history_booking_url(conn):
    _add_column(conn, "price_history", "booking_url", "TEXT")
    conn.execute(text(
        """
        UPDATE price_history
           SET booking_url = (
               SELECT 'https://www.google.com/travel/flights?hl=zh-TW&curr='
                      || COALESCE(NULLIF(UPPER(tf.currency), ''), 'TWD')
                      || '#flt=' || tf.origin || '.' || tf.destination || '.' || tf.date
                      || CASE WHEN tf.return_date IS NOT NULL AND tf.return_date != ''
                              THEN '*' || tf.destination || '.' || tf.origin || '.' || tf.return_date
                              ELSE '' END
                 FROM tracked_flights AS tf
                WHERE tf.id = price_history.flight_id
           )
         WHERE booking_url IS NULL OR booking_url = ''
        """
    ))


def _m003_chat_session(conn):
    if not _table_exists(conn, "chat_messages"):
        return
    _add_column(conn, "chat_messages", "session_id", "VARCHAR")
    conn.execute(text(
        "UPDATE chat_messages SET session_id = 'default' WHERE session_id IS NULL"
    ))


def _m004_tracked_flight_board(conn):
    _add_column(conn, "tracked_flights", "board", "VARCHAR DEFAULT '全年'")
    conn.execute(text(
        """
        UPDATE tracked_flights
           SET board = CASE
               WHEN date = '2026-12-19' AND return_date = '2027-01-03' THEN '聖殿節追蹤'
               WHEN return_date IS NOT NULL AND date BETWEEN '2027-01-01' AND '2027-02-28' THEN '過年'
               ELSE '全年'
           END
         WHERE board IS NULL OR board = ''
        """
    ))


def _m005_seed_scan_windows(conn):
    """Move the two hardcoded UI trend scopes into editable rows.

    Seeds only when the table is empty, so deleting 春節窗口 keeps it deleted.
    """
    if not _table_exists(conn, "scan_windows"):
        return
    if conn.execute(text("SELECT COUNT(*) FROM scan_windows")).scalar():
        return
    conn.execute(
        text(
            "INSERT INTO scan_windows"
            " (id, name, kind, start, \"end\", rolling_days, copy, sort_order, builtin, created_at)"
            " VALUES (:id, :name, :kind, :start, :end, :days, :copy, :sort, :builtin, :now)"
        ),
        [
            {
                "id": "lny", "name": "2027 春節窗口", "kind": "fixed",
                "start": "2027-01-29", "end": "2027-02-14", "days": None,
                "copy": "用日曆、趨勢圖與列表三種視角比較 1/29-2/14 可請假區間，"
                        "快速找出值得安排的低價出發日。",
                "sort": 10, "builtin": 0, "now": datetime.now(timezone.utc),
            },
            {
                "id": "year", "name": "未來一年", "kind": "rolling",
                "start": None, "end": None, "days": 365,
                "copy": "掃描未來一整年每一天的最低票價（Google 實際供給約 10 個月），"
                        "找出全年最值得出手的出發日與目的地。",
                "sort": 20, "builtin": 1, "now": datetime.now(timezone.utc),
            },
        ],
    )


def _m006_price_provenance(conn):
    """Record where each price came from, in what currency, at what FX rate.

    Before this, a row was just `best_price` in whatever currency the tracked
    flight happened to carry *now*, converted to TWD at *display* time with
    *today's* rate. A cached figure and a live one looked identical, and a
    six-month-old JPY fare was silently re-priced at today's rate.
    """
    _add_column(conn, "price_history", "currency", "VARCHAR")
    _add_column(conn, "price_history", "price_twd", "FLOAT")
    _add_column(conn, "price_history", "fx_rate", "FLOAT")
    _add_column(conn, "price_history", "fx_source", "VARCHAR")
    _add_column(conn, "price_history", "source", "VARCHAR")
    # Historical rows: currency comes from the parent flight, which is what the
    # display path assumed all along, so this only makes the assumption explicit.
    conn.execute(text(
        """
        UPDATE price_history
           SET currency = COALESCE(
                   (SELECT NULLIF(UPPER(tf.currency), '') FROM tracked_flights tf
                     WHERE tf.id = price_history.flight_id),
                   'TWD')
         WHERE currency IS NULL OR currency = ''
        """
    ))
    conn.execute(text(
        "UPDATE price_history SET source = 'legacy' WHERE source IS NULL OR source = ''"
    ))


def _m007_alert_rules_from_globals(conn):
    """Give every existing tracked route the previous global alert behaviour.

    The old rules lived as module constants in scripts/daily_check.py
    (_DROP_THRESHOLD_PCT = 8, BUY_NOW always fires, target always fires), so
    seeding those exact values keeps notifications identical until the user
    edits a route.
    """
    if not _table_exists(conn, "alert_rules") or not _table_exists(conn, "tracked_flights"):
        return
    conn.execute(text(
        """
        INSERT INTO alert_rules
            (flight_id, on_target, on_drop_pct, on_new_low, on_buy_now,
             max_per_day, paused, auto_archive, updated_at)
        SELECT tf.id, 1, 8.0, 0, 1, 1, 0, 1, :now
          FROM tracked_flights tf
         WHERE tf.id NOT LIKE '%-OW'
           AND NOT EXISTS (SELECT 1 FROM alert_rules ar WHERE ar.flight_id = tf.id)
        """
    ), {"now": datetime.now(timezone.utc)})


def _m008_price_history_indexes(conn):
    """Index the two lookups every page does: newest-per-flight and per-day.

    price_history is the biggest table by an order of magnitude (tens of
    thousands of rows) and both the tracked list and 今日機會 sort it by
    (flight_id, timestamp desc) on every request.
    """
    conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_price_history_flight_ts"
        " ON price_history (flight_id, timestamp DESC)"
    ))
    conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_price_history_ts ON price_history (timestamp)"
    ))


def _m009_import_alert_state(conn):
    """Carry data/alert_state.json into alert_log so suppression survives.

    Without this, the first run after the upgrade sees an empty log, decides
    every below-target route is news, and fires a digest of everything you were
    already told about last week.
    """
    import json
    import os

    if not _table_exists(conn, "alert_log"):
        return
    if conn.execute(text("SELECT COUNT(*) FROM alert_log")).scalar():
        return
    # Resolved from the database's own data directory rather than the source
    # tree, so an instance pointed at a different DATA_DIR reads its own state.
    try:
        from .database import DATA_DIR
    except ImportError:
        from database import DATA_DIR
    path = os.path.join(DATA_DIR, "alert_state.json")
    try:
        with open(path) as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        return
    if not isinstance(state, dict):
        return
    # Backdated a day on purpose. These rows exist to seed *suppression* state,
    # not to consume today's max_per_day quota — stamping them "now" would mute
    # every migrated route for the rest of the upgrade day.
    stamped = datetime.now(timezone.utc) - timedelta(days=1)
    rows = [
        {
            "flight_id": flight_id,
            "sent_at": stamped,
            "tier": int(entry.get("tier") or 0),
            "tag": "（升級前的提醒狀態）",
            "price": entry.get("price"),
        }
        for flight_id, entry in state.items()
        if isinstance(entry, dict)
    ]
    if not rows:
        return
    conn.execute(
        text("INSERT INTO alert_log (flight_id, sent_at, tier, tag, price, delivered)"
             " VALUES (:flight_id, :sent_at, :tier, :tag, :price, 1)"),
        rows,
    )



def _m010_city_layer(conn):
    """Give every airport a city, and every alert row a kind.

    seed_airports() is insert-only, so the 157 rows an existing database
    already has would never pick up city_code from the CSV — accommodation
    would silently find no city for any destination the user actually tracks.
    Backfilled from the CSV here, matched by code.
    """
    import csv
    import os

    _add_column(conn, "airports", "city_code", "VARCHAR")
    try:
        from .database import CITIES_CSV, AIRPORTS_CSV
    except ImportError:
        from database import CITIES_CSV, AIRPORTS_CSV

    # Cities first: airports.city_code points at them, and an existing DB has
    # no cities rows at all until create_all + seed_cities has run once.
    if os.path.exists(CITIES_CSV) and _table_exists(conn, "cities"):
        with open(CITIES_CSV, newline="") as handle:
            rows = list(csv.DictReader(handle))
        known = {c for (c,) in conn.execute(text("SELECT code FROM cities"))}
        pending = [r for r in rows if r["code"] not in known]
        if pending:
            conn.execute(
                text("INSERT INTO cities (code, name, name_en, country, region, lat, lon, tz)"
                     " VALUES (:code, :name, :name_en, :country, :region, :lat, :lon, :tz)"),
                [
                    {
                        "code": r["code"], "name": r["name"],
                        "name_en": r.get("name_en") or None,
                        "country": r.get("country") or None,
                        "region": r.get("region") or None,
                        "lat": float(r["lat"]) if r.get("lat") else None,
                        "lon": float(r["lon"]) if r.get("lon") else None,
                        "tz": r.get("tz") or None,
                    }
                    for r in pending
                ],
            )

    if os.path.exists(AIRPORTS_CSV):
        with open(AIRPORTS_CSV, newline="") as handle:
            mapping = [
                {"code": r["code"], "city": r.get("city_code") or None}
                for r in csv.DictReader(handle)
                if r.get("city_code")
            ]
        if mapping:
            conn.execute(
                text("UPDATE airports SET city_code = :city"
                     " WHERE code = :code AND (city_code IS NULL OR city_code = '')"),
                mapping,
            )

    _add_column(conn, "alert_log", "kind", "VARCHAR DEFAULT 'flight'")
    conn.execute(text(
        "UPDATE alert_log SET kind = 'flight' WHERE kind IS NULL OR kind = ''"
    ))


def _m011_stay_indexes(conn):
    """Index the two stay lookups every page does.

    Same shape as _m008 for price_history: newest-quote-per-property drives
    the tracked list, the drawer and 今日機會, and the band lookup is joined
    per calendar cell when the cost mode is on.
    """
    if _table_exists(conn, "stay_property_quotes"):
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_spq_property_fetched"
            " ON stay_property_quotes (property_id, fetched_at DESC)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_spq_stay"
            " ON stay_property_quotes (property_id, checkin, nights, adults)"
        ))
    if _table_exists(conn, "stay_quotes"):
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_stay_quotes_cell"
            " ON stay_quotes (city_code, checkin, nights, adults, fetched_at DESC)"
        ))


def _m012_default_stay_profile(conn):
    """Seed one profile so 「適合」 has a definition before the user states one.

    Values match the .env defaults, so an install that never opens the profile
    editor still gets filtered, ranked results rather than a raw price list.
    Seeded only when the table is empty — deleting it keeps it deleted.
    """
    import json

    if not _table_exists(conn, "stay_profiles"):
        return
    if conn.execute(text("SELECT COUNT(*) FROM stay_profiles")).scalar():
        return
    spec = {
        "adults": 2,
        "rooms": 1,
        "budget_nightly": {"target": 3000, "max": 4500},
        "min_rating": 8.0,
        "min_stars": 3,
        "must": ["free_cancel"],
        "nice": ["breakfast"],
        "avoid": ["shared_bath"],
        "location": {"areas": [], "max_walk_min": 12},
    }
    conn.execute(
        text("INSERT INTO stay_profiles (name, spec_json, is_default, created_at, updated_at)"
             " VALUES (:name, :spec, 1, :now, :now)"),
        {"name": "預設", "spec": json.dumps(spec, ensure_ascii=False),
         "now": datetime.now(timezone.utc)},
    )


def _m013_discard_legacy_google_flight_links(conn):
    """Discard links whose fragment/token Google can no longer restore.

    Read paths rebuild a missing URL from the tracked route and dates, so NULL
    is safer than preserving a link that opens an empty search.
    """
    if not _table_exists(conn, "price_history"):
        return
    conn.execute(text(
        """
        UPDATE price_history
           SET booking_url = NULL
         WHERE booking_url LIKE 'https://www.google.com/travel/flights%'
           AND booking_url NOT LIKE '%/search?tfs=%'
        """
    ))


def _m014_backfill_stable_google_flight_links(conn):
    """Backfill every missing/deprecated link with a route-based tfs URL."""
    if not _table_exists(conn, "price_history") or not _table_exists(conn, "tracked_flights"):
        return
    try:
        from .flight_links import search_results_url
    except ImportError:
        from flight_links import search_results_url

    rows = conn.execute(text(
        """
        SELECT tf.id, tf.origin, tf.destination, tf.date, tf.return_date,
               COALESCE(NULLIF(tf.currency, ''), 'TWD') AS currency
          FROM tracked_flights tf
         WHERE EXISTS (
               SELECT 1 FROM price_history ph
                WHERE ph.flight_id = tf.id
                  AND (ph.booking_url IS NULL OR ph.booking_url = ''
                       OR (ph.booking_url LIKE 'https://www.google.com/travel/flights%'
                           AND ph.booking_url NOT LIKE '%/search?tfs=%'))
         )
        """
    )).fetchall()
    replacements = [
        {
            "flight_id": row.id,
            "url": search_results_url(
                row.origin, row.destination, row.date, row.return_date, row.currency
            ),
        }
        for row in rows
    ]
    if replacements:
        conn.execute(
            text(
                "UPDATE price_history SET booking_url = :url"
                " WHERE flight_id = :flight_id"
                " AND (booking_url IS NULL OR booking_url = ''"
                "      OR (booking_url LIKE 'https://www.google.com/travel/flights%'"
                "          AND booking_url NOT LIKE '%/search?tfs=%'))"
            ),
            replacements,
        )


def _m015_itinerary_indexes(conn):
    """當地行程的查詢索引。

    表本身由 create_all 建（新表不需要 migration），這裡只補索引 —— 跟 m011 對
    stays 做的是同一件事。`plan()` 一次讀整趟：三張表各掃一次再在記憶體裡組起來，
    所以每一張都要能用 (trip_id, day_index) 直接落點，否則一趟十天的行程會變成
    三次全表掃描。
    """
    if not _table_exists(conn, "itinerary_items"):
        return
    conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_itin_items_trip_day "
        "ON itinerary_items(trip_id, day_index, sort_order)"))
    conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_itin_legs_trip_day "
        "ON itinerary_legs(trip_id, day_index, seq)"))
    conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_itin_days_trip "
        "ON itinerary_days(trip_id, day_index)"))


def _m016_maps_cache_indexes(conn):
    """地圖快取的索引。表本身走 create_all（都是新表）。

    `maps_route_cache` 用 key 當主鍵，查詢一律 `IN (...)` 一批 key，所以主鍵就夠了。
    要索引的是**時間**：快取要能過期（營業時間會變），帳單要能按天結算。
    """
    if not _table_exists(conn, "maps_route_cache"):
        return
    conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_maps_route_fetched ON maps_route_cache(fetched_at)"))
    conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_maps_place_fetched ON maps_place_cache(fetched_at)"))
    conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_maps_calls_at ON maps_call_log(at, trip_id)"))



def _m017_fx_tracking(conn):
    """匯率追蹤：索引 + 一批預設幣別。

    索引的形狀跟 _m008／_m011 一樣，因為查詢的形狀一樣 —— 每張卡片都是
    「這組貨幣的近 N 天，新到舊」，沒有索引就是整表掃描乘上追蹤的幣別數。

    預設幣別只在表是空的時候塞：刪掉就是刪掉了，不會每次啟動又長回來。選這四個
    是因為它們涵蓋這個 App 已經在追的航線去處（日韓歐美），而一個空白的匯率頁
    對「現在換划算嗎」這個問題什麼也答不出來 —— 它需要歷史，而歷史要先有人開始
    記。真正的回填由 fx_track.backfill() 在第一次跑排程或開頁時補上。
    """
    import os

    if _table_exists(conn, "fx_rate_history"):
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_fx_rate_pair_date"
            " ON fx_rate_history (pair, date DESC)"
        ))
    if not _table_exists(conn, "tracked_currencies"):
        return
    if conn.execute(text("SELECT COUNT(*) FROM tracked_currencies")).scalar():
        return

    quote = (os.environ.get("FLIGHTCLAW_CURRENCY") or "TWD").upper()
    now = datetime.now(timezone.utc)
    defaults = [
        ("JPY", "日圓"),
        ("USD", "美元"),
        ("EUR", "歐元"),
        ("KRW", "韓元"),
    ]
    for order, (base, label) in enumerate(defaults):
        if base == quote:
            continue
        conn.execute(
            text(
                "INSERT INTO tracked_currencies"
                " (id, base, quote, label, on_target, on_new_low, on_cheap_pct,"
                "  max_per_day, paused, sort_order, added_at, updated_at)"
                " VALUES (:id, :base, :quote, :label, 1, 0, 10.0, 1, 0, :order, :now, :now)"
            ),
            {"id": f"{base}/{quote}", "base": base, "quote": quote, "label": label,
             "order": order, "now": now},
        )


def _m018_itinerary_reason_columns(conn):
    """補上行程表後來才加的欄位。

    這幾個欄位當初是直接加在 model 上的，判斷是「新表，`create_all` 會一起建，
    不需要 migration」。**那個判斷錯了** —— 表在欄位加上去之前就已經被建立了，
    而 `create_all` 只補缺的表，從來不補缺的欄位。結果是行程頁直接 500：

        no such column: itinerary_days.warnings_json

    教訓很單純：**一張表只要曾經被 create_all 建過一次，之後的每個欄位都要走
    migration**，不管它有多新。「還沒有人用到」不是一個查得出來的狀態。
    """
    if not _table_exists(conn, "itinerary_days"):
        return
    _add_column(conn, "itinerary_days", "warnings_json", "TEXT")
    _add_column(conn, "itinerary_items", "overflow_reason", "VARCHAR")
    _add_column(conn, "itinerary_items", "wait_min", "INTEGER")
    _add_column(conn, "itinerary_items", "closes_before_done", "INTEGER DEFAULT 0")


def _m019_itinerary_areas_and_meals(conn):
    """一天在哪一區、這天的時間帳、吃飯留的時間塊，以及餐期。

    走 migration 而不是靠 create_all，理由寫在 m018 的註解裡：這幾張表早就被
    建過了，`create_all` 從來不補缺的欄位。這次是照那個教訓做的，不是又踩一次。
    """
    if not _table_exists(conn, "itinerary_days"):
        return
    _add_column(conn, "itinerary_days", "area_json", "TEXT")
    _add_column(conn, "itinerary_days", "pace", "VARCHAR")
    _add_column(conn, "itinerary_days", "holds_json", "TEXT")
    _add_column(conn, "itinerary_days", "budget_json", "TEXT")
    _add_column(conn, "itinerary_items", "meal_slot", "VARCHAR")


def _m020_api_usage(conn):
    """統一的 API 用量帳本，外加把既有的兩本帳搬進來。

    表本身 `create_all` 也建得出來，但排程腳本不見得會 import 到 `usage` 模組，
    而它們正是花錢花得最兇的那幾支。用 raw DDL 建，誰先開 DB 誰就把它建好。

    回填是這個 migration 真正的重點。上線那天如果儀表板是空的，就得等一個月才
    看得出「誰花的」有沒有意義 —— 而答案其實已經躺在 `maps_call_log` 跟 LLM 的
    jsonl 裡了，只差沒有歸戶欄位。回填時歸戶只能推：maps 有 trip_id 的算行程
    規劃，LLM 那本帳當時全部走 AI 助理。推不出來的就寫 `unknown`，不猜。
    """
    conn.execute(text(
        """
        CREATE TABLE IF NOT EXISTS api_usage (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            at            DATETIME NOT NULL,
            vendor        VARCHAR NOT NULL,
            operation     VARCHAR NOT NULL,
            actor         VARCHAR NOT NULL DEFAULT 'unknown',
            subject       VARCHAR,
            model         VARCHAR,
            units         INTEGER DEFAULT 1,
            input_tokens  INTEGER DEFAULT 0,
            output_tokens INTEGER DEFAULT 0,
            ok            INTEGER DEFAULT 1,
            error         TEXT
        )
        """
    ))
    for name, cols in (
        ("ix_api_usage_at", "at"),
        ("ix_api_usage_actor", "actor"),
        ("ix_api_usage_vendor", "vendor"),
        ("ix_api_usage_subject", "subject"),
    ):
        conn.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON api_usage ({cols})"))

    already = conn.execute(text("SELECT COUNT(*) FROM api_usage")).scalar() or 0
    if already:
        return  # 這一步已經跑過（或有人先寫進去了），不要疊第二份歷史

    # 1) Google Maps：逐筆都在，連 element 數與 trip_id 都有。
    if _table_exists(conn, "maps_call_log"):
        conn.execute(text(
            """
            INSERT INTO api_usage
                (at, vendor, operation, actor, subject, model, units,
                 input_tokens, output_tokens, ok, error)
            SELECT at,
                   'composio_maps',
                   endpoint,
                   CASE WHEN trip_id IS NOT NULL AND trip_id != '' THEN 'itinerary'
                        ELSE 'unknown' END,
                   trip_id,
                   NULL,
                   COALESCE(elements, 1),
                   0, 0,
                   COALESCE(ok, 1),
                   error
            FROM maps_call_log
            """
        ))

    # 2) LLM：帳在 ~/.arthur-digest/cost_log/flightclaw.jsonl，不在這個 DB 裡。
    _backfill_llm_usage(conn)


def _backfill_llm_usage(conn):
    """把 flightclaw.jsonl 的 token 紀錄搬進 api_usage。讀不到就算了。

    那個檔案是 portal 的 digest 儀表板在讀的，格式不歸這裡管；解析失敗的行直接
    跳過 —— 少幾列歷史，總比讓 migration 在別人的機器上炸掉好。
    """
    import json
    import os

    try:
        from .scripts.env_config import env_str
    except ImportError:  # loaded via sys.path, which is how every entry point runs
        from env_config import env_str

    path = os.path.join(
        os.path.expanduser(env_str("FLIGHTCLAW_COST_LOG_DIR", "~/.arthur-digest/cost_log")),
        "flightclaw.jsonl",
    )
    if not os.path.exists(path):
        return
    try:
        with open(path) as handle:
            lines = handle.readlines()
    except OSError:
        return

    rows = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        ts = entry.get("ts")
        if not ts:
            continue
        rows.append({
            "at": ts.replace("T", " ").replace("+00:00", ""),
            "model": entry.get("model"),
            "units": int(entry.get("calls") or 1),
            "input_tokens": int(entry.get("input_tokens") or 0),
            "output_tokens": int(entry.get("output_tokens") or 0),
        })
    if not rows:
        return
    conn.execute(text(
        """
        INSERT INTO api_usage
            (at, vendor, operation, actor, subject, model, units,
             input_tokens, output_tokens, ok, error)
        VALUES (:at, 'openai', 'chat.completions', 'chat', NULL, :model, :units,
                :input_tokens, :output_tokens, 1, NULL)
        """
    ), rows)


def _m021_itinerary_version_indexes(conn):
    """版本紀錄的查詢索引。表本身由 create_all 建（新表不需要 migration），
    跟 m015／m016 對其他當地行程新表做的是同一件事。

    版本列表要「這個 trip 的版本，新到舊」；`touch()` 每次 mutation 都要問
    「這個 trip 現在有沒有開著的版本」——後者查的是 `sealed_at IS NULL`，
    複合索引把 trip_id 放前面就同時撐住兩種查法，不必再開一張部分索引。
    """
    if not _table_exists(conn, "itinerary_versions"):
        return
    conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_itin_versions_trip_seq "
        "ON itinerary_versions(trip_id, seq DESC)"))
    conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_itin_versions_trip_sealed "
        "ON itinerary_versions(trip_id, sealed_at)"))


def _m022_itinerary_web_tips(conn):
    """景點在地資訊的定格副本欄位。理由跟 m018 一樣：`itinerary_items` 早就被
    create_all 建過了，之後加的每個欄位都要走 migration，不管多新。
    """
    if not _table_exists(conn, "itinerary_items"):
        return
    _add_column(conn, "itinerary_items", "web_tips_json", "TEXT")
    _add_column(conn, "itinerary_items", "web_sources_json", "TEXT")


def _m023_price_provider(conn):
    """Whose number a price row actually is, when an airline's own site got
    cross-checked against Google (see flightclaw/scripts/official_price_check.py).
    NULL/unset means the row predates this or nothing beat Google's quote —
    both read as "google_flights" in practice, so no backfill needed.
    """
    _add_column(conn, "price_history", "price_provider", "VARCHAR")


def _m024_tracked_flights_route_index(conn):
    """Let the planner start from the small side of the route join.

    每一支「這條航線這個日期多少錢」的查詢都是 tracked_flights ⋈ price_history。
    tracked_flights 沒有 (origin, destination) 索引的時候，SQLite 沒有便宜的方法
    找出符合的那幾列，於是它反過來 **SCAN price_history**：為了找出 2 列航班，
    掃過 121 萬列價格。實測一趟旅程要開三支這種查詢（去程、回程、來回票），
    `GET /api/trips/{id}` 因此要 8.5 秒；首頁的 /api/vacations 走同一個模式
    （7.3 秒），兩邊一起搶同一個 SQLite 連線的時候，開一趟旅程要 16～20 秒。

    同一句 SQL：建索引前 6.03s，建索引後 0.034s。

    ANALYZE 是配套的：這個 DB 從來沒有統計資料，planner 只能靠猜。索引存在但
    統計不存在的時候，它仍然可能挑錯邊 —— 統計便宜（不到一秒），別讓它憑空猜。
    """
    conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_tracked_flights_route"
        " ON tracked_flights (origin, destination, date)"
    ))
    conn.execute(text("ANALYZE"))


def _m025_price_history_legs(conn):
    """Per-leg breakdown of a round-trip observation (see database.PriceHistory
    .legs_json). Old rows stay NULL — the drawer falls back to the summed
    figure and the "A / B" airline label those rows already carry.
    """
    _add_column(conn, "price_history", "legs_json", "TEXT")


def _m026_trip_bookings(conn):
    """多段住宿與訂位（trip_stays / trip_reservations），以及換飯店那天的終點錨。

    兩張新表由 create_all 建，這裡只補查詢索引，跟 m015／m021 同一個做法。
    `itinerary_days` 是舊表，新欄位照 m018 的教訓走 migration。

    舊的 `trips.stay_name` **不在這裡搬**：排程腳本不一定 import 了 trip_models，
    那時新表還不存在，搬家的這一步會被記成「做過了」卻什麼都沒做。搬家改在
    `trip_bookings.stays()` 第一次讀到那一趟時做，那時表一定在。
    """
    _add_column(conn, "itinerary_days", "end_anchor_name", "VARCHAR")
    _add_column(conn, "itinerary_days", "end_anchor_lat", "FLOAT")
    _add_column(conn, "itinerary_days", "end_anchor_lon", "FLOAT")
    if _table_exists(conn, "trip_stays"):
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_trip_stays_trip_checkin "
            "ON trip_stays(trip_id, checkin_date)"))
    if _table_exists(conn, "trip_reservations"):
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_trip_reservations_trip_start "
            "ON trip_reservations(trip_id, start_at)"))


def _m027_trip_expenses(conn):
    """實際花費帳本（trip_expenses，由 create_all 建）的索引，與 trips 的同行者名單。"""
    _add_column(conn, "trips", "travelers_json", "TEXT")
    if _table_exists(conn, "trip_expenses"):
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_trip_expenses_trip_spent "
            "ON trip_expenses(trip_id, spent_on)"))


def _m028_watch_anchor_and_open_jaw(conn):
    """Open-jaw / multi-city trip columns (flight_watches.spec_json stores anchor fields transparently)."""
    _add_column(conn, "trips", "open_jaw_return_origin", "VARCHAR")
    _add_column(conn, "trips", "multi_city_json", "TEXT")
    _add_column(conn, "trips", "trip_type", "VARCHAR DEFAULT 'roundtrip'")


def _m029_stay_quality_and_matching(conn):
    """Stay interior quality, brand tier, review aspects, weekday/weekend split, and cross-provider terms."""
    _add_column(conn, "stay_properties", "brand_tier", "VARCHAR")
    _add_column(conn, "stay_properties", "opened_year", "INTEGER")
    _add_column(conn, "stay_properties", "renovated_year", "INTEGER")
    _add_column(conn, "stay_properties", "room_sqm", "FLOAT")
    _add_column(conn, "stay_properties", "canonical_key", "VARCHAR")

    _add_column(conn, "stay_property_content", "aspect_scores_json", "TEXT")
    _add_column(conn, "stay_property_content", "red_flags_json", "TEXT")
    _add_column(conn, "stay_property_content", "vlm_interior_json", "TEXT")
    _add_column(conn, "stay_property_content", "amenities_json", "TEXT")

    _add_column(conn, "stay_property_quotes", "smoking", "VARCHAR")
    _add_column(conn, "stay_property_quotes", "bed_type", "VARCHAR")
    _add_column(conn, "stay_property_quotes", "bath_type", "VARCHAR")
    _add_column(conn, "stay_property_quotes", "terms_hash", "VARCHAR")
    _add_column(conn, "stay_property_quotes", "day_bucket", "VARCHAR DEFAULT 'all'")

    _add_column(conn, "stay_quotes", "day_bucket", "VARCHAR DEFAULT 'all'")

    if _table_exists(conn, "stay_properties"):
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_stay_prop_canonical "
            "ON stay_properties(canonical_key)"
        ))
    if _table_exists(conn, "stay_quotes"):
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_stay_quotes_cell_bucket "
            "ON stay_quotes(city_code, day_bucket, checkin, nights, adults, fetched_at DESC)"
        ))


def _m030_memory_and_retrospectives(conn):
    """Three-layer persistent memory and post-trip retrospectives."""
    conn.execute(text(
        """
        CREATE TABLE IF NOT EXISTS user_memory (
            key        VARCHAR PRIMARY KEY,
            category   VARCHAR NOT NULL DEFAULT 'preference',
            value_json TEXT NOT NULL,
            source     VARCHAR DEFAULT 'user',
            updated_at DATETIME NOT NULL
        )
        """
    ))
    conn.execute(text(
        """
        CREATE TABLE IF NOT EXISTS trip_memory (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            trip_id    VARCHAR NOT NULL,
            key        VARCHAR NOT NULL,
            value_json TEXT NOT NULL,
            updated_at DATETIME NOT NULL
        )
        """
    ))
    conn.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_trip_memory_trip_key "
        "ON trip_memory(trip_id, key)"
    ))
    conn.execute(text(
        """
        CREATE TABLE IF NOT EXISTS trip_retrospectives (
            trip_id       VARCHAR PRIMARY KEY,
            rating        INTEGER,
            pace_feedback VARCHAR,
            notes         TEXT,
            report_md     TEXT,
            report_html   TEXT,
            stats_json    TEXT,
            created_at    DATETIME NOT NULL,
            updated_at    DATETIME NOT NULL
        )
        """
    ))


def _m031_shopping_status_and_expense_idempotency(conn):
    """Offline expense client_ref idempotency, trip shopping wishlist, and flight status cache."""
    _add_column(conn, "trip_expenses", "client_ref", "VARCHAR")
    if _table_exists(conn, "trip_expenses"):
        conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_trip_expenses_client_ref "
            "ON trip_expenses(trip_id, client_ref) WHERE client_ref IS NOT NULL"
        ))
    conn.execute(text(
        """
        CREATE TABLE IF NOT EXISTS trip_shopping (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            trip_id           VARCHAR NOT NULL,
            title             VARCHAR NOT NULL,
            category          VARCHAR DEFAULT 'souvenir',
            area_name         VARCHAR,
            store_name        VARCHAR,
            recipient         VARCHAR,
            est_jpy           FLOAT,
            est_twd           FLOAT,
            tax_free_eligible INTEGER DEFAULT 0,
            bought            INTEGER DEFAULT 0,
            actual_twd        FLOAT,
            weight_kg         FLOAT,
            notes             TEXT,
            created_at        DATETIME NOT NULL,
            updated_at        DATETIME NOT NULL
        )
        """
    ))
    conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_trip_shopping_trip "
        "ON trip_shopping(trip_id)"
    ))
    conn.execute(text(
        """
        CREATE TABLE IF NOT EXISTS flight_status_cache (
            flight_key    VARCHAR PRIMARY KEY,
            flight_number VARCHAR NOT NULL,
            flight_date   VARCHAR NOT NULL,
            status        VARCHAR,
            dep_delay_min INTEGER,
            terminal      VARCHAR,
            gate          VARCHAR,
            payload_json  TEXT,
            fetched_at    DATETIME NOT NULL
        )
        """
    ))


def _m032_restaurant_guides_and_shares(conn):
    """Restaurant guides (Michelin / CatchTable) and companion read-only share links + votes."""
    conn.execute(text(
        """
        CREATE TABLE IF NOT EXISTS restaurant_guides (
            id                 VARCHAR PRIMARY KEY,
            source             VARCHAR NOT NULL,
            city_code          VARCHAR NOT NULL,
            name               VARCHAR NOT NULL,
            name_local         VARCHAR,
            cuisine            VARCHAR,
            award              VARCHAR,
            booking_difficulty VARCHAR,
            url                TEXT,
            lat                FLOAT,
            lon                FLOAT,
            payload_json       TEXT,
            updated_at         DATETIME NOT NULL
        )
        """
    ))
    conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_rest_guides_city "
        "ON restaurant_guides(city_code, source)"
    ))
    conn.execute(text(
        """
        CREATE TABLE IF NOT EXISTS trip_shares (
            token      VARCHAR PRIMARY KEY,
            trip_id    VARCHAR NOT NULL,
            title      VARCHAR,
            active     INTEGER DEFAULT 1,
            expires_at DATETIME,
            created_at DATETIME NOT NULL
        )
        """
    ))
    conn.execute(text(
        """
        CREATE TABLE IF NOT EXISTS trip_share_votes (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            token      VARCHAR NOT NULL,
            item_key   VARCHAR NOT NULL,
            voter_name VARCHAR NOT NULL,
            vote       INTEGER NOT NULL DEFAULT 1,
            comment    TEXT,
            created_at DATETIME NOT NULL
        )
        """
    ))
    conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_share_votes_token "
        "ON trip_share_votes(token)"
    ))


def _m033_proactive_guardian_and_mcp(conn):
    """Proactive guardian suggestions and configured external MCP servers."""
    conn.execute(text(
        """
        CREATE TABLE IF NOT EXISTS proactive_suggestions (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            trip_id     VARCHAR NOT NULL,
            kind        VARCHAR NOT NULL,
            dedup_key   VARCHAR NOT NULL,
            title       VARCHAR NOT NULL,
            detail_json TEXT,
            status      VARCHAR DEFAULT 'pending',
            created_at  DATETIME NOT NULL,
            acted_at    DATETIME
        )
        """
    ))
    conn.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_proactive_dedup "
        "ON proactive_suggestions(trip_id, dedup_key)"
    ))
    conn.execute(text(
        """
        CREATE TABLE IF NOT EXISTS mcp_servers (
            name       VARCHAR PRIMARY KEY,
            transport  VARCHAR NOT NULL,
            target     VARCHAR NOT NULL,
            args_json  TEXT,
            env_json   TEXT,
            enabled    INTEGER DEFAULT 1,
            updated_at DATETIME NOT NULL
        )
        """
    ))


def _m034_travel_research_cache(conn):
    """Web article & YouTube travel research cache / per-trip homework history."""
    conn.execute(text(
        """
        CREATE TABLE IF NOT EXISTS travel_research_cache (
            cache_key    VARCHAR PRIMARY KEY,
            trip_id      VARCHAR,
            query        VARCHAR NOT NULL,
            category     VARCHAR DEFAULT 'all',
            payload_json TEXT,
            fetched_at   DATETIME NOT NULL
        )
        """
    ))
    conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_travel_research_trip "
        "ON travel_research_cache(trip_id, fetched_at)"
    ))


MIGRATIONS: list[tuple[int, str, callable]] = [
    (1, "initial", _m001_baseline),
    (2, "add_booking_url", _m002_price_history_booking_url),
    (3, "add_chat_session", _m003_chat_session),
    (4, "add_tracked_board", _m004_tracked_flight_board),
    (5, "seed_scan_windows", _m005_seed_scan_windows),
    (6, "add_price_provenance", _m006_price_provenance),
    (7, "seed_alert_rules", _m007_alert_rules_from_globals),
    (8, "add_price_history_indexes", _m008_price_history_indexes),
    (9, "import_alert_state", _m009_import_alert_state),
    (10, "city_layer", _m010_city_layer),
    (11, "stay_indexes", _m011_stay_indexes),
    (12, "default_stay_profile", _m012_default_stay_profile),
    (13, "discard_legacy_google_flight_links", _m013_discard_legacy_google_flight_links),
    (14, "backfill_stable_google_flight_links", _m014_backfill_stable_google_flight_links),
    (15, "itinerary_indexes", _m015_itinerary_indexes),
    (16, "maps_cache_indexes", _m016_maps_cache_indexes),
    (17, "fx_tracking", _m017_fx_tracking),
    (18, "itinerary_reason_columns", _m018_itinerary_reason_columns),
    (19, "itinerary_areas_and_meals", _m019_itinerary_areas_and_meals),
    (20, "api_usage_ledger", _m020_api_usage),
    (21, "itinerary_version_indexes", _m021_itinerary_version_indexes),
    (22, "itinerary_web_tips", _m022_itinerary_web_tips),
    (23, "price_provider", _m023_price_provider),
    (24, "tracked_flights_route_index", _m024_tracked_flights_route_index),
    (25, "price_history_legs", _m025_price_history_legs),
    (26, "trip_bookings", _m026_trip_bookings),
    (27, "trip_expenses", _m027_trip_expenses),
    (28, "watch_anchor_and_open_jaw", _m028_watch_anchor_and_open_jaw),
    (29, "stay_quality_and_matching", _m029_stay_quality_and_matching),
    (30, "memory_and_retrospectives", _m030_memory_and_retrospectives),
    (31, "shopping_status_and_expense_idempotency", _m031_shopping_status_and_expense_idempotency),
    (32, "restaurant_guides_and_shares", _m032_restaurant_guides_and_shares),
    (33, "proactive_guardian_and_mcp", _m033_proactive_guardian_and_mcp),
    (34, "travel_research_cache", _m034_travel_research_cache),
]


def _ensure_version_table(conn):
    conn.execute(text(
        """
        CREATE TABLE IF NOT EXISTS schema_version (
            version    INTEGER PRIMARY KEY,
            name       TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
        """
    ))


def applied_versions(engine) -> set[int]:
    with engine.begin() as conn:
        _ensure_version_table(conn)
        return {row[0] for row in conn.execute(text("SELECT version FROM schema_version"))}


def current_version(engine) -> int:
    versions = applied_versions(engine)
    return max(versions) if versions else 0


def run_migrations(engine) -> list[str]:
    """Apply every pending migration in order. Returns the names applied.

    Each migration gets its own transaction, so a failure half-way leaves the
    earlier ones recorded and the DB in a known state rather than silently
    replaying them next boot.

    Concurrency: the API server, the nightly scan and a hand-run CLI all call
    init_db() and can start within the same second, so the pending check is
    repeated *inside* the transaction — the loser of the race sees the winner's
    row and skips instead of tripping the primary key. Migrations are
    idempotent regardless, so a genuine overlap costs work, not correctness.
    """
    applied: list[str] = []
    for version, name, fn in MIGRATIONS:
        if version in applied_versions(engine):
            continue
        with engine.begin() as conn:
            already = conn.execute(
                text("SELECT 1 FROM schema_version WHERE version = :v"), {"v": version}
            ).first()
            if already:
                continue
            fn(conn)
            conn.execute(
                text("INSERT INTO schema_version (version, name, applied_at)"
                     " VALUES (:v, :n, :t)"),
                {"v": version, "n": name, "t": _now()},
            )
        applied.append(f"{version:03d}_{name}")
    return applied


def history(engine) -> list[dict]:
    """Every applied migration, oldest first — surfaced on the system status page."""
    with engine.begin() as conn:
        _ensure_version_table(conn)
        rows = conn.execute(
            text("SELECT version, name, applied_at FROM schema_version ORDER BY version")
        ).fetchall()
    known = {v: n for v, n, _ in MIGRATIONS}
    return [
        {
            "version": v,
            "name": n,
            "applied_at": t,
            "label": f"{v:03d}_{n}",
            "known": v in known,
        }
        for v, n, t in rows
    ]


def pending(engine) -> list[str]:
    done = applied_versions(engine)
    return [f"{v:03d}_{n}" for v, n, _ in MIGRATIONS if v not in done]
