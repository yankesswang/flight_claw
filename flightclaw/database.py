"""SQLAlchemy database models for FlightClaw."""

import csv
import os
from datetime import datetime, timezone

from sqlalchemy import (
    Column, DateTime, Float, ForeignKey, Integer, String, Text, create_engine, event, text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
DB_PATH = os.path.join(DATA_DIR, "flights.db")
AIRPORTS_CSV = os.path.join(DATA_DIR, "airports.csv")


def _utcnow():
    return datetime.now(timezone.utc)


# timeout：SQLite 預設只等 5 秒就丟 "database is locked"。這個 DB 同時被 API server、
# 排程掃描與手動腳本開著，而 price_history 已經上萬列 —— 一次 /api/vacations 的重讀
# 就可能讓並行的寫入超時。趨勢頁的窗口編輯是使用者當下的動作，失敗會直接看到錯誤，
# 所以把等待拉長到 30 秒。
engine = create_engine(
    f"sqlite:///{DB_PATH}",
    connect_args={"check_same_thread": False, "timeout": 30},
)


@event.listens_for(engine, "connect")
def _sqlite_pragmas(dbapi_conn, _record):
    """WAL：讓讀取與寫入不再互相擋。

    預設的 rollback journal 下，一個長時間的讀（掃描榜單分析、趨勢頁查詢）會擋住
    所有寫入，反之亦然。WAL 允許多個讀者與一個寫者並行，這正是這個 DB 的形狀：
    重讀很多、寫入短而零星。synchronous=NORMAL 是 WAL 下的建議值 —— 掉電最多損失
    最後幾筆交易，對票價快照來說完全可以接受，換來的是寫入不必每次等 fsync。
    """
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA busy_timeout=30000")
    cur.close()


class Base(DeclarativeBase):
    pass


class TrackedFlight(Base):
    __tablename__ = "tracked_flights"

    id = Column(String, primary_key=True)
    origin = Column(String, nullable=False)
    destination = Column(String, nullable=False)
    date = Column(String, nullable=False)
    return_date = Column(String, nullable=True)
    cabin = Column(String, default="ECONOMY")
    stops = Column(String, default="ANY")
    target_price = Column(Float, nullable=True)
    currency = Column(String, default="USD")
    board = Column(String, default="全年")
    added_at = Column(DateTime, default=_utcnow)

    price_history = relationship(
        "PriceHistory",
        back_populates="flight",
        cascade="all, delete-orphan",
        order_by="PriceHistory.timestamp",
    )


class PriceHistory(Base):
    __tablename__ = "price_history"

    id = Column(Integer, primary_key=True, autoincrement=True)
    flight_id = Column(String, ForeignKey("tracked_flights.id"), nullable=False)
    timestamp = Column(DateTime, default=_utcnow)
    best_price = Column(Float, nullable=True)
    airline = Column(String, nullable=True)
    booking_url = Column(String, nullable=True)

    flight = relationship("TrackedFlight", back_populates="price_history")


class Airport(Base):
    """Reference data for one airport: display names, geography, coordinates.

    Consolidates five hand-maintained dicts that had drifted apart:
    scan_fullyear.REGIONS, track_lunar_newyear.REGIONS, api._VACATION_DEST_LABELS,
    daily_check._AIRPORT_NAMES and ui/index.html's MAP_COORDS. Seeded from
    data/airports.csv, which stays the editable source of truth.
    """

    # New models use SQLAlchemy 2.0's Mapped[] so attribute access types as the
    # Python value rather than Column[...]; the older models above predate it.
    __tablename__ = "airports"

    code: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    name_en: Mapped[str | None] = mapped_column(String, nullable=True)
    country: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    region: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    # True for the 98 destinations scan_fullyear scanned when this table was
    # introduced, so scan scope stays byte-identical through the refactor.
    # The demand-driven scheduler replaces this with real watch subscriptions.
    scan_default: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class AirportGroup(Base):
    """A user-defined bundle of airport codes ("my shortlist").

    Regions and countries are derived from Airport rows rather than stored here,
    so this table only holds groupings a user invented.
    """

    __tablename__ = "airport_groups"

    name: Mapped[str] = mapped_column(String, primary_key=True)
    codes_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class FlightOfferSnapshot(Base):
    """Latest bookable flight offers captured by an exact flight search."""

    __tablename__ = "flight_offer_snapshots"

    id = Column(Integer, primary_key=True, autoincrement=True)
    origin = Column(String, nullable=False, index=True)
    destination = Column(String, nullable=False, index=True)
    date = Column(String, nullable=False, index=True)
    fetched_at = Column(DateTime, default=_utcnow, nullable=False)
    price_twd = Column(Float, nullable=True)
    airline = Column(String, nullable=True)
    duration = Column(Integer, nullable=True)
    stops = Column(Integer, nullable=True)
    legs_json = Column(Text, nullable=True)
    booking_url = Column(Text, nullable=True)


class AppSetting(Base):
    """UI 可編輯的 key-value 設定（聊天模型、API key…）。

    優先序：這張表（UI 設定）→ .env／環境變數 → 程式預設值。
    UI 存的值蓋過 .env，使用者不用開編輯器改檔案；清掉 UI 值就回到 .env。
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class ScanWindow(Base):
    """使用者可命名／編輯／刪除的掃描窗口（趨勢頁「資料範圍」的一種）。

    以前這三個窗口是 ui/index.html 裡的 TREND_SCOPES 常數，所以改不了標題也
    刪不掉 —— 但旁邊的追蹤看板可以，同一排東西兩套規則。改存 DB 之後，窗口和
    看板在 UI 上就是同一份清單，都能改名、都能刪。

    kind='fixed'   固定起訖日，start/end 有值。
    kind='rolling' 每次讀取重算（明天 → +rolling_days-1 天），start/end 為 None。
                   滾動窗口是 04:30 掃描唯一的完整視角，刪掉就看不到全貌，
                   所以 builtin=True 擋掉刪除 —— 改名仍然可以。
    """

    __tablename__ = "scan_windows"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    kind: Mapped[str] = mapped_column(String, default="fixed")
    start: Mapped[str | None] = mapped_column(String, nullable=True)
    end: Mapped[str | None] = mapped_column(String, nullable=True)
    rolling_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 趨勢頁的說明文字。留空就由 API 依日期自動生一句。
    copy: Mapped[str | None] = mapped_column(Text, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    # True = 不可刪（僅 rolling 全年窗口）。改名不受限。
    builtin: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class ChatMessage(Base):
    """AI 助理的對話紀錄（單一 thread，伺服器端為準）。

    以前存在前端 sessionStorage，關掉分頁就沒了；存進 DB 之後重開瀏覽器、
    換裝置都接得回來。actions_json 保留工具動作膠囊，重整後照樣顯示。
    """

    __tablename__ = "chat_messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    role: Mapped[str] = mapped_column(String, nullable=False)  # user | assistant
    content: Mapped[str] = mapped_column(Text, nullable=False)
    actions_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 對話 thread：LLM 上下文只讀當前 session，「新對話」換一個 id、
    # 舊訊息仍留在主頁歷史紀錄裡。目前的 session id 存 app_settings('chat_session')。
    session_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)


def get_setting(key: str) -> str | None:
    """Read one UI-editable setting; None when unset (fall back to env)."""
    with Session(engine) as session:
        row = session.get(AppSetting, key)
        return row.value if row else None


def set_setting(key: str, value: str | None) -> None:
    """Write one UI-editable setting; empty/None deletes the override."""
    with Session(engine) as session:
        row = session.get(AppSetting, key)
        if not value:
            if row:
                session.delete(row)
        elif row:
            row.value = value
        else:
            session.add(AppSetting(key=key, value=value))
        session.commit()


def seed_airports():
    """Insert any airports from data/airports.csv that the DB doesn't have yet.

    Insert-only on purpose: a local edit to a name never gets clobbered by a
    later run, and adding a row to the CSV is all it takes to add an airport.
    Correcting shipped data therefore means deleting the row first.
    """
    if not os.path.exists(AIRPORTS_CSV):
        return 0
    with open(AIRPORTS_CSV, newline="") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        return 0
    with Session(engine) as session:
        known = {code for (code,) in session.query(Airport.code).all()}
        added = [
            Airport(
                code=row["code"],
                name=row["name"],
                name_en=row.get("name_en") or None,
                country=row.get("country") or None,
                region=row.get("region") or None,
                lat=float(row["lat"]) if row.get("lat") else None,
                lon=float(row["lon"]) if row.get("lon") else None,
                scan_default=int(row.get("scan_default") or 0),
            )
            for row in rows
            if row["code"] not in known
        ]
        if added:
            session.add_all(added)
            session.commit()
    return len(added)


def init_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    Base.metadata.create_all(engine)
    seed_airports()
    with engine.begin() as conn:
        cols = conn.execute(text("PRAGMA table_info(price_history)")).fetchall()
        names = {c[1] for c in cols}
        if "booking_url" not in names:
            conn.execute(text("ALTER TABLE price_history ADD COLUMN booking_url TEXT"))
        # Older scanners stored only a price. Give every historical row the same
        # stable Google Flights route/date link used by current scanners so DB,
        # API and UI consumers all observe the same contract.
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
        cols = conn.execute(text("PRAGMA table_info(chat_messages)")).fetchall()
        names = {c[1] for c in cols}
        if names and "session_id" not in names:
            conn.execute(text("ALTER TABLE chat_messages ADD COLUMN session_id VARCHAR"))
        if names:
            # session 機制上線前的舊訊息全部歸入 'default'
            conn.execute(text(
                "UPDATE chat_messages SET session_id = 'default' WHERE session_id IS NULL"
            ))
        cols = conn.execute(text("PRAGMA table_info(tracked_flights)")).fetchall()
        names = {c[1] for c in cols}
        if "board" not in names:
            conn.execute(text("ALTER TABLE tracked_flights ADD COLUMN board VARCHAR DEFAULT '全年'"))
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
        conn.execute(text(
            """
            UPDATE tracked_flights
               SET board = '聖殿節追蹤'
             WHERE date = '2026-12-19'
               AND return_date = '2027-01-03'
            """
        ))
        conn.execute(text(
            """
            UPDATE tracked_flights
               SET board = '過年'
             WHERE return_date IS NOT NULL
               AND date BETWEEN '2027-01-01' AND '2027-02-28'
               AND NOT (date = '2026-12-19' AND return_date = '2027-01-03')
            """
        ))

        # 把原本寫死在 ui/index.html TREND_SCOPES 裡的窗口搬進 DB，這樣它們才跟
        # 追蹤看板一樣能改名、能刪。只在表是空的時候塞一次 —— 使用者刪掉「春節
        # 窗口」之後不該每次啟動又自己長回來。
        existing = conn.execute(text("SELECT COUNT(*) FROM scan_windows")).scalar()
        if not existing:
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
                        "sort": 10, "builtin": 0, "now": _utcnow(),
                    },
                    {
                        "id": "year", "name": "未來一年", "kind": "rolling",
                        "start": None, "end": None, "days": 365,
                        "copy": "掃描未來一整年每一天的最低票價（Google 實際供給約 10 個月），"
                                "找出全年最值得出手的出發日與目的地。",
                        "sort": 20, "builtin": 1, "now": _utcnow(),
                    },
                ],
            )


def get_session() -> Session:
    return Session(engine)
