"""SQLAlchemy database models for FlightClaw."""

import csv
import os
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Float, ForeignKey, Integer, String, Text, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
DB_PATH = os.path.join(DATA_DIR, "flights.db")
AIRPORTS_CSV = os.path.join(DATA_DIR, "airports.csv")


def _utcnow():
    return datetime.now(timezone.utc)


engine = create_engine(f"sqlite:///{DB_PATH}", connect_args={"check_same_thread": False})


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


def get_session() -> Session:
    return Session(engine)
