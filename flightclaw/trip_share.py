"""Companion read-only share & voting (P2-2).

Security & Privacy Invariants:
- Token-scoped read-only interactive HTML share page (`/share/{token}` + downloadable HTML).
- Strictly redacts `pnr`, `confirmation`, `confirmation_ref`, `booked_flight_twd`,
  `booked_stay_twd`, `price_twd`, `cost_overrides`, and ALL `trip_expenses` rows.
- Enforces `active == 1` and `expires_at > now` (404 missing / 410 revoked or expired).
- HTML-escapes (`html.escape`) all rendered strings and stores escaped `voter_name`
  and `comment` in `trip_share_votes`.
"""

from __future__ import annotations

import html
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

try:
    from . import itinerary, trip_bookings, trips
    from .database import get_session
    from .trip_models import Trip, TripShare, TripShareVote
except ImportError:  # loaded via sys.path
    import itinerary
    import trip_bookings
    import trips
    from database import get_session
    from trip_models import Trip, TripShare, TripShareVote

DEFAULT_TTL_DAYS = 14
MAX_TTL_DAYS = 90
REDACTED_KEYS = frozenset({
    "pnr", "confirmation", "confirmation_ref",
    "booked_flight_twd", "booked_stay_twd", "price_twd",
    "cost_overrides", "cost_overrides_json",
})


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _esc(value: Any) -> str:
    """Escape for safe HTML text/attribute rendering (safe on already-escaped vote rows)."""
    if value is None:
        return ""
    return html.escape(html.unescape(str(value)), quote=True)


def _validate_share(session, token: str, *, now: datetime | None = None) -> tuple[TripShare | None, str | None, int]:
    row = session.get(TripShare, token)
    if row is None:
        return None, "找不到這個分享連結", 404
    if not row.active:
        return None, "這個分享連結已停用", 410
    ref = _aware(now) or _utcnow()
    if row.expires_at is not None and _aware(row.expires_at) <= ref:
        return None, "這個分享連結已過期", 410
    return row, None, 200


def create_share(trip_id: str, *, title: str | None = None, ttl_days: int = DEFAULT_TTL_DAYS) -> dict:
    trip = trips.get(trip_id)
    if trip is None:
        return {"error": "找不到這趟旅程", "status": 404}
    days = max(1, min(int(ttl_days or DEFAULT_TTL_DAYS), MAX_TTL_DAYS))
    now = _utcnow()
    expires = now + timedelta(days=days)
    token = secrets.token_urlsafe(16)
    share_title = (title or "").strip() or trip.get("name") or f"{trip['origin']} → {trip['destination']}"

    with get_session() as session:
        row = TripShare(
            token=token,
            trip_id=trip_id,
            title=share_title[:120],
            active=1,
            expires_at=expires,
            created_at=now,
        )
        session.add(row)
        session.commit()

    return {
        "token": token,
        "trip_id": trip_id,
        "title": share_title[:120],
        "share_url": f"/share/{token}",
        "download_url": f"/share/{token}?download=1",
        "active": True,
        "ttl_days": days,
        "expires_at": expires.isoformat(),
    }


def list_shares(trip_id: str) -> list[dict]:
    now = _utcnow()
    with get_session() as session:
        rows = (
            session.query(TripShare)
            .filter(TripShare.trip_id == trip_id)
            .order_by(TripShare.created_at.desc())
            .all()
        )
        out = []
        for r in rows:
            exp = _aware(r.expires_at)
            expired = bool(exp and exp <= now)
            out.append({
                "token": r.token,
                "trip_id": r.trip_id,
                "title": r.title,
                "share_url": f"/share/{r.token}",
                "active": bool(r.active) and not expired,
                "expired": expired,
                "expires_at": exp.isoformat() if exp else None,
                "created_at": _aware(r.created_at).isoformat() if r.created_at else None,
            })
        return out


def revoke_share(token: str) -> dict:
    with get_session() as session:
        row = session.get(TripShare, token)
        if row is None:
            return {"error": "找不到分享連結", "status": 404}
        row.active = 0
        session.commit()
    return {"revoked": token, "active": False}


def cast_vote(
    token: str,
    item_key: str,
    voter_name: str,
    vote: int = 1,
    comment: str | None = None,
    *,
    now: datetime | None = None,
) -> dict:
    clean_item = (item_key or "").strip()[:120]
    clean_voter = (voter_name or "").strip()[:60]
    if not clean_item:
        return {"error": "請指定要投票的項目", "status": 400}
    if not clean_voter:
        return {"error": "請輸入你的名字", "status": 400}

    norm_vote = 1 if int(vote or 1) >= 0 else -1
    escaped_voter = html.escape(clean_voter, quote=True)
    escaped_comment = html.escape(comment.strip()[:500], quote=True) if (comment and comment.strip()) else None

    with get_session() as session:
        share, err, status = _validate_share(session, token, now=now)
        if err:
            return {"error": err, "status": status}
        row = TripShareVote(
            token=token,
            item_key=clean_item,
            voter_name=escaped_voter,
            vote=norm_vote,
            comment=escaped_comment,
            created_at=_utcnow(),
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        return {
            "ok": True,
            "vote": {
                "id": row.id,
                "token": row.token,
                "item_key": row.item_key,
                "voter_name": row.voter_name,
                "vote": row.vote,
                "comment": row.comment,
                "created_at": _aware(row.created_at).isoformat() if row.created_at else None,
            },
        }


def _votes_by_item(session, token: str) -> dict[str, dict]:
    rows = (
        session.query(TripShareVote)
        .filter(TripShareVote.token == token)
        .order_by(TripShareVote.created_at.asc(), TripShareVote.id.asc())
        .all()
    )
    grouped: dict[str, dict] = {}
    for r in rows:
        bucket = grouped.setdefault(r.item_key, {"up": 0, "down": 0, "score": 0, "votes": []})
        if r.vote >= 0:
            bucket["up"] += 1
            bucket["score"] += 1
        else:
            bucket["down"] += 1
            bucket["score"] -= 1
        bucket["votes"].append({
            "id": r.id,
            "voter_name": r.voter_name,
            "vote": r.vote,
            "comment": r.comment,
            "created_at": _aware(r.created_at).isoformat() if r.created_at else None,
        })
    return grouped


def build_public_payload(token: str, *, now: datetime | None = None) -> tuple[dict | None, str | None, int]:
    """Assemble strictly redacted companion-safe trip view."""
    with get_session() as session:
        share, err, status = _validate_share(session, token, now=now)
        if err:
            return None, err, status
        trip_id = share.trip_id
        share_title = share.title
        expires_at = _aware(share.expires_at).isoformat() if share.expires_at else None
        votes = _votes_by_item(session, token)

    trip = trips.get(trip_id)
    if trip is None:
        return None, "找不到這趟旅程", 404

    plan = itinerary.plan(trip_id) or {"days": [], "candidates": []}
    stays = trip_bookings.stays(trip_id)
    reservations = trip_bookings.reservations(trip_id)

    # Strictly redact ALL pricing, PNR, confirmation codes, and expense ledger rows.
    safe_trip = {
        "id": trip["id"],
        "name": share_title or trip["name"],
        "origin": trip["origin"],
        "destination": trip["destination"],
        "origin_label": trip.get("origin_label"),
        "destination_label": trip.get("destination_label"),
        "city_name": trip.get("city_name"),
        "depart_date": trip["depart_date"],
        "return_date": trip.get("return_date"),
        "nights": trip.get("nights"),
        "adults": trip.get("adults"),
        "airline_zh": trip.get("airline_zh") or trip.get("airline"),
        "outbound_dep": trip.get("outbound_dep"),
        "outbound_arr": trip.get("outbound_arr"),
        "inbound_dep": trip.get("inbound_dep"),
        "inbound_arr": trip.get("inbound_arr"),
    }

    safe_stays = [
        {
            "name": s["name"],
            "checkin_date": s["checkin_date"],
            "checkout_date": s["checkout_date"],
            "nights": s.get("nights"),
            "checkin_time": s.get("checkin_time"),
            "checkout_time": s.get("checkout_time"),
            "address": s.get("address"),
        }
        for s in stays
    ]

    safe_reservations = [
        {
            "kind_label": r.get("kind_label") or r.get("kind"),
            "title": r["title"],
            "start_at": r.get("start_at"),
            "end_at": r.get("end_at"),
            "from_name": r.get("from_name"),
            "to_name": r.get("to_name"),
            "location": r.get("location"),
        }
        for r in reservations
        if r.get("status") != "cancelled"
    ]

    safe_days = []
    for d in plan.get("days") or []:
        safe_items = []
        for it in d.get("items") or []:
            item_key = f"item:{it['id']}"
            safe_items.append({
                "item_key": item_key,
                "name": it["name"],
                "kind": it.get("kind"),
                "planned_start": it.get("planned_start"),
                "planned_end": it.get("planned_end"),
                "address": it.get("address"),
                "note": it.get("note"),
                "rating": it.get("rating"),
                "votes": votes.get(item_key, {"up": 0, "down": 0, "score": 0, "votes": []}),
            })
        safe_days.append({
            "day_index": d["day_index"],
            "date": d.get("date"),
            "weekday_zh": d.get("weekday_zh"),
            "area": (d.get("area") or {}).get("name"),
            "note": d.get("note"),
            "items": safe_items,
        })

    safe_candidates = []
    for c in plan.get("candidates") or []:
        item_key = f"item:{c['id']}"
        safe_candidates.append({
            "item_key": item_key,
            "name": c["name"],
            "kind": c.get("kind"),
            "address": c.get("address"),
            "note": c.get("note"),
            "rating": c.get("rating"),
            "votes": votes.get(item_key, {"up": 0, "down": 0, "score": 0, "votes": []}),
        })

    return {
        "token": token,
        "expires_at": expires_at,
        "trip": safe_trip,
        "stays": safe_stays,
        "reservations": safe_reservations,
        "days": safe_days,
        "candidates": safe_candidates,
        "votes": votes,
    }, None, 200


def render_share_html(
    token: str,
    *,
    downloadable: bool = False,
    now: datetime | None = None,
) -> tuple[str | None, int, str | None]:
    """Render self-contained read-only companion HTML page with strict escaping and redaction."""
    payload, err, status = build_public_payload(token, now=now)
    if err or payload is None:
        return None, status, err

    t = payload["trip"]
    days_html_parts: list[str] = []
    for d in payload["days"]:
        items_html = []
        for it in d["items"]:
            v = it["votes"]
            comments_html = "".join(
                f'<li><b>{_esc(cm["voter_name"])}</b> '
                f'({"👍" if cm["vote"] >= 0 else "👎"}): {_esc(cm["comment"] or "")}</li>'
                for cm in v["votes"]
            )
            time_span = (
                f'<span class="tm">{_esc(it["planned_start"])}–{_esc(it["planned_end"] or "")}</span>'
                if it.get("planned_start") else '<span class="tm">時間未排</span>'
            )
            vote_btns = "" if downloadable else (
                f'<div class="vote-bar">'
                f'<button type="button" class="vbtn" data-item-key="{_esc(it["item_key"])}" data-vote="1">👍 想去 (<span>{v["up"]}</span>)</button>'
                f'<button type="button" class="vbtn" data-item-key="{_esc(it["item_key"])}" data-vote="-1">👎 略過 (<span>{v["down"]}</span>)</button>'
                f'</div>'
            )
            addr_html = f'<div class=addr>{_esc(it.get("address"))}</div>' if it.get("address") else ""
            note_html = f'<div class=note>{_esc(it.get("note"))}</div>' if it.get("note") else ""
            cm_html = f'<ul class=comments>{comments_html}</ul>' if comments_html else ""
            items_html.append(
                f'<div class="stop">'
                f'  <div class="stop-head">{time_span}<strong>{_esc(it["name"])}</strong>'
                f'    <span class="badge">{_esc(it.get("kind") or "sight")}</span></div>'
                f'  {addr_html}{note_html}{vote_btns}{cm_html}'
                f'</div>'
            )
        wk_html = f'（{_esc(d.get("weekday_zh"))}）' if d.get("weekday_zh") else ""
        area_html = f' · {_esc(d.get("area"))}' if d.get("area") else ""
        dnote_html = f'<p class=day-note>{_esc(d.get("note"))}</p>' if d.get("note") else ""
        days_html_parts.append(
            f'<section class="card">'
            f'  <h2>Day {int(d["day_index"])} · {_esc(d.get("date") or "")}{wk_html}{area_html}</h2>'
            f'  {dnote_html}'
            f'  {"".join(items_html) if items_html else "<p class=muted>這一天尚未排入景點。</p>"}'
            f'</section>'
        )

    cand_parts: list[str] = []
    for c in payload["candidates"]:
        v = c["votes"]
        comments_html = "".join(
            f'<li><b>{_esc(cm["voter_name"])}</b> '
            f'({"👍" if cm["vote"] >= 0 else "👎"}): {_esc(cm["comment"] or "")}</li>'
            for cm in v["votes"]
        )
        vote_btns = "" if downloadable else (
            f'<div class="vote-bar">'
            f'<button type="button" class="vbtn" data-item-key="{_esc(c["item_key"])}" data-vote="1">👍 想去 (<span>{v["up"]}</span>)</button>'
            f'<button type="button" class="vbtn" data-item-key="{_esc(c["item_key"])}" data-vote="-1">👎 略過 (<span>{v["down"]}</span>)</button>'
            f'</div>'
        )
        caddr_html = f'<div class=addr>{_esc(c.get("address"))}</div>' if c.get("address") else ""
        cnote_html = f'<div class=note>{_esc(c.get("note"))}</div>' if c.get("note") else ""
        ccm_html = f'<ul class=comments>{comments_html}</ul>' if comments_html else ""
        cand_parts.append(
            f'<div class="stop">'
            f'  <div class="stop-head"><strong>{_esc(c["name"])}</strong>'
            f'    <span class="badge">{_esc(c.get("kind") or "sight")}</span></div>'
            f'  {caddr_html}{cnote_html}{vote_btns}{ccm_html}'
            f'</div>'
        )

    stay_lis = []
    for s in payload["stays"]:
        saddr = f'（{_esc(s.get("address"))}）' if s.get("address") else ""
        stay_lis.append(
            f'<li><strong>{_esc(s["name"])}</strong> · {_esc(s["checkin_date"])} → {_esc(s["checkout_date"])}{saddr}</li>'
        )
    stays_html = "".join(stay_lis) or "<li class=muted>尚未登記住宿</li>"

    res_lis = []
    for r in payload["reservations"]:
        rstart = f' · {_esc(r.get("start_at"))}' if r.get("start_at") else ""
        res_lis.append(
            f'<li><span class="badge">{_esc(r["kind_label"])}</span> <strong>{_esc(r["title"])}</strong>{rstart}</li>'
        )
    res_html = "".join(res_lis) or "<li class=muted>尚無其他訂位</li>"

    interactive_script = "" if downloadable else f"""
<script>
(function() {{
  const token = {token!r};
  document.addEventListener('click', async function(ev) {{
    const btn = ev.target.closest('.vbtn');
    if (!btn) return;
    const itemKey = btn.dataset.itemKey;
    const vote = Number(btn.dataset.vote || '1');
    const nameInput = document.getElementById('voter-name');
    const commentInput = document.getElementById('voter-comment');
    const voter = (nameInput && nameInput.value.trim()) || prompt('請輸入你的名字（旅伴投票）') || '';
    if (!voter.trim()) return;
    if (nameInput) nameInput.value = voter.trim();
    const comment = commentInput ? commentInput.value.trim() : '';
    try {{
      const res = await fetch('/api/share/' + encodeURIComponent(token) + '/vote', {{
        method: 'POST',
        headers: {{ 'content-type': 'application/json' }},
        body: JSON.stringify({{ item_key: itemKey, voter_name: voter.trim(), vote: vote, comment: comment || null }})
      }});
      if (!res.ok) throw new Error('投票失敗');
      location.reload();
    }} catch (e) {{
      alert(e.message || '投票失敗');
    }}
  }});
}})();
</script>
"""

    voter_bar = "" if downloadable else (
        '<div class="voter-box">'
        '<input id="voter-name" type="text" maxlength="60" placeholder="你的名字（投票用，例：小美）">'
        '<input id="voter-comment" type="text" maxlength="200" placeholder="補充留言（選填，例：這家看起來很好吃）">'
        '</div>'
    )

    doc = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_esc(t["name"])} · Flight Claw 旅伴分享頁</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Noto Sans TC", sans-serif; margin: 0; background: #f6f7f9; color: #1a202c; line-height: 1.55; }}
  .wrap {{ max-width: 840px; margin: 0 auto; padding: 24px 16px 48px; }}
  .hero {{ background: #ffffff; border: 1px solid #e2e8f0; border-radius: 14px; padding: 20px 22px; margin-bottom: 16px; }}
  .hero h1 {{ margin: 0 0 6px; font-size: 22px; }}
  .meta {{ color: #4a5568; font-size: 14px; }}
  .privacy {{ margin-top: 8px; font-size: 12px; color: #64748b; }}
  .card {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 12px; padding: 16px 18px; margin-bottom: 14px; }}
  .card h2 {{ margin: 0 0 12px; font-size: 17px; border-bottom: 1px solid #edf2f7; padding-bottom: 6px; }}
  .stop {{ padding: 10px 0; border-bottom: 1px dashed #e2e8f0; }}
  .stop:last-child {{ border-bottom: none; }}
  .stop-head {{ display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }}
  .tm {{ font-variant-numeric: tabular-nums; background: #ebf8ff; color: #2b6cb0; padding: 2px 7px; border-radius: 6px; font-size: 12px; font-weight: 600; }}
  .badge {{ background: #edf2f7; color: #4a5568; padding: 1px 7px; border-radius: 99px; font-size: 12px; }}
  .addr {{ font-size: 13px; color: #64748b; margin-top: 3px; }}
  .note {{ font-size: 13px; color: #334155; margin-top: 4px; }}
  .day-note {{ font-size: 13px; color: #475569; background: #f8fafc; padding: 8px 10px; border-radius: 8px; }}
  .voter-box {{ display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 14px; }}
  .voter-box input {{ flex: 1 1 220px; padding: 8px 10px; border: 1px solid #cbd5e1; border-radius: 8px; font-size: 14px; }}
  .vote-bar {{ display: flex; gap: 8px; margin-top: 6px; }}
  .vbtn {{ border: 1px solid #cbd5e1; background: #fff; border-radius: 99px; padding: 3px 10px; font-size: 12px; cursor: pointer; }}
  .vbtn:hover {{ background: #f1f5f9; }}
  .comments {{ margin: 6px 0 0 18px; padding: 0; font-size: 12px; color: #475569; }}
  .muted {{ color: #94a3b8; font-size: 13px; }}
  ul {{ padding-left: 18px; margin: 6px 0; }}
</style>
</head>
<body>
<div class="wrap">
  <header class="hero">
    <h1>{_esc(t["name"])}</h1>
    <div class="meta">{_esc(t["origin"])} → {_esc(t["destination"])} · {_esc(t["depart_date"])}{f" – {_esc(t.get('return_date'))}" if t.get("return_date") else ""} · {int(t.get("adults") or 1)} 人</div>
    <div class="privacy">唯讀旅伴分享頁（已自動隱藏訂位代號、確認碼、金額與花費帳本）。{f" 有效至 {_esc(payload['expires_at'][:10])}" if payload.get("expires_at") else ""}</div>
  </header>
  {voter_bar}
  <section class="card">
    <h2>住宿與訂位</h2>
    <ul>{stays_html}</ul>
    <ul>{res_html}</ul>
  </section>
  {"".join(days_html_parts)}
  <section class="card">
    <h2>候選景點與餐廳投票池</h2>
    {"".join(cand_parts) if cand_parts else "<p class=muted>目前沒有候選項目。</p>"}
  </section>
</div>
{interactive_script}
</body>
</html>"""
    return doc, 200, None


# ---------- Wave 2 TOOL_SPECS (registered in M3 tool_registry.py) ----------

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "schema": {
            "type": "function",
            "function": {
                "name": "create_trip_share",
                "description": "建立唯讀的旅伴行程分享連結（自動隱藏訂位代號、確認碼與花費帳本，並支援旅伴投票留言）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "trip_id": {"type": "string", "description": "旅程 ID"},
                        "title": {"type": "string", "description": "分享頁標題（選填）"},
                        "ttl_days": {"type": "integer", "description": "有效天數，預設 14 天"},
                    },
                    "required": ["trip_id"],
                },
            },
        },
        "impl": create_share,
        "label": lambda a: "🔗 建立旅伴分享連結",
        "mutating": True,
    }
]
