"""3-Layer Persistent Memory for FlightClaw (P0-10).

Layers:
  1. `user_memory`: Long-term user persona & travel preferences (diet, hotel tier,
     preferred airlines, cabin, pace, avoids) across all trips.
  2. `trip_memory`: Per-trip decision summary (excluded areas, must-go shortlist,
     budget notes, companion constraints).
  3. `trip_retrospectives`: Post-trip learning rollups (rating, pace feedback,
     actual spend & notes) used to tune future trip recommendations.

This module owns `TOOL_SPECS` for `manage_memory`, registered in `tool_registry.py`
by M3. `agent.build_system_prompt()` calls `format_memory_context()` safely,
degrading to "" when empty or when DB is unavailable.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

try:
    from .database import UserMemory, get_session
    from .trip_models import TripMemory, TripRetrospective
except ImportError:  # loaded via sys.path, which is how every entry point runs
    from database import UserMemory, get_session
    from trip_models import TripMemory, TripRetrospective


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _encode_value(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _decode_value(raw: str | None) -> Any:
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return raw


def _fmt_value(val: Any, max_len: int = 160) -> str:
    if isinstance(val, str):
        text = val.strip()
    elif isinstance(val, (dict, list)):
        text = json.dumps(val, ensure_ascii=False, default=str)
    else:
        text = str(val)
    if len(text) > max_len:
        return text[: max_len - 1] + "…"
    return text


# ---------- Layer 1: User Memory ----------


def list_user_memory(category: str | None = None) -> list[dict]:
    with get_session() as session:
        q = session.query(UserMemory)
        if category:
            q = q.filter(UserMemory.category == category)
        rows = q.order_by(UserMemory.updated_at.desc(), UserMemory.key.asc()).all()
        return [
            {
                "key": r.key,
                "category": r.category,
                "value": _decode_value(r.value_json),
                "source": r.source or "user",
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            }
            for r in rows
        ]


def get_user_memory(key: str) -> dict | None:
    clean_key = (key or "").strip()
    if not clean_key:
        return None
    with get_session() as session:
        row = session.get(UserMemory, clean_key)
        if row is None:
            return None
        return {
            "key": row.key,
            "category": row.category,
            "value": _decode_value(row.value_json),
            "source": row.source or "user",
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }


def set_user_memory(
    key: str,
    value: Any,
    *,
    category: str = "preference",
    source: str = "user",
) -> dict:
    clean_key = (key or "").strip()
    if not clean_key:
        raise ValueError("key 不可為空")
    cat = (category or "preference").strip() or "preference"
    src = (source or "user").strip() or "user"
    now = _utcnow()
    encoded = _encode_value(value)
    with get_session() as session:
        row = session.get(UserMemory, clean_key)
        if row is None:
            row = UserMemory(
                key=clean_key,
                category=cat,
                value_json=encoded,
                source=src,
                updated_at=now,
            )
            session.add(row)
        else:
            row.category = cat
            row.value_json = encoded
            row.source = src
            row.updated_at = now
        session.commit()
        return {
            "key": row.key,
            "category": row.category,
            "value": _decode_value(row.value_json),
            "source": row.source,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }


def delete_user_memory(key: str) -> bool:
    clean_key = (key or "").strip()
    if not clean_key:
        return False
    with get_session() as session:
        row = session.get(UserMemory, clean_key)
        if row is None:
            return False
        session.delete(row)
        session.commit()
        return True


# ---------- Layer 2: Trip Memory ----------


def list_trip_memory(trip_id: str) -> list[dict]:
    tid = (trip_id or "").strip()
    if not tid:
        return []
    with get_session() as session:
        rows = (
            session.query(TripMemory)
            .filter(TripMemory.trip_id == tid)
            .order_by(TripMemory.updated_at.desc(), TripMemory.key.asc())
            .all()
        )
        return [
            {
                "id": r.id,
                "trip_id": r.trip_id,
                "key": r.key,
                "value": _decode_value(r.value_json),
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            }
            for r in rows
        ]


def get_trip_memory(trip_id: str, key: str) -> dict | None:
    tid = (trip_id or "").strip()
    clean_key = (key or "").strip()
    if not tid or not clean_key:
        return None
    with get_session() as session:
        row = (
            session.query(TripMemory)
            .filter(TripMemory.trip_id == tid, TripMemory.key == clean_key)
            .first()
        )
        if row is None:
            return None
        return {
            "id": row.id,
            "trip_id": row.trip_id,
            "key": row.key,
            "value": _decode_value(row.value_json),
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }


def set_trip_memory(trip_id: str, key: str, value: Any) -> dict:
    tid = (trip_id or "").strip()
    clean_key = (key or "").strip()
    if not tid:
        raise ValueError("trip_id 不可為空")
    if not clean_key:
        raise ValueError("key 不可為空")
    now = _utcnow()
    encoded = _encode_value(value)
    with get_session() as session:
        row = (
            session.query(TripMemory)
            .filter(TripMemory.trip_id == tid, TripMemory.key == clean_key)
            .first()
        )
        if row is None:
            row = TripMemory(
                trip_id=tid,
                key=clean_key,
                value_json=encoded,
                updated_at=now,
            )
            session.add(row)
        else:
            row.value_json = encoded
            row.updated_at = now
        session.commit()
        session.refresh(row)
        return {
            "id": row.id,
            "trip_id": row.trip_id,
            "key": row.key,
            "value": _decode_value(row.value_json),
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }


def delete_trip_memory(trip_id: str, key: str) -> bool:
    tid = (trip_id or "").strip()
    clean_key = (key or "").strip()
    if not tid or not clean_key:
        return False
    with get_session() as session:
        row = (
            session.query(TripMemory)
            .filter(TripMemory.trip_id == tid, TripMemory.key == clean_key)
            .first()
        )
        if row is None:
            return False
        session.delete(row)
        session.commit()
        return True


# ---------- Layer 3: Historical Retrospective Rollups ----------


def list_retrospective_insights(limit: int = 5) -> list[dict]:
    limit = max(1, min(int(limit or 5), 20))
    with get_session() as session:
        rows = (
            session.query(TripRetrospective)
            .order_by(TripRetrospective.updated_at.desc())
            .limit(limit)
            .all()
        )
        out = []
        for r in rows:
            stats = _decode_value(r.stats_json)
            if not isinstance(stats, dict):
                stats = {}
            out.append({
                "trip_id": r.trip_id,
                "rating": r.rating,
                "pace_feedback": r.pace_feedback,
                "notes": (r.notes or "").strip() or None,
                "stats": stats,
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            })
        return out


# ---------- Combined Bundle & Prompt Injection ----------


def get_memory_bundle(trip_id: str | None = None, *, retro_limit: int = 4) -> dict:
    """Read all 3 memory layers safely; returns empty lists if DB is unavailable."""
    try:
        user_items = list_user_memory()
    except (SQLAlchemyError, Exception):
        user_items = []
    try:
        trip_items = list_trip_memory(trip_id) if trip_id else []
    except (SQLAlchemyError, Exception):
        trip_items = []
    try:
        retro_items = list_retrospective_insights(limit=retro_limit)
    except (SQLAlchemyError, Exception):
        retro_items = []
    return {
        "user": user_items,
        "trip": trip_items,
        "retrospectives": retro_items,
    }


def format_memory_context(trip_id: str | None = None, max_chars: int = 1800) -> str:
    """Format non-empty 3-layer memory context for LLM system prompt injection.

    Returns empty string gracefully when no memory records exist or DB is uninitialized.
    """
    bundle = get_memory_bundle(trip_id=trip_id)
    sections: list[str] = []

    if bundle["user"]:
        lines = []
        for item in bundle["user"][:15]:
            cat = item.get("category") or "preference"
            lines.append(f"  - [{cat}] {item['key']}: {_fmt_value(item['value'])}")
        sections.append("- 長期個人偏好（user_memory）：\n" + "\n".join(lines))

    if bundle["trip"]:
        lines = []
        for item in bundle["trip"][:15]:
            lines.append(f"  - {item['key']}: {_fmt_value(item['value'])}")
        sections.append(f"- 本趟旅程決策記憶（trip_id={trip_id}）：\n" + "\n".join(lines))

    if bundle["retrospectives"]:
        lines = []
        for r in bundle["retrospectives"][:5]:
            parts = [f"trip={r['trip_id']}"]
            if r.get("rating") is not None:
                parts.append(f"評分 {r['rating']}/5")
            if r.get("pace_feedback"):
                parts.append(f"節奏：{r['pace_feedback']}")
            stats = r.get("stats") or {}
            if stats.get("total_twd"):
                parts.append(f"總花費 NT${int(round(float(stats['total_twd']))):,}")
            if r.get("notes"):
                parts.append(_fmt_value(r["notes"], 90))
            lines.append("  - " + "｜".join(parts))
        sections.append("- 過往旅程覆盤經驗（retrospectives）：\n" + "\n".join(lines))

    if not sections:
        return ""

    text = "\n".join(sections)
    if len(text) > max_chars:
        text = text[: max_chars - 1] + "…"
    return text


# ---------- Chat Tool Implementation & TOOL_SPECS ----------


def manage_memory(
    action: str,
    scope: str = "user",
    key: str | None = None,
    value: Any = None,
    trip_id: str | None = None,
    category: str = "preference",
) -> dict:
    """Read, write, or delete 3-layer persistent memory."""
    act = (action or "").strip().lower()
    scp = (scope or "user").strip().lower()
    if act not in ("list", "set", "delete"):
        return {"error": f"不支援的 action：{action}（僅支援 list / set / delete）"}
    if scp not in ("user", "trip"):
        return {"error": f"不支援的 scope：{scope}（僅支援 user / trip）"}

    if act == "list":
        if scp == "user":
            items = list_user_memory()
            retros = list_retrospective_insights(limit=5)
            return {
                "ok": True,
                "scope": "user",
                "count": len(items),
                "items": items,
                "retrospectives": retros,
            }
        if not (trip_id or "").strip():
            return {"error": "scope='trip' 時必須提供 trip_id"}
        items = list_trip_memory(trip_id)
        return {
            "ok": True,
            "scope": "trip",
            "trip_id": trip_id,
            "count": len(items),
            "items": items,
        }

    clean_key = (key or "").strip()
    if not clean_key:
        return {"error": f"{act} 操作必須提供 key"}

    if act == "set":
        if value is None or value == "":
            return {"error": "set 操作必須提供 value"}
        if scp == "user":
            saved = set_user_memory(clean_key, value, category=category or "preference", source="agent")
            return {"ok": True, "action": "set", "scope": "user", "item": saved}
        if not (trip_id or "").strip():
            return {"error": "scope='trip' 時必須提供 trip_id"}
        saved = set_trip_memory(trip_id, clean_key, value)
        return {"ok": True, "action": "set", "scope": "trip", "item": saved}

    # act == "delete"
    if scp == "user":
        deleted = delete_user_memory(clean_key)
        return {"ok": True, "action": "delete", "scope": "user", "key": clean_key, "deleted": deleted}
    if not (trip_id or "").strip():
        return {"error": "scope='trip' 時必須提供 trip_id"}
    deleted = delete_trip_memory(trip_id, clean_key)
    return {
        "ok": True,
        "action": "delete",
        "scope": "trip",
        "trip_id": trip_id,
        "key": clean_key,
        "deleted": deleted,
    }


TOOL_SPECS: list[dict] = [
    {
        "schema": {
            "type": "function",
            "function": {
                "name": "manage_memory",
                "description": (
                    "讀取、儲存或刪除三層旅行記憶（長期個人偏好 user_memory、單趟旅程決策 trip_memory、"
                    "以及過往旅程覆盤經驗）。當使用者說「記住我不吃牛」「我偏愛早去晚回」「這趟不想逛 Outlet」時呼叫。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["list", "set", "delete"],
                            "description": "動作：list 讀取 / set 寫入或更新 / delete 刪除",
                        },
                        "scope": {
                            "type": "string",
                            "enum": ["user", "trip"],
                            "description": "user＝跨旅程長期偏好；trip＝特定旅程決策",
                        },
                        "key": {"type": "string", "description": "記憶鍵名，如 diet_avoid、preferred_airline、excluded_areas"},
                        "value": {"type": "string", "description": "記憶內容（set 時必填，字串或 JSON）"},
                        "trip_id": {"type": "string", "description": "scope='trip' 時必填的旅程 ID"},
                        "category": {"type": "string", "description": "user_memory 分類，如 preference、diet、flight、stay"},
                    },
                    "required": ["action", "scope"],
                },
            },
        },
        "impl": manage_memory,
        "label": lambda a: {
            "list": f"🧠 讀取{('旅程' if a.get('scope') == 'trip' else '個人')}記憶",
            "set": f"🧠 記住：{a.get('key', '')}",
            "delete": f"🧠 遺忘：{a.get('key', '')}",
        }.get(a.get("action", ""), "🧠 管理記憶"),
        "mutating": True,
    }
]
