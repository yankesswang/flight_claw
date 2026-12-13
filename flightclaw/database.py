"""SQLAlchemy database models for FlightClaw."""

import csv
import os
from datetime import datetime, timezone

from sqlalchemy import (
    Column, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint,
    create_engine, event,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship

try:
    from .migrations import run_migrations
except ImportError:  # loaded via sys.path, which is how every entry point runs
    from migrations import run_migrations

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
DB_PATH = os.path.join(DATA_DIR, "flights.db")
AIRPORTS_CSV = os.path.join(DATA_DIR, "airports.csv")
CITIES_CSV = os.path.join(DATA_DIR, "cities.csv")
STAY_AREAS_CSV = os.path.join(DATA_DIR, "stay_areas.csv")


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


class FlightWatch(Base):
    """Instance-local targeted/discovery preferences, independent of scan rows."""

    __tablename__ = "flight_watches"
    id = Column(String, primary_key=True)
    spec_json = Column(Text, nullable=False)
    created_at = Column(DateTime, default=_utcnow)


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
    """One observed price, with enough provenance to judge whether to trust it.

    `best_price` is the raw figure Google returned, in `currency` — the two
    belong together. `price_twd` / `fx_rate` freeze the conversion at capture
    time so a fare observed six months ago is not silently re-priced at
    today's rate, and `source` says which path produced it (a live user
    search, the nightly scan, a cached fallback), which is the difference
    between "this is the price" and "this was the price two days ago".
    """

    __tablename__ = "price_history"

    id = Column(Integer, primary_key=True, autoincrement=True)
    flight_id = Column(String, ForeignKey("tracked_flights.id"), nullable=False)
    timestamp = Column(DateTime, default=_utcnow)
    best_price = Column(Float, nullable=True)
    airline = Column(String, nullable=True)
    booking_url = Column(String, nullable=True)
    # Currency `best_price` is denominated in, as detected from the response.
    currency = Column(String, nullable=True)
    # TWD value at capture time, plus the rate and where that rate came from
    # ("live" = open.er-api.com, "fallback" = the hardcoded table, "stale" =
    # a cached rate served past its TTL because the refresh failed).
    price_twd = Column(Float, nullable=True)
    fx_rate = Column(Float, nullable=True)
    fx_source = Column(String, nullable=True)
    # live_search | daily_check | scan | manual_refresh | legacy
    source = Column(String, nullable=True)
    # Which quote actually won when an airline's own site was cross-checked
    # against Google: google_flights (default/unset) | tigerair_official |
    # airasia_official. `source` above still says *which pipeline stage* ran
    # this refresh; this says *whose number* it ended up being — the two are
    # independent (a daily_check row can still be won by tigerair_official).
    # See flightclaw/scripts/official_price_check.py.
    price_provider = Column(String, nullable=True)
    # Round trips are priced as 去程單程 + 回程單程 (see scan_ops._refresh_round_trip),
    # and `best_price` above is only the sum. This keeps the two halves —
    # {"outbound": {...}, "return": {...}}, each with its own TWD price,
    # airline, provider, flight numbers/times and a one-way booking link — so
    # the drawer can say "去程 NT$7,200 虎航 / 回程 NT$7,190 Jin Air" instead of
    # one number with an "A / B" airline string. NULL on one-way rows and on
    # rows written before this existed. Shape: scan_ops.leg_detail().
    legs_json = Column(Text, nullable=True)

    flight = relationship("TrackedFlight", back_populates="price_history")


class City(Base):
    """The place you actually sleep — one level above the airport.

    Flights are keyed on airports; accommodation is not. NRT and HND are two
    airports and one hotel market, and CTS is in Chitose while every traveller
    stays in Sapporo. Without this layer a stay search either runs twice for
    Tokyo or centres its radius on an airport 60 km from the city.

    `code` is the IATA metropolitan-area code where one exists (TYO/OSA/SEL/
    PAR/LON/NYC/SPK…), otherwise the airport's own code — a real standard
    rather than an invented taxonomy. `lat`/`lon` are the **city centre**, not
    the airport: they are what stay radii and walking distances are measured
    from. Seeded from data/cities.csv.
    """

    __tablename__ = "cities"

    code: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    name_en: Mapped[str | None] = mapped_column(String, nullable=True)
    country: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    region: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    # IANA zone. Check-in dates and 「免費取消剩 N 天」 are local facts; counting
    # them in UTC is off by a day for half the world for part of every day.
    tz: Mapped[str | None] = mapped_column(String, nullable=True)


class StayArea(Base):
    """A named neighbourhood people actually book in ("難波", "梅田").

    Deliberately hand-curated data rather than anything derived: 難波 and
    心齋橋 overlap on a map but are one area to a traveller, while 上野 and
    淺草 are close together yet different answers to "do I have to drag a
    suitcase". That is travel knowledge, not geography, so it cannot be
    computed — but it *can* be stored, which turns 「走到車站十分鐘內」 into a
    query instead of a reading of the hotel's own marketing copy.

    Seeded from data/stay_areas.csv; `id` is "CITY:slug" (OSA:namba).
    """

    __tablename__ = "stay_areas"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    city_code: Mapped[str] = mapped_column(String, ForeignKey("cities.code"),
                                           nullable=False, index=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    name_en: Mapped[str | None] = mapped_column(String, nullable=True)
    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lon: Mapped[float] = mapped_column(Float, nullable=False)
    # How far out still counts as "in this area", in metres.
    radius_m: Mapped[int] = mapped_column(Integer, default=1000)
    hub_station: Mapped[str | None] = mapped_column(String, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=100)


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
    # Which city you actually sleep in. Not always the airport's own town: CTS
    # is Chitose but nobody stays there, and NRT/HND are one hotel market.
    # Accommodation is a city-level fact, so every stay lookup goes through here.
    city_code: Mapped[str | None] = mapped_column(String, ForeignKey("cities.code"),
                                                  nullable=True, index=True)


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


class ScanJob(Base):
    """One background scan/refresh task, queued in the DB rather than in RAM.

    「刷新所有價格」used to run inline in the request: the browser held an HTTP
    connection open for one Google Flights round-trip per tracked route, so a
    dozen routes meant a minute of spinner and any proxy in front would time
    out first. Now the request only writes a row here and returns the id; a
    single worker thread drains the queue and the UI polls this table.

    Being a table rather than an in-process queue buys two things a personal
    install actually needs: a restart mid-scan leaves a visible `running` row
    to reconcile instead of a silent disappearance, and duplicate protection
    is a query rather than a lock — see jobs.active_job().
    """

    __tablename__ = "scan_jobs"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    # refresh_all | refresh_board | refresh_flight
    kind: Mapped[str] = mapped_column(String, nullable=False, index=True)
    # queued | running | done | failed | cancelled
    status: Mapped[str] = mapped_column(String, nullable=False, default="queued", index=True)
    params_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    total: Mapped[int] = mapped_column(Integer, default=0)
    done: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    skipped: Mapped[int] = mapped_column(Integer, default=0)
    # Human-readable "what is it doing right now" — e.g. "TPE → NRT 2026-12-19".
    current: Mapped[str | None] = mapped_column(String, nullable=True)
    # Cooperative cancellation: the worker checks this between routes, so a
    # cancel takes effect after the in-flight request rather than killing it.
    cancel_requested: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # [{flight_id, route, category, message}] for the failures pane
    errors_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class JobRun(Base):
    """Completion record for a *scheduled* job (daily check, nightly scan).

    Schedule state used to live in three places that never agreed: launchd
    plists, shell logs under logs/, and a grep-based scan_status.sh. None of
    them was readable from the app, so the UI could not answer "did last
    night's scan finish?". Every scheduled entry point now writes one row here
    when it ends, and the system status page reads only this table.
    """

    __tablename__ = "job_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # daily_check | rolling_scan | backup | manual_refresh
    kind: Mapped[str] = mapped_column(String, nullable=False, index=True)
    status: Mapped[str] = mapped_column(String, nullable=False)  # ok | partial | failed
    started_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ok_count: Mapped[int] = mapped_column(Integer, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, default=0)
    rate_limited_count: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # [{flight_id, route, category, message}] — feeds 「重跑失敗項目」
    failures_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    meta_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class SourceHealth(Base):
    """Rolling health of one price source, so a dead source is visible not silent.

    Failure counts were previously only observable by grepping the scan log for
    "HTTP Error 429". A source that is being soft-blocked looks exactly like a
    route with no flights on sale, which is the single most misleading thing
    this app can show you — hence `last_category`, which keeps those apart.
    """

    __tablename__ = "source_health"

    name: Mapped[str] = mapped_column(String, primary_key=True)
    ok_count: Mapped[int] = mapped_column(Integer, default=0)
    fail_count: Mapped[int] = mapped_column(Integer, default=0)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_fail_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # rate_limited | connection | no_flights | not_on_sale | invalid_price | error
    last_category: Mapped[str | None] = mapped_column(String, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Set after a streak of hard failures; the scan skips the source until then.
    paused_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class AlertRule(Base):
    """Per-route notification conditions.

    These were module constants in scripts/daily_check.py (drop ≥ 8%, BUY_NOW
    always fires, target always fires) — one global policy for every route,
    editable only by editing Python. A route watched for a specific fare wants
    「低於目標價才吵我」; a speculative one wants 「新低就說」. Same table also
    carries `paused` and `auto_archive`, which is what stops a departed flight
    from notifying forever.
    """

    __tablename__ = "alert_rules"

    flight_id: Mapped[str] = mapped_column(
        String, ForeignKey("tracked_flights.id", ondelete="CASCADE"), primary_key=True
    )
    on_target: Mapped[int] = mapped_column(Integer, default=1)
    # None = disabled. Percentage drop vs the previous observation.
    # Deliberately no column default: a Python-side default is re-applied at
    # INSERT when the attribute is None, which silently undid "turn this
    # condition off" on a rule row created in the same session. New rules get
    # their starting values from alerts.DEFAULTS instead.
    on_drop_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    on_new_low: Mapped[int] = mapped_column(Integer, default=0)
    on_buy_now: Mapped[int] = mapped_column(Integer, default=1)
    # Hard ceiling on notifications per calendar day for this route.
    max_per_day: Mapped[int] = mapped_column(Integer, default=1)
    paused: Mapped[int] = mapped_column(Integer, default=0)
    # Stop scanning + notifying once the departure date has passed.
    auto_archive: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class AlertLog(Base):
    """Every notification actually sent, which is what enforces max_per_day.

    Replaces data/alert_state.json: a single JSON blob could answer "what tier
    did we last alert" but not "how many times today", and it was invisible to
    the UI. A table answers both and survives a restore alongside the rest of
    the data.
    """

    __tablename__ = "alert_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # Subject of the alert. Named flight_id for history: it also holds a
    # StayTrack id when kind='stay'. One shared table because 「今天吵了你幾次」
    # is a question about the channel, not about flights — splitting it would
    # let the digest quietly double its own volume when stays shipped.
    flight_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String, default="flight", index=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)
    tier: Mapped[int] = mapped_column(Integer, default=0)
    tag: Mapped[str | None] = mapped_column(String, nullable=True)
    price: Mapped[float | None] = mapped_column(Float, nullable=True)
    # True when the transport accepted it; False rows are the delivery failures
    # surfaced on the status page.
    delivered: Mapped[int] = mapped_column(Integer, default=1)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)



class StayProfile(Base):
    """What "suitable" means to this user, as a spec rather than 20 columns.

    Same call as the watch spec: a JSON document keeps must / nice / avoid as
    three separate buckets, which matters because 「沒有早餐就不要」 and
    「有早餐比較好」 are different statements — folding them into one weighted
    field filters out the right answer.
    """

    __tablename__ = "stay_profiles"

    name: Mapped[str] = mapped_column(String, primary_key=True)
    spec_json: Mapped[str] = mapped_column(Text, nullable=False)
    is_default: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class StayProperty(Base):
    """One hotel, independent of any date — the identity a price line needs.

    A history of "cheapest in Osaka" measures a different building every night,
    so its trend line tracks supply mix rather than price. Pinning a property
    is what makes 漲跌／新低／買點 mean anything at all.
    """

    __tablename__ = "stay_properties"

    # "{provider}:{provider_id}" — the same hotel from two providers is two
    # rows on purpose: their prices are not comparable (see §1.4 tax/refund).
    id: Mapped[str] = mapped_column(String, primary_key=True)
    provider: Mapped[str] = mapped_column(String, nullable=False, index=True)
    provider_id: Mapped[str] = mapped_column(String, nullable=False)
    city_code: Mapped[str] = mapped_column(String, ForeignKey("cities.code"),
                                           nullable=False, index=True)
    area_id: Mapped[str | None] = mapped_column(String, ForeignKey("stay_areas.id"),
                                                nullable=True, index=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    name_en: Mapped[str | None] = mapped_column(String, nullable=True)
    stars: Mapped[float | None] = mapped_column(Float, nullable=True)
    rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    review_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Minutes on foot to the area's hub station, computed from coordinates.
    walk_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    deep_link: Mapped[str | None] = mapped_column(Text, nullable=True)
    photo_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    brand_tier: Mapped[str | None] = mapped_column(String, nullable=True)
    opened_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    renovated_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    room_sqm: Mapped[float | None] = mapped_column(Float, nullable=True)
    canonical_key: Mapped[str | None] = mapped_column(String, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class StayPropertyContent(Base):
    """Rich page content for one property — photo gallery, guest review quotes,
    description, address.

    Separate from StayProperty because the two move on different clocks:
    identity fields refresh on every search hit, while a gallery and reviews
    are fetched on demand (one scrape ≈ 40s) and are fine being weeks old.
    Keeping them apart also keeps the hot search path from dragging kilobytes
    of JSON through every candidate row.
    """

    __tablename__ = "stay_property_content"

    property_id: Mapped[str] = mapped_column(
        String, ForeignKey("stay_properties.id", ondelete="CASCADE"), primary_key=True)
    address: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    images_json: Mapped[str | None] = mapped_column(Text, nullable=True)   # JSON list of URLs
    reviews_json: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON list of quotes
    rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    review_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    aspect_scores_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    red_flags_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    vlm_interior_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    amenities_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class StayPropertyQuote(Base):
    """One observed nightly price for one property on one stay.

    The four booking-condition columns are the point of this table, not
    metadata. Tax-inclusive vs not, refundable vs not — the gap between them is
    routinely larger than the drop being tracked, so comparing across them
    manufactures a 「可改訂」 that loses the user money when they act on it.
    Comparisons and alerts only ever run between rows that agree on these.
    """

    __tablename__ = "stay_property_quotes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String, ForeignKey("stay_properties.id"),
                                             nullable=False, index=True)
    checkin: Mapped[str] = mapped_column(String, nullable=False, index=True)
    nights: Mapped[int] = mapped_column(Integer, nullable=False)
    adults: Mapped[int] = mapped_column(Integer, default=2)
    rooms: Mapped[int] = mapped_column(Integer, default=1)
    room_type: Mapped[str | None] = mapped_column(String, nullable=True)
    # Per night, in `currency`. Total = price * nights * rooms.
    price: Mapped[float | None] = mapped_column(Float, nullable=True)
    currency: Mapped[str | None] = mapped_column(String, nullable=True)
    price_twd: Mapped[float | None] = mapped_column(Float, nullable=True)
    fx_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    fx_source: Mapped[str | None] = mapped_column(String, nullable=True)
    tax_included: Mapped[int | None] = mapped_column(Integer, nullable=True)
    refundable: Mapped[int | None] = mapped_column(Integer, nullable=True)
    free_cancel_until: Mapped[str | None] = mapped_column(String, nullable=True)
    breakfast: Mapped[int | None] = mapped_column(Integer, nullable=True)
    smoking: Mapped[str | None] = mapped_column(String, nullable=True)
    bed_type: Mapped[str | None] = mapped_column(String, nullable=True)
    bath_type: Mapped[str | None] = mapped_column(String, nullable=True)
    terms_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    day_bucket: Mapped[str | None] = mapped_column(String, default="all")
    provider: Mapped[str | None] = mapped_column(String, nullable=True)
    # live_search | stay_check | manual_refresh
    source: Mapped[str | None] = mapped_column(String, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)


class StayQuote(Base):
    """A price *band* for a city/area/date, not a minimum.

    「大阪 2/4 最低價 NT$450」 is true and useless — it is one bunk in a hostel.
    A city on a date is a supply curve, so the unit that carries meaning is a
    percentile band over a constrained set (`tier_key` = 3★+ · 8.0+ · double),
    which is also what makes two dates comparable: without the constraint, a
    20% swing may only mean the cheap hostels sold out.
    """

    __tablename__ = "stay_quotes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    city_code: Mapped[str] = mapped_column(String, nullable=False, index=True)
    area_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    checkin: Mapped[str] = mapped_column(String, nullable=False, index=True)
    nights: Mapped[int] = mapped_column(Integer, nullable=False)
    adults: Mapped[int] = mapped_column(Integer, default=2)
    tier_key: Mapped[str] = mapped_column(String, nullable=False)
    p25: Mapped[float | None] = mapped_column(Float, nullable=True)
    p50: Mapped[float | None] = mapped_column(Float, nullable=True)
    p75: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Below MIN_BAND_SAMPLES the band is stored but never drawn — a percentile
    # over four hotels is a shape the data cannot support.
    sample_count: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str | None] = mapped_column(String, nullable=True)
    p50_twd: Mapped[float | None] = mapped_column(Float, nullable=True)
    fx_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    fx_source: Mapped[str | None] = mapped_column(String, nullable=True)
    provider: Mapped[str | None] = mapped_column(String, nullable=True)
    day_bucket: Mapped[str | None] = mapped_column(String, default="all")
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)


class StayTrack(Base):
    """A user's stay intent: pin one property, or watch one area's band.

    `flight_id` is where the total-cost feature lives. A stay bound to a
    tracked flight shares its (dest, depart, return), so the trip renders as
    one number instead of two unrelated ones.
    """

    __tablename__ = "stay_tracks"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    # property | band
    kind: Mapped[str] = mapped_column(String, nullable=False, index=True)
    city_code: Mapped[str] = mapped_column(String, nullable=False, index=True)
    area_id: Mapped[str | None] = mapped_column(String, nullable=True)
    property_id: Mapped[str | None] = mapped_column(String, ForeignKey("stay_properties.id"),
                                                    nullable=True, index=True)
    checkin: Mapped[str] = mapped_column(String, nullable=False)
    checkout: Mapped[str] = mapped_column(String, nullable=False)
    adults: Mapped[int] = mapped_column(Integer, default=2)
    rooms: Mapped[int] = mapped_column(Integer, default=1)
    tier_key: Mapped[str | None] = mapped_column(String, nullable=True)
    profile_name: Mapped[str | None] = mapped_column(String, nullable=True)
    target_nightly: Mapped[float | None] = mapped_column(Float, nullable=True)
    board: Mapped[str] = mapped_column(String, default="住宿")
    flight_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    paused: Mapped[int] = mapped_column(Integer, default=0)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class StayBooking(Base):
    """What the user actually booked, at what price, cancellable until when.

    Without this row the highest-value thing this feature can do is impossible:
    a flight's BUY_NOW is terminal, but a refundable hotel means the right move
    is usually 「先訂起來鎖住上限，跌了再改訂」. `free_cancel_until` is a second
    clock — it arrives before the departure date and it is the one to act on.
    """

    __tablename__ = "stay_bookings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    stay_track_id: Mapped[str] = mapped_column(String, ForeignKey("stay_tracks.id",
                                               ondelete="CASCADE"), nullable=False, index=True)
    property_id: Mapped[str | None] = mapped_column(String, nullable=True)
    room_type: Mapped[str | None] = mapped_column(String, nullable=True)
    # Per night, as booked. Compared only against quotes with matching terms.
    booked_price: Mapped[float] = mapped_column(Float, nullable=False)
    currency: Mapped[str | None] = mapped_column(String, nullable=True)
    booked_twd: Mapped[float | None] = mapped_column(Float, nullable=True)
    tax_included: Mapped[int | None] = mapped_column(Integer, nullable=True)
    breakfast: Mapped[int | None] = mapped_column(Integer, nullable=True)
    free_cancel_until: Mapped[str | None] = mapped_column(String, nullable=True)
    confirmation_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    platform: Mapped[str | None] = mapped_column(String, nullable=True)
    booked_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class StayAlertRule(Base):
    """Per-stay notification conditions, mirroring alert_rules.

    A separate table rather than a `kind` column on alert_rules: that table's
    primary key is flight_id with an FK cascade to tracked_flights, so widening
    it would mean rewriting a shipped migration. The columns are deliberately
    near-identical so the UI can reuse one editor.
    """

    __tablename__ = "stay_alert_rules"

    stay_track_id: Mapped[str] = mapped_column(
        String, ForeignKey("stay_tracks.id", ondelete="CASCADE"), primary_key=True
    )
    on_target: Mapped[int] = mapped_column(Integer, default=1)
    on_drop_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    on_new_low: Mapped[int] = mapped_column(Integer, default=0)
    # The two stay-only conditions, and the reason this feature earns its keep.
    on_rebook: Mapped[int] = mapped_column(Integer, default=1)
    on_cancel_deadline: Mapped[int] = mapped_column(Integer, default=1)
    max_per_day: Mapped[int] = mapped_column(Integer, default=1)
    paused: Mapped[int] = mapped_column(Integer, default=0)
    auto_archive: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)



class TrackedCurrency(Base):
    """一組要盯的貨幣對 —— 「這趟旅行的錢，現在換划不划算」。

    機票與住宿都已經是「觀測 → 歷史 → 現在算便宜嗎」的形狀，但整趟花費裡有一段
    完全沒被追蹤：**匯率**。一趟東京 20 萬日圓的行程，0.21 換到 0.195 就是
    NT$3,000 的價差 —— 比大多數搶到的機票折扣還大，而且是在按下訂票之前就能決定
    的事。fx.py 只回答「現在多少」，答不了「現在算便宜嗎」，因為它沒有歷史。

    `base` 是你要買的外幣（JPY），`quote` 是你付出去的錢（TWD），`rate` 一律是
    「1 base = ? quote」。方向固定成這個，是因為使用者的問題永遠是同一句：
    「現在換日圓划算嗎」—— 數字愈小愈划算，整個模組不必再處理反向。

    通知條件內嵌在這一列而不是另開 fx_alert_rules：alert_rules 會分家是因為它的
    主鍵綁死 tracked_flights 的外鍵（見 StayAlertRule 的註解），這裡沒有那個包袱。
    欄位名刻意跟 alert_rules 對齊，UI 才能沿用同一套「什麼時候吵我」的心智模型。
    """

    __tablename__ = "tracked_currencies"

    # "JPY/TWD"。用貨幣對本身當主鍵：同一組貨幣重複追蹤沒有意義，這樣連去重
    # 都不必寫。
    id: Mapped[str] = mapped_column(String, primary_key=True)
    base: Mapped[str] = mapped_column(String, nullable=False)
    quote: Mapped[str] = mapped_column(String, nullable=False)
    label: Mapped[str | None] = mapped_column(String, nullable=True)
    # 低於這個匯率就值得換（買外幣的方向）。
    target_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 這趟預計要換多少 base 幣。有這個數字，「便宜 2%」才會變成「省 NT$3,100」——
    # 百分比說服不了人掏錢，金額可以。
    budget_amount: Mapped[float | None] = mapped_column(Float, nullable=True)

    # ---- 通知條件（命名對齊 alert_rules）----
    on_target: Mapped[int] = mapped_column(Integer, default=1)
    # None = 關閉。與前一次觀測相比的跌幅（%）。
    on_drop_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    on_new_low: Mapped[int] = mapped_column(Integer, default=0)
    # 落在近一年最低的 N% 區間就通知。匯率沒有「出發日」這種截止點，
    # 所以取代 on_buy_now 的是這個百分位門檻。
    on_cheap_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_per_day: Mapped[int] = mapped_column(Integer, default=1)
    paused: Mapped[int] = mapped_column(Integer, default=0)

    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class FxRateHistory(Base):
    """一天一列的匯率收盤價，這個功能的全部價值都在這張表。

    刻意是**日**而不是每次抓就寫一列：匯率一天內的跳動對「要不要換錢」毫無意義，
    但一年 250 個交易日的分布很有意義。同一天重抓就覆蓋（見 fx_track.upsert），
    所以手動刷新十次不會把當天的權重灌成十倍，百分位也就不會被自己的按鈕污染。

    `source` 跟 price_history.fx_source 是同一種東西、同一個理由：一列回填來的
    Yahoo 收盤價、一列今天抓到的即時價、一列從 TWD 表換算出來的交叉匯率，數字
    長得一模一樣，可信度並不一樣。
    """

    __tablename__ = "fx_rate_history"
    __table_args__ = (
        # 同一天同一組貨幣只有一列 —— 這是 upsert 的依據，也是百分位不被灌水的保證。
        UniqueConstraint("pair", "date", name="uq_fx_rate_pair_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pair: Mapped[str] = mapped_column(String, nullable=False, index=True)
    # YYYY-MM-DD（該匯率所屬的日子，不是抓取時間）。
    date: Mapped[str] = mapped_column(String, nullable=False, index=True)
    rate: Mapped[float] = mapped_column(Float, nullable=False)
    # yahoo | yahoo_backfill | cross | manual
    source: Mapped[str | None] = mapped_column(String, nullable=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class UserMemory(Base):
    """Long-term user persona & travel preferences across all trips."""

    __tablename__ = "user_memory"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    category: Mapped[str] = mapped_column(String, nullable=False, default="preference")
    value_json: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str | None] = mapped_column(String, default="user")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)


class FlightStatusCache(Base):
    """Cached live flight status from AeroDataBox / FlightAware adapters."""

    __tablename__ = "flight_status_cache"

    flight_key: Mapped[str] = mapped_column(String, primary_key=True)
    flight_number: Mapped[str] = mapped_column(String, nullable=False)
    flight_date: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str | None] = mapped_column(String, nullable=True)
    dep_delay_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    terminal: Mapped[str | None] = mapped_column(String, nullable=True)
    gate: Mapped[str | None] = mapped_column(String, nullable=True)
    payload_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class McpServer(Base):
    """Configured external MCP server bridge (stdio or Streamable HTTP)."""

    __tablename__ = "mcp_servers"

    name: Mapped[str] = mapped_column(String, primary_key=True)
    transport: Mapped[str] = mapped_column(String, nullable=False)
    target: Mapped[str] = mapped_column(String, nullable=False)
    args_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    env_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    enabled: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)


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
                city_code=row.get("city_code") or None,
            )
            for row in rows
            if row["code"] not in known
        ]
        if added:
            session.add_all(added)
            session.commit()
    return len(added)



def _seed_csv(path, model, key_field, build, session_known=None):
    """Insert rows from a CSV that the DB doesn't have yet. Insert-only.

    Same contract as seed_airports: a local edit to a name survives the next
    boot, and adding a row to the CSV is all it takes to add a record. The
    flip side, which is worth stating because it has surprised people: fixing
    shipped data means deleting the row first.
    """
    if not os.path.exists(path):
        return 0
    with open(path, newline="") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        return 0
    with Session(engine) as session:
        known = {k for (k,) in session.query(getattr(model, key_field)).all()}
        added = [build(row) for row in rows if row[key_field] not in known]
        if added:
            session.add_all(added)
            session.commit()
    return len(added)


def _f(value):
    return float(value) if value not in (None, "") else None


def seed_cities():
    return _seed_csv(CITIES_CSV, City, "code", lambda row: City(
        code=row["code"],
        name=row["name"],
        name_en=row.get("name_en") or None,
        country=row.get("country") or None,
        region=row.get("region") or None,
        lat=_f(row.get("lat")),
        lon=_f(row.get("lon")),
        tz=row.get("tz") or None,
    ))


def seed_stay_areas():
    return _seed_csv(STAY_AREAS_CSV, StayArea, "id", lambda row: StayArea(
        id=row["id"],
        city_code=row["city_code"],
        name=row["name"],
        name_en=row.get("name_en") or None,
        lat=float(row["lat"]),
        lon=float(row["lon"]),
        radius_m=int(row.get("radius_m") or 1000),
        hub_station=row.get("hub_station") or None,
        sort_order=int(row.get("sort_order") or 100),
    ))


def init_db():
    """Create any missing tables, seed reference data, then run migrations.

    Schema *changes* live in migrations.py and each runs exactly once — this
    function used to replay a pile of ALTER TABLE + full-table UPDATE
    statements on every process start, including the price_history backfill.
    """
    os.makedirs(DATA_DIR, exist_ok=True)
    Base.metadata.create_all(engine)
    # Order matters: airports.city_code references cities.code.
    seed_cities()
    seed_airports()
    seed_stay_areas()
    return run_migrations(engine)


def get_session() -> Session:
    return Session(engine)
