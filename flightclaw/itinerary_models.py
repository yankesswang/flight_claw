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
    # stay | airport | custom | none
    start_anchor_kind: Mapped[str] = mapped_column(String, default="none")
    start_anchor_name: Mapped[str | None] = mapped_column(String, nullable=True)
    start_anchor_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    start_anchor_lon: Mapped[float | None] = mapped_column(Float, nullable=True)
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
