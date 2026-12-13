"""當地行程的資料表：一天、一個點、兩點之間。

跟 `trip_models.py` 分開的理由跟它當初從 `database.py` 分出來一樣 —— 這裡掛的是
另一個概念。`Trip` 回答「這趟什麼時候去、總共多少錢」，這三張表回答「10/14 早上
九點半人在哪」。前者是一列，後者是一份會被反覆改的文件。

**行程是文件，不是訊息。** 這個決定撐起整個 agent loop：模型產出的是對這些表的
patch，不是一段重寫的散文。整份重寫有三個後果，每一個都足以讓功能沒人用 ——
使用者手動釘的點被沖掉、已經查過的地點再查一次（M2 之後那是真金白銀）、
而且每次結果都不一樣所以永遠收斂不了。

`locked` 是讓上面那句話成立的欄位，跟 `TripChecklistItem.auto` 是同一個機制：
生成式的東西改到第三次就沒用了，除非它知道哪些不是它產的。

M1 只建這三張表。`PlaceCache` / `MapsCallLog` 屬於接上 Google 的 M2，現在建等於
留三張永遠是空的表在 schema 裡，讓人以為功能已經在了。
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

try:
    from .database import Base
except ImportError:  # loaded via sys.path, which is how every entry point runs
    from database import Base


def _utcnow():
    return datetime.now(timezone.utc)


class ItineraryDay(Base):
    """一天。

    `window_start` / `window_end` 是使用者對這一天的耐受度，不是營業時間 ——
    帶小孩的一天到 18:00 就該結束，排到 21:00 的行程對他來說是錯的，即使每個
    景點都還開著。裝箱用的是這兩個數字。

    `start_anchor_*` 是這天從哪裡出發。住宿定了就是住宿，抵達日是機場。都沒有
    的時候留空，排程改用「目前排最前面的那個點」當起點 —— 不去猜一個座標，
    因為猜錯的起點會讓整天的順序都跟著錯。
    """

    __tablename__ = "itinerary_days"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trip_id: Mapped[str] = mapped_column(String, ForeignKey("trips.id", ondelete="CASCADE"),
                                         nullable=False, index=True)
    day_index: Mapped[int] = mapped_column(Integer, nullable=False)
    date: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    # stay | booked | city | airport | custom | none
    # booked = 從 trip_stays 同步來的；airport / custom 是手動指定，同步不會蓋掉。
    start_anchor_kind: Mapped[str] = mapped_column(String, default="none")
    start_anchor_name: Mapped[str | None] = mapped_column(String, nullable=True)
    start_anchor_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    start_anchor_lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 這天晚上回哪裡睡。只有換飯店的那天跟起點不同（早上從大阪退房、晚上住京都）；
    # 其他天留空，排程就照舊把「回住宿」算回起點。由 `trip_bookings.sync_anchors`
    # 依 trip_stays 寫入，跟 start_anchor 同一個來源。
    end_anchor_name: Mapped[str | None] = mapped_column(String, nullable=True)
    end_anchor_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    end_anchor_lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    window_start: Mapped[str] = mapped_column(String, default="09:00")
    window_end: Mapped[str] = mapped_column(String, default="21:00")
    # 使用者對這天的備註（「這天下雨」「小孩要午睡」）。M1 只顯示，M2 進 prompt。
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 這一天在哪一區，以及那一區離基地多遠。**沒有這個欄位，一趟十五天的京都
    # 行程會十五天都在京都市內** —— 模型每天各挑三個點，沒有人（也沒有一段程式）
    # 站在整趟旅程的高度問「這幾天要不要出遠門」。
    # 存 JSON 而不是開四個欄位：這裡沒有任何查詢會按區域過濾，它是規劃時的
    # 決策紀錄加上畫面上的標籤。
    #   {"name": "奈良", "kind": "excursion", "query": "奈良 東大寺",
    #    "one_way_min": 47, "hub": {...}, "why": "...", "basis": "google"}
    area_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 這天的節奏：relaxed / normal / packed。決定停留係數、門口緩衝、要不要
    # 把一天填滿。存在天上而不是趟上，因為「抵達日悠閒、中間幾天緊湊」是常態。
    pace: Mapped[str | None] = mapped_column(String, nullable=True)
    # 沒有指定餐廳的那幾餐，排程留下來的時間塊。
    # 它們**不是 ItineraryItem** —— 沒有地點、不能拖、重排就重算，跟 warnings
    # 一樣是排程的產出。做成 item 的話，使用者會在清單裡看到一個沒有座標的
    # 「午餐」然後試著幫它填地址。
    holds_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 這天的時間帳：時間窗多長、車程吃掉多少、吃飯多少、還剩多少沒排。
    # 畫面上那條長條圖直接讀這個，不在前端重算 —— 重算就會跟排程分歧。
    budget_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 排程說出來的話：公休、超時、沒有座標。**要落地。**
    # 它們如果只活在 schedule_day() 的回傳值裡，使用者重新整理一次就全部消失 ——
    # 而畫面看起來完全正常，只是不再解釋任何事。一個排到公休日的行程，靜靜地
    # 長得跟排得很好的行程一模一樣。
    warnings_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class ItineraryItem(Base):
    """一個點。

    `name` 存 Google 的 `displayName` 原文，不翻譯也不音譯 —— 這是 google-maps
    skill 的第 9 條，理由很實際：追問只能用原名查回去，而且使用者到了當地要拿
    這個名字問路。

    `place_payload_json` 存整包搜尋結果。M2 之後這是重排不用重查的關鍵：改順序、
    砍一個點、換一天，都只讀這裡，一次計費呼叫都不用花。

    `status` 分四種而不是「有排 / 沒排」：
      candidate  找到了但還沒排進哪一天
      scheduled  排進去了，有時間
      overflow   這天塞不下 —— **留著**，不是刪掉
      dropped    使用者明確說不要

    overflow 要留著，因為使用者看到滿出來之後最常說的下一句是「那第三個也想去」。
    把排不下的東西悄悄丟掉，等於逼他把需求重講一次。
    """

    __tablename__ = "itinerary_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trip_id: Mapped[str] = mapped_column(String, ForeignKey("trips.id", ondelete="CASCADE"),
                                         nullable=False, index=True)
    day_index: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    status: Mapped[str] = mapped_column(String, default="candidate", index=True)
    # sight | food | shop | activity | rest | stay | transport
    kind: Mapped[str] = mapped_column(String, default="sight")
    place_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    address: Mapped[str | None] = mapped_column(String, nullable=True)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    # lunch | dinner | None。指定了餐期的餐廳，排程只會讓它落在那個時段裡 ——
    # 一家午餐店排到 10:20 去吃，跟排到一家還沒開門的店門口是同一種錯。
    meal_slot: Mapped[str | None] = mapped_column(String, nullable=True)
    planned_start: Mapped[str | None] = mapped_column(String, nullable=True)
    planned_end: Mapped[str | None] = mapped_column(String, nullable=True)
    dwell_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 七天的營業時間，排程用。沒有就是沒有 —— 不憑印象填，缺欄位時排程會說
    # 「查不到營業時間」而不是假設它開著。（skill 第 2 條）
    hours_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # google | user | llm
    source: Mapped[str] = mapped_column(String, default="user")
    locked: Mapped[int] = mapped_column(Integer, default=0)
    # 排到 overflow 的理由，原文存著。「這天塞不下」跟「排到 22:40，超過你設的
    # 21:00」是兩種訊息：後者使用者可以決定要不要把時間窗拉長，前者只能重排。
    overflow_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    # 到早了要等多久開門；照這個停留時間會不會待到打烊之後。
    wait_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    closes_before_done: Mapped[int] = mapped_column(Integer, default=0)
    place_payload_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 這個點自己的「在地資訊」定格副本，跟 place_payload_json 同一個理由 ——
    # 換順序、砍點、重排都只讀這裡，不會為了顯示又重新搜尋一次網路。
    # 真正跨行程共用、避免重複付費的快取在 WebPlaceTip（key 是 place_id）。
    web_tips_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    web_sources_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class ItineraryLeg(Base):
    """兩點之間怎麼過去。

    `duration_text` / `distance_text` 存起來而不是每次重算：skill 的第 11 條要它們
    出現在使用者眼前（「45 分」而不是「2700 秒」），而只要有一條路徑忘記格式化，
    使用者就會在畫面上看到秒數。存成什麼樣就顯示什麼樣，少一個出錯的地方。

    `basis` 是這個功能最重要的一個欄位：
      estimated  直線距離換算的估算值（M1 全部是這個）
      google     Routes API 實際算的

    估算值必須看得出來是估算值。一個「走路 12 分」如果其實是「直線 950 公尺、
    中間隔一條河」，使用者是到了現場才知道 —— 而他不會怪自己看錯，他會覺得這個
    App 在騙人。所以 UI 上估算值一律帶 ~ 與灰字說明。
    """

    __tablename__ = "itinerary_legs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trip_id: Mapped[str] = mapped_column(String, ForeignKey("trips.id", ondelete="CASCADE"),
                                         nullable=False, index=True)
    day_index: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    seq: Mapped[int] = mapped_column(Integer, default=0)
    # None = 從當天的起點錨（住宿／機場）出發
    from_item_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    to_item_id: Mapped[int] = mapped_column(Integer, nullable=False)
    travel_mode: Mapped[str] = mapped_column(String, default="WALK")
    transit_modes_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    distance_meters: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_text: Mapped[str | None] = mapped_column(String, nullable=True)
    distance_text: Mapped[str | None] = mapped_column(String, nullable=True)
    # estimated | google
    basis: Mapped[str] = mapped_column(String, default="estimated")
    polyline: Mapped[str | None] = mapped_column(Text, nullable=True)
    steps_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class ItineraryJob(Base):
    """一次「幫我排」跑到哪裡了。**一趟旅程一列，覆寫，不累積歷史。**

    為什麼需要這張表：那個 POST 現在要跑兩到三分鐘（十五天 = 1 次形狀呼叫 ＋
    15 次選點呼叫 ＋ 上百次地點查詢 ＋ 15 天的路線矩陣），而畫面上只有一句
    「這會花幾十秒」和一個轉圈圈。使用者看不出它在動、看不出還要多久、也看不出
    它是不是已經掛了 —— 而**一個卡住的請求跟一個正在做事的請求，轉圈圈長得
    一模一樣**。

    這是 `ScanJob` 的縮小版，而縮小的地方是刻意的：那張表是一個**佇列**（worker
    抽單、可取消、重開機要對帳），這裡的工作還是在請求裡跑的，這張表只負責
    「講出現在在做什麼」。做成佇列要多一個 worker、一個 job id、一套對帳，
    而它們解決的是「請求太久會斷線」——那件事還沒發生（本機、單人、兩分鐘）。
    有一天真的要斷線重連，這張表的形狀已經對了。

    `total` 一開始是 0，因為**還不知道**：要排幾個點取決於分區與車程，而那要等
    第一段跑完才知道。0 的意思是「先別畫百分比」，不是「零個」—— 前端照這個決定
    要畫確定的進度條還是不確定的跑馬燈。假的百分比比沒有百分比更糟。
    """

    __tablename__ = "itinerary_jobs"

    trip_id: Mapped[str] = mapped_column(String, ForeignKey("trips.id", ondelete="CASCADE"),
                                         primary_key=True)
    # running | done | failed
    status: Mapped[str] = mapped_column(String, default="running")
    # shape | areas | places | schedule
    phase: Mapped[str | None] = mapped_column(String, nullable=True)
    # 「第 7 天・奈良：正在查 東大寺」—— 給人看的一句話，不是狀態機的代號。
    current: Mapped[str | None] = mapped_column(String, nullable=True)
    day_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    done: Mapped[int] = mapped_column(Integer, default=0)
    total: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ItineraryVersion(Base):
    """一段編輯累積下來的結果 —— 這裡的「commit」。

    版本的邊界**不是**一次 API 呼叫，是一段編輯 session：拖一次順序、改一個備註、
    砍一個點，都只碰 `last_mutation_at`，不各自開一版 —— 逐筆入史會讓「回到之前」
    變成在幾十筆「往前一格」裡自己找，那正是版本歷史要防的事。真正封版
    （`sealed_at` 落地、`snapshot_json` 寫定）的三個時機都在 `itinerary_versions.py`：
    使用者明講「完成編輯」、閒置超過門檻之後的下一次改動、或任何「整份重寫」的
    動作前後（對準 DESIGN 第 11a 節那個「AI 重排一次把整份行程洗掉、畫面卻全綠」
    的真實事故 —— 有這一版，使用者永遠有「回到按下『幫我排』之前」的一鍵復原點）。

    `base_snapshot_json` / `snapshot_json` 各存一份**完整**快照（這個 trip 底下
    所有 day / item / leg 的原始欄位），不是 diff —— 跟 git commit 本身是完整
    樹狀物件、不是 diff 存法同一個理由：這裡的資料量小到不值得換取內容定址儲存
    的複雜度，而且用完整快照重建，不會有「重放一串 diff 卻跟中途某一步對不上」
    的風險。`message` 在封版當下比對前後兩份快照算好、落地存著 —— 理由跟
    `ItineraryDay.warnings_json` 一樣：它是這份文件的一部分，不是那一次呼叫的
    副產品，使用者重新整理一次不該讓「這個版本改了什麼」也跟著消失。

    復原（revert）語意刻意跟 `git revert` 一樣，不是 `git reset`：復原會新增
    一筆 `trigger='revert'` 的版本，`reverted_from_version_id` 指向被復原的目標，
    歷史只往前長，不倒退改寫 —— 這樣「復原」這個動作本身也留得下痕跡，而不是
    默默把使用者還沒封版的東西沖掉。
    """

    __tablename__ = "itinerary_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trip_id: Mapped[str] = mapped_column(String, ForeignKey("trips.id", ondelete="CASCADE"),
                                         nullable=False, index=True)
    # trip 內遞增，畫面顯示用（「版本 #7」）。不是 git 那種內容雜湊 —— 沒有分支、
    # 沒有合併、沒有分散式的一致性問題要對齊，整數序號已經是完整答案。
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    # edit | agent_generate | agent_schedule | revert
    trigger: Mapped[str] = mapped_column(String, default="edit")
    opened_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    last_mutation_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    # None = 還開著（正在進行中的編輯 session，尚未封版）。
    sealed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    base_snapshot_json: Mapped[str] = mapped_column(Text, nullable=False)
    snapshot_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    reverted_from_version_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class TabelogCache(Base):
    """食べログ 抓回來的東西，存著。

    對別人的網站要有禮貌：排行榜不會每小時變，區域碼更是幾乎不變。
    快取讓「一次規劃問十幾個區域」變成「第一次問，之後七天都不用再問」。

    key 的形狀是 `areas:kyoto` / `list:kyoto:A2601/A260201`，
    值是整包 JSON —— 這裡沒有任何查詢會按欄位過濾，它就是一個鍵值快取。
    """

    __tablename__ = "tabelog_cache"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    payload_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class WebPlaceTip(Base):
    """一個地點從網路搜尋整理出來的在地資訊，原樣存著。

    跟 MapsPlaceCache 是同一個理由 —— 地點不會自己移動，網路上寫過的心得也不會
    每天變，算一次就值得留著跨趟旅程共用（同一個清水寺，京都行程排十次不該查
    十次）。`ItineraryItem.web_tips_json` 是某一個行程項目自己的定格副本，這裡
    才是真正省錢的那一層。

    key 用 place_id 而不是 name：同名地點在不同城市是不同的東西，Google 的
    place_id 已經唯一定位了「哪一個」。
    """

    __tablename__ = "web_place_tips"

    place_id: Mapped[str] = mapped_column(String, primary_key=True)
    tips_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    sources_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)


class RestaurantGuide(Base):
    """Curated restaurant guide entries (Michelin Bib Gourmand, CatchTable, etc.)."""

    __tablename__ = "restaurant_guides"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    source: Mapped[str] = mapped_column(String, nullable=False)
    city_code: Mapped[str] = mapped_column(String, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    name_local: Mapped[str | None] = mapped_column(String, nullable=True)
    cuisine: Mapped[str | None] = mapped_column(String, nullable=True)
    award: Mapped[str | None] = mapped_column(String, nullable=True)
    booking_difficulty: Mapped[str | None] = mapped_column(String, nullable=True)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    payload_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)


class TravelResearchCache(Base):
    """爬文＋YouTube 旅遊功課結果快取與旅程紀錄。

    7 天內相同目的地＋主題直接讀快取，避免重複打搜尋與重跑 LLM；
    同時用 trip_id 索引，讓使用者重開行程頁時可直接翻回先前爬好的功課清單。
    """

    __tablename__ = "travel_research_cache"

    cache_key: Mapped[str] = mapped_column(String, primary_key=True)
    trip_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    query: Mapped[str] = mapped_column(String, nullable=False)
    category: Mapped[str] = mapped_column(String, default="all")
    payload_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)
