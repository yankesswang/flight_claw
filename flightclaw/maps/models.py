"""地圖資料的落地：地點快取、路線快取、呼叫紀錄。

三張表都是為了同一件事：**讓修改行程不用重新付錢。**

Google 直連按 element 與 FieldMask 計價，Composio 按呼叫次數計價 —— 兩種計價方式
都會被「使用者調了一下順序」這個動作打爆，如果每次都重查的話。行程裡的地點不會
自己移動，所以 (A→B, WALK) 這對值算一次就永遠有效。

`MapsCallLog` 存的是帳單，不是除錯訊息。使用者改需求的成本必須看得見，否則沒有人
會知道「多待一天」比「換一家午餐」貴一個數量級。
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import DateTime, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

try:
    from ..database import Base
except ImportError:  # loaded via sys.path, which is how every entry point runs
    from database import Base


def _utcnow():
    return datetime.now(timezone.utc)


class MapsPlaceCache(Base):
    """一個地點的完整搜尋結果，原樣存著。

    存整包而不是存欄位：接下來要什麼欄位還不知道（M2 只用座標與營業時間，M3 的
    住宿配對要用到 rating），而重新去要一次欄位是要付錢的。
    """

    __tablename__ = "maps_place_cache"

    place_id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str | None] = mapped_column(String, nullable=True)
    address: Mapped[str | None] = mapped_column(String, nullable=True)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    language: Mapped[str | None] = mapped_column(String, nullable=True)
    payload_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)


class MapsRouteCache(Base):
    """兩點之間、某一種交通方式的時間與距離。

    key 是座標四捨五入到小數五位（約 1 公尺）加上 mode。四捨五入是必要的：
    同一個景點從搜尋結果拿到的座標和從快取拿到的可能差在第 12 位，不對齊的話
    每次都是 cache miss，而 cache miss 就是帳單。
    """

    __tablename__ = "maps_route_cache"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    travel_mode: Mapped[str] = mapped_column(String, nullable=False)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    distance_meters: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # ROUTE_EXISTS | ROUTE_NOT_FOUND —— 查不到也要存。
    # 不存的話，每次重排都會為了同一個「這裡沒有路」再付一次錢。
    condition: Mapped[str | None] = mapped_column(String, nullable=True)
    polyline: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)


class MapsPhotoCache(Base):
    """一張照片解出來的可載入網址。

    Google 的 photoUri 會過期，但**不知道多久**。原本放在行程內記憶體、給 45 分鐘
    TTL —— 結果是每次重開頁面都要為同一批照片重打一輪（一份 8 天行程 16 張，
    16 次計費呼叫，只為了畫同一個畫面）。

    所以落地，TTL 拉到 6 天，過期的風險交給前端：`<img onerror>` 會帶 refresh
    重解一次。**最壞的情況是一張圖閃一下就自己好了**，換來的是重看行程不用再付錢。
    賭錯的代價比賭對的收益小很多，這種時候就該賭。
    """

    __tablename__ = "maps_photo_cache"

    photo_name: Mapped[str] = mapped_column(String, primary_key=True)
    max_width: Mapped[int] = mapped_column(Integer, default=900)
    uri: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)


class MapsCallLog(Base):
    """一次計費呼叫。這是帳單，給人看的。"""

    __tablename__ = "maps_call_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)
    trip_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    endpoint: Mapped[str] = mapped_column(String, nullable=False)
    # 矩陣按 element 計價，所以次數不等於成本。
    elements: Mapped[int] = mapped_column(Integer, default=1)
    ok: Mapped[int] = mapped_column(Integer, default=1)
    error: Mapped[str | None] = mapped_column(String, nullable=True)
