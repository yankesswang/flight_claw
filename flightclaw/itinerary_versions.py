"""行程的版本紀錄 —— 像 git 一樣，讓「可編輯模式」的變更可以回頭。

## 核心對照

| git | 這裡 |
|---|---|
| commit（完整快照，不是 diff） | `ItineraryVersion.snapshot_json`：這個 trip 底下所有 day/item/leg 的原始欄位 |
| `git log` | `list_versions()` |
| `git diff` | 封版當下算好、落地存著的 `message`（人話，不是原始 JSON） |
| `git revert`（不是 `git reset`） | `revert()`：長出新的一版，指向目標，歷史不倒退改寫 |
| `git checkout <commit> -- <path>` | `revert(..., day_index=N)`：只復原這一天 |
| branch / merge | **不做** —— 單人編輯，沒有並行分歧要調解 |

## commit 的邊界：一段編輯，不是一次 API 呼叫

跟第 3 節「排程不能交給 LLM」是同一種判斷：如果每一次 mutation 都各開一版，
使用者拖一次順序、改一個備註就是一筆歷史，逐筆入史會讓「回到之前」變成在
幾十筆「往前一格」裡自己找。所以：

  1. 第一個 mutation 進來、且沒有開著的版本 → 開一版，`base_snapshot_json`
     存當下的狀態。
  2. 後續 mutation 只更新 `last_mutation_at`，不開新版 —— 直到封版。
  3. 封版有三個時機：使用者明講「完成編輯」（`seal()`）、下一次 mutation 進來時
     發現已經閒置超過 `IDLE_SEAL_AFTER`、或任何「整份重寫」的動作前後
     （`checkpoint()`，見下方）。

判斷閒置的機制跟 `itinerary.py` 的 `PROGRESS_STALE_SECONDS`／`ItineraryJob`
同一個理由：不需要背景 worker，下一次有人碰它的時候才順手清，這裡的資料量
本來就小，用不到佇列。

## `checkpoint()`：整份重寫動作的安全網

`generate(overwrite=True)` 會**刪掉使用者手排過的東西**（DESIGN 第 6 節），
`schedule_all` 會一次改掉每一天的順序與時間 —— 這是唯一需要「按下去之前先留一手」
的兩個地方，對準 DESIGN 第 11a 節那個真實事故：AI 重排一次把整份行程洗掉、
`status=done`、畫面全綠，使用者要到後來才發現東西不見了。`checkpoint()` 在動作
之前先封版（不讓這次動作跟使用者還沒封版的手動編輯混成同一筆歷史），動作之後
不管成功或失敗都立刻封版 —— 失敗一半也留得住已經寫進 DB 的那一半，理由跟
「行程是文件不是訊息」一樣：中斷不該讓已完成的部分連同復原點一起消失。
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from sqlalchemy import func

try:
    from .database import get_session
    from .itinerary_models import ItineraryDay, ItineraryItem, ItineraryLeg, ItineraryVersion
except ImportError:  # loaded via sys.path, which is how every entry point runs
    from database import get_session
    from itinerary_models import ItineraryDay, ItineraryItem, ItineraryLeg, ItineraryVersion

# 開著的版本閒置超過這麼久，下一次 mutation 進來時就先把它封版，當成上一段
# 編輯結束了。跟 PROGRESS_STALE_SECONDS（180 秒）不是同一個量級——那邊防的是
# 「請求本身死了」，這裡防的是「使用者真的去做別的事了」，量級是分鐘不是秒。
IDLE_SEAL_AFTER = timedelta(minutes=30)

_DAY_COLS = tuple(c.name for c in ItineraryDay.__table__.columns)
_ITEM_COLS = tuple(c.name for c in ItineraryItem.__table__.columns)
_LEG_COLS = tuple(c.name for c in ItineraryLeg.__table__.columns)
_DAY_DT_COLS = ("created_at", "updated_at")
_ITEM_DT_COLS = ("created_at", "updated_at")
_LEG_DT_COLS = ("fetched_at",)


def _utcnow():
    return datetime.now(timezone.utc)


def _aware(value):
    """SQLite 回來的 datetime 沒有時區。跟 `itinerary.py` 的 `_aware` 同一個
    理由：直接減會 TypeError，而那個 TypeError 只在「這一版放很久」的路徑上
    出現。"""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _row_dict(row, cols: tuple[str, ...]) -> dict:
    out = {}
    for c in cols:
        v = getattr(row, c)
        if isinstance(v, datetime):
            v = v.isoformat()
        out[c] = v
    return out


def _build_row(model, cols: tuple[str, ...], dt_cols: tuple[str, ...], data: dict):
    kwargs = {}
    for c in cols:
        v = data.get(c)
        if c in dt_cols and isinstance(v, str):
            v = datetime.fromisoformat(v)
        kwargs[c] = v
    return model(**kwargs)


def _snapshot(session, trip_id: str) -> dict:
    """這個 trip 目前的完整狀態：三張表的原始欄位，不經過展示用的序列化。

    不重用 `itinerary._serialize_day` / `_serialize_item`——那份是給畫面看的
    縮減欄位（`_serialize_item` 不帶 `place_payload_json`、`hours_json` 這些
    重建行程用得到、畫面不需要的東西）。版本要的是「原樣重建」，不是「原樣顯示」，
    兩者的欄位需求不一樣，混用會在某次畫面欄位調整時悄悄漏掉重建需要的資料。
    """
    days = session.query(ItineraryDay).filter(
        ItineraryDay.trip_id == trip_id).order_by(ItineraryDay.day_index).all()
    items = session.query(ItineraryItem).filter(
        ItineraryItem.trip_id == trip_id).order_by(ItineraryItem.id).all()
    legs = session.query(ItineraryLeg).filter(
        ItineraryLeg.trip_id == trip_id).order_by(ItineraryLeg.id).all()
    return {
        "days": [_row_dict(r, _DAY_COLS) for r in days],
        "items": [_row_dict(r, _ITEM_COLS) for r in items],
        "legs": [_row_dict(r, _LEG_COLS) for r in legs],
    }


def _diff_message(before: dict, after: dict) -> str:
    """自動生成的人話摘要 —— `git log` 那一行。封版當下算好、落地存著，
    理由跟 `ItineraryDay.warnings_json` 一樣：它是這份文件的一部分，不是
    那一次呼叫的副產品，使用者重新整理一次不該讓「這個版本改了什麼」也消失。

    只比對使用者看得懂、也做得了決定的欄位（有哪些點、順序、天的設定）——
    不比對 legs：那是排程的計算結果，不是使用者的決定，講「移動時間變了」
    對「要不要回到這一版」這個問題沒有幫助。
    """
    before_items = {i["id"]: i for i in before["items"]}
    after_items = {i["id"]: i for i in after["items"]}
    added_ids = after_items.keys() - before_items.keys()
    removed_ids = before_items.keys() - after_items.keys()
    kept_ids = after_items.keys() & before_items.keys()

    changed_days: set = set()
    for iid in kept_ids:
        b, a = before_items[iid], after_items[iid]
        watch = ("day_index", "sort_order", "planned_start", "status", "locked", "note",
                 "dwell_min", "meal_slot")
        if any(b.get(k) != a.get(k) for k in watch):
            changed_days.add(a["day_index"] if a["day_index"] is not None else b["day_index"])

    parts_by_day: dict = {}
    for iid in added_ids:
        it = after_items[iid]
        parts_by_day.setdefault(it["day_index"], []).append(f"新增「{it['name']}」")
    for iid in removed_ids:
        it = before_items[iid]
        parts_by_day.setdefault(it["day_index"], []).append(f"刪除「{it['name']}」")
    for day in changed_days:
        parts_by_day.setdefault(day, []).append("順序或時間調整")

    before_days = {d["day_index"]: d for d in before["days"]}
    after_days = {d["day_index"]: d for d in after["days"]}
    for idx, a in after_days.items():
        b = before_days.get(idx)
        if b is None:
            continue
        watch = ("window_start", "window_end", "note", "pace", "start_anchor_kind",
                  "start_anchor_name")
        if any(b.get(k) != a.get(k) for k in watch):
            parts_by_day.setdefault(idx, []).append("這天的時間窗或起點改了")

    if not parts_by_day:
        return "沒有偵測到內容變化"
    segments = []
    for day in sorted(parts_by_day, key=lambda x: (x is None, x)):
        label = f"Day {day}" if day is not None else "候選池"
        segments.append(f"{label}：{'、'.join(parts_by_day[day])}")
    return "；".join(segments)


def _describe(row: ItineraryVersion) -> dict:
    # `_aware()` 補回時區再 `isoformat()`，字串才會帶 `+00:00`。SQLite 回來的
    # datetime 沒有時區，裸的 `isoformat()` 會印出「看起來是本地時間」的字串——
    # 前端的 `new Date(...)` 對沒有時區標記的字串會當成瀏覽器本地時間解析，
    # 台北的瀏覽器會把 UTC 時刻多讀成快 8 小時，而畫面上的「3 分鐘前」看起來
    # 完全正常，不會有人發現。
    return {
        "seq": row.seq,
        "trigger": row.trigger,
        "opened_at": _aware(row.opened_at).isoformat() if row.opened_at else None,
        "sealed_at": _aware(row.sealed_at).isoformat() if row.sealed_at else None,
        "message": row.message,
        "reverted_from_version_id": row.reverted_from_version_id,
        "open": row.sealed_at is None,
    }


def _open(session, trip_id: str, trigger: str, snapshot: dict) -> ItineraryVersion:
    max_seq = session.query(func.max(ItineraryVersion.seq)).filter(
        ItineraryVersion.trip_id == trip_id).scalar() or 0
    now = _utcnow()
    row = ItineraryVersion(
        trip_id=trip_id, seq=max_seq + 1, trigger=trigger,
        opened_at=now, last_mutation_at=now,
        base_snapshot_json=json.dumps(snapshot, ensure_ascii=False),
    )
    session.add(row)
    session.flush()
    return row


def _seal_row(row: ItineraryVersion, snapshot: dict) -> None:
    base = json.loads(row.base_snapshot_json)
    row.snapshot_json = json.dumps(snapshot, ensure_ascii=False)
    row.message = _diff_message(base, snapshot)
    row.sealed_at = _utcnow()


def touch(trip_id: str, trigger: str = "edit") -> None:
    """每一個會改資料的動作**之前**呼叫。開新版或延續舊版，不封版 ——
    封版交給 `seal()` / `checkpoint()`。

    呼叫順序要在真正的資料改動之前，不然開版時拍下的 `base_snapshot_json`
    會已經包含這次改動，變成「這一版改了什麼」永遠是空的。
    """
    with get_session() as session:
        open_row = session.query(ItineraryVersion).filter(
            ItineraryVersion.trip_id == trip_id,
            ItineraryVersion.sealed_at.is_(None)).one_or_none()
        now = _utcnow()
        if open_row is None:
            _open(session, trip_id, trigger, _snapshot(session, trip_id))
        elif now - _aware(open_row.last_mutation_at) > IDLE_SEAL_AFTER:
            # 閒置太久：把它當成上一段編輯收尾，這次 mutation 開新的一版。
            # 兩邊的「目前狀態」是同一份 —— 閒置期間沒有人在動它。
            snapshot = _snapshot(session, trip_id)
            _seal_row(open_row, snapshot)
            _open(session, trip_id, trigger, snapshot)
        else:
            open_row.last_mutation_at = now
        session.commit()


def item_trip_id(item_id: int) -> str | None:
    """單一項目端點（`patch_item` / `move_item` / `remove_item`）不帶 trip_id，
    要 `touch()` 得先反查一次 —— 而且要在真正的修改**之前**查，順序才對。"""
    with get_session() as session:
        row = session.get(ItineraryItem, item_id)
        return row.trip_id if row is not None else None


def seal(trip_id: str, *, force: bool = False) -> dict | None:
    """封版：把目前開著的那一段編輯收成一筆歷史。

    沒有開著的版本時預設什麼都不做（沒有東西可封）。`force=True` 給
    `checkpoint()` 用：即使沒有任何 mutation 開過版，也補開一版再立刻封起來，
    確保危險動作之前一定留下一個可以回去的點——這種情況下 diff 會是空的
    （`message` 寫「沒有偵測到內容變化」），但版本本身仍然存在，讓使用者能
    靠 `trigger` 精準找到「按下這個按鈕之前」，不必在一串一般編輯的歷史裡猜。
    """
    with get_session() as session:
        open_row = session.query(ItineraryVersion).filter(
            ItineraryVersion.trip_id == trip_id,
            ItineraryVersion.sealed_at.is_(None)).one_or_none()
        if open_row is None and not force:
            return None
        snapshot = _snapshot(session, trip_id)
        if open_row is None:
            open_row = _open(session, trip_id, "edit", snapshot)
        _seal_row(open_row, snapshot)
        session.commit()
        return _describe(open_row)


@contextmanager
def checkpoint(trip_id: str, trigger: str):
    """整份重寫等級的動作用：先封版（不讓這次動作跟使用者還沒封版的手動編輯
    混成同一筆歷史），開一版新的裝這次的變更，結束時（不管成功或失敗）立刻
    封版 —— 「按下這個按鈕」永遠對應剛好一筆歷史。"""
    seal(trip_id)
    touch(trip_id, trigger)
    try:
        yield
    finally:
        seal(trip_id, force=True)


def list_versions(trip_id: str) -> list[dict]:
    """`git log`：這個 trip 的版本，新到舊。含目前開著（尚未封版）的那一筆。"""
    with get_session() as session:
        rows = session.query(ItineraryVersion).filter(
            ItineraryVersion.trip_id == trip_id).order_by(
            ItineraryVersion.seq.desc()).all()
        return [_describe(r) for r in rows]


def get_version(trip_id: str, seq: int) -> dict | None:
    """單一版本的完整快照，給唯讀預覽用。開著的那一版還沒有 `snapshot_json`，
    回目前的即時狀態當它的預覽 —— 對使用者來說「現在長什麼樣」就是它的內容。"""
    with get_session() as session:
        row = session.query(ItineraryVersion).filter(
            ItineraryVersion.trip_id == trip_id, ItineraryVersion.seq == seq).one_or_none()
        if row is None:
            return None
        snapshot = (json.loads(row.snapshot_json) if row.snapshot_json
                    else _snapshot(session, trip_id))
        return {**_describe(row), "snapshot": snapshot}


def _restore_rows(session, trip_id: str, snapshot: dict, day_index: int | None) -> None:
    if day_index is None:
        session.query(ItineraryLeg).filter(
            ItineraryLeg.trip_id == trip_id).delete(synchronize_session=False)
        session.query(ItineraryItem).filter(
            ItineraryItem.trip_id == trip_id).delete(synchronize_session=False)
        session.query(ItineraryDay).filter(
            ItineraryDay.trip_id == trip_id).delete(synchronize_session=False)
        days, items, legs = snapshot["days"], snapshot["items"], snapshot["legs"]
    else:
        target_items = [i for i in snapshot["items"] if i["day_index"] == day_index]
        target_ids = {i["id"] for i in target_items}
        current_ids = {
            iid for (iid,) in session.query(ItineraryItem.id).filter(
                ItineraryItem.trip_id == trip_id,
                ItineraryItem.day_index == day_index).all()
        }
        # 這一天現在有的、加上快照裡這一天有的 —— 兩邊的聯集才清得乾淨。少了
        # 快照那一半：使用者之後把某個點移去了別天，插回來時會撞到還留在原處
        # 的同一個 id，變成一個沒有人預期的主鍵衝突。
        clear_ids = target_ids | current_ids
        if clear_ids:
            session.query(ItineraryLeg).filter(
                ItineraryLeg.trip_id == trip_id,
                (ItineraryLeg.from_item_id.in_(clear_ids))
                | (ItineraryLeg.to_item_id.in_(clear_ids)),
            ).delete(synchronize_session=False)
            session.query(ItineraryItem).filter(
                ItineraryItem.id.in_(clear_ids)).delete(synchronize_session=False)
        session.query(ItineraryLeg).filter(
            ItineraryLeg.trip_id == trip_id,
            ItineraryLeg.day_index == day_index).delete(synchronize_session=False)
        session.query(ItineraryDay).filter(
            ItineraryDay.trip_id == trip_id,
            ItineraryDay.day_index == day_index).delete(synchronize_session=False)
        days = [d for d in snapshot["days"] if d["day_index"] == day_index]
        items = target_items
        legs = [l for l in snapshot["legs"] if l["day_index"] == day_index]

    session.flush()
    for d in days:
        session.add(_build_row(ItineraryDay, _DAY_COLS, _DAY_DT_COLS, d))
    for i in items:
        session.add(_build_row(ItineraryItem, _ITEM_COLS, _ITEM_DT_COLS, i))
    for l in legs:
        session.add(_build_row(ItineraryLeg, _LEG_COLS, _LEG_DT_COLS, l))


def revert(trip_id: str, target_seq: int, *, day_index: int | None = None) -> dict | None:
    """回到某個版本。`git revert` 語意，不是 `git reset`：長出**新的一筆**版本，
    指向被復原的目標，歷史只往前長，不倒退改寫。

    `day_index` 給的話只復原那一天（`git checkout <commit> -- <path>` 的版本），
    其他天不動——編輯本來就是以天為單位在做的，使用者常常只想收回一天的實驗，
    不想連同其他天後來的手動調整一起沖掉。

    復原前一定先 `seal()`（不用 force）：如果使用者還有一段編輯開著，先幫它
    封成自己的一筆歷史，不能被復原默默蓋掉；如果沒有開著的編輯，代表現在的
    狀態早就等於最後一版已封存的快照，不需要為了「留一手」硬生一筆空白版本，
    那只會讓 `git log` 多一行「沒有偵測到內容變化」的雜訊。
    """
    seal(trip_id)
    with get_session() as session:
        target = session.query(ItineraryVersion).filter(
            ItineraryVersion.trip_id == trip_id, ItineraryVersion.seq == target_seq,
            ItineraryVersion.sealed_at.isnot(None)).one_or_none()
        if target is None or not target.snapshot_json:
            return None
        target_snapshot = json.loads(target.snapshot_json)
        before_snapshot = _snapshot(session, trip_id)

        _restore_rows(session, trip_id, target_snapshot, day_index)
        session.commit()

        after_snapshot = _snapshot(session, trip_id)
        max_seq = session.query(func.max(ItineraryVersion.seq)).filter(
            ItineraryVersion.trip_id == trip_id).scalar() or 0
        label = f"Day {day_index}" if day_index is not None else "整趟行程"
        new_row = ItineraryVersion(
            trip_id=trip_id, seq=max_seq + 1, trigger="revert",
            opened_at=_utcnow(), last_mutation_at=_utcnow(), sealed_at=_utcnow(),
            base_snapshot_json=json.dumps(before_snapshot, ensure_ascii=False),
            snapshot_json=json.dumps(after_snapshot, ensure_ascii=False),
            message=f"{label}回到版本 #{target_seq}（{target.message or '沒有變化說明'}）",
            reverted_from_version_id=target.id,
        )
        session.add(new_row)
        session.commit()
        return _describe(new_row)
