"""End-of-trip retrospective & spend review generator (P2-3).

Aggregates `itinerary.plan()`, `trip_expenses.summary()`, settlement transfers,
and visited POIs / meals into Markdown + styled HTML exports, persisted in
`trip_retrospectives` and mirrored into `trip_memory` for P0-10 cross-trip learning.
"""

from __future__ import annotations

import html
import json
from datetime import datetime, timezone
from typing import Any

try:
    from . import agent, itinerary, trip_expenses, trips
    from .database import get_session
    from .trip_models import TripMemory, TripRetrospective
except ImportError:  # loaded via sys.path
    import agent
    import itinerary
    import trip_expenses
    import trips
    from database import get_session
    from trip_models import TripMemory, TripRetrospective


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _esc(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def _build_stats(trip: dict, plan: dict | None, ledger: dict) -> dict:
    days = (plan or {}).get("days") or []
    visited_pois: list[dict] = []
    visited_meals: list[dict] = []
    daily_timeline: list[dict] = []

    for d in days:
        items = d.get("items") or []
        day_stops = []
        for it in items:
            entry = {
                "day_index": d["day_index"],
                "date": d.get("date"),
                "name": it["name"],
                "kind": it.get("kind"),
                "planned_start": it.get("planned_start"),
                "rating": it.get("rating"),
            }
            if it.get("kind") == "food":
                visited_meals.append(entry)
            else:
                visited_pois.append(entry)
            day_stops.append(entry)
        daily_timeline.append({
            "day_index": d["day_index"],
            "date": d.get("date"),
            "area": (d.get("area") or {}).get("name"),
            "stops": day_stops,
        })

    planned_twd = ledger.get("planned_twd")
    total_twd = ledger.get("total_twd") or 0
    budget_delta_twd = (total_twd - planned_twd) if planned_twd is not None else None

    return {
        "trip_id": trip["id"],
        "trip_name": trip.get("name"),
        "origin": trip.get("origin"),
        "destination": trip.get("destination"),
        "depart_date": trip.get("depart_date"),
        "return_date": trip.get("return_date"),
        "nights": trip.get("nights"),
        "adults": trip.get("adults"),
        "day_count": len(days),
        "visited_pois_count": len(visited_pois),
        "visited_meals_count": len(visited_meals),
        "visited_pois": visited_pois,
        "visited_meals": visited_meals,
        "areas": [a["name"] for a in ((plan or {}).get("areas") or []) if a.get("name") and a["name"] != "未指定"],
        "daily_timeline": daily_timeline,
        "total_twd": total_twd,
        "booked_twd": ledger.get("booked_twd") or 0,
        "spent_twd": ledger.get("spent_twd") or 0,
        "planned_twd": planned_twd,
        "budget_delta_twd": budget_delta_twd,
        "by_category": ledger.get("by_category") or [],
        "plan_comparison": ledger.get("plan") or [],
        "settlement": ledger.get("settlement"),
        "travelers": ledger.get("travelers") or [],
    }


def _render_markdown(stats: dict, *, rating: int | None, pace_feedback: str | None,
                     notes: str | None, narrative: str | None = None) -> str:
    lines: list[str] = [
        f"# {stats.get('trip_name') or stats['trip_id']}｜回憶日誌與花費覆盤報告",
        "",
        f"- **航線與日期**：{stats.get('origin')} → {stats.get('destination')} · {stats.get('depart_date')} – {stats.get('return_date') or stats.get('depart_date')}（{stats.get('adults') or 1} 人）",
        f"- **造訪統計**：共 {stats['day_count']} 天 · {stats['visited_pois_count']} 個景點／活動 · {stats['visited_meals_count']} 家餐廳",
    ]
    if stats.get("areas"):
        lines.append(f"- **走訪區域**：{'、'.join(stats['areas'])}")
    if rating is not None:
        lines.append(f"- **整體評分**：{rating} / 5")
    if pace_feedback:
        lines.append(f"- **節奏回饋**：{pace_feedback}")
    if notes:
        lines.append(f"- **旅程心得**：{notes}")
    if narrative:
        lines.extend(["", "## 旅程摘要", "", narrative])

    lines.extend([
        "",
        "## 花費總覽與預估對照",
        "",
        f"- **整趟實花**：NT${stats['total_twd']:,}（已訂 NT${stats['booked_twd']:,} ＋ 旅途記帳 NT${stats['spent_twd']:,}）",
    ])
    if stats.get("planned_twd") is not None:
        delta = stats["budget_delta_twd"] or 0
        sign = "+" if delta > 0 else ""
        lines.append(f"- **出發前預估**：NT${round(stats['planned_twd']):,}（差額 {sign}NT${round(delta):,}）")

    if stats.get("by_category"):
        lines.extend(["", "### 依分類花費", "", "| 分類 | 實花 (TWD) |", "|---|---:|"])
        for c in stats["by_category"]:
            lines.append(f"| {c['label']} | NT${c['twd']:,} |")

    if stats.get("plan_comparison"):
        lines.extend(["", "### 預估 vs 實花", "", "| 項目 | 預估 | 實花 | 差額 |", "|---|---:|---:|---:|"])
        for p in stats["plan_comparison"]:
            lines.append(f"| {p['label']} | NT${p['planned']:,} | NT${p['actual']:,} | NT${p['delta']:+,} |")

    settlement = stats.get("settlement")
    if settlement:
        lines.extend(["", "## 同行者分帳結算", ""])
        transfers = settlement.get("transfers") or []
        if transfers:
            for xf in transfers:
                lines.append(f"- **{xf['from']}** → **{xf['to']}**：NT${xf['amount']:,}")
        else:
            lines.append("- 目前無須轉帳結算。")
        for b in settlement.get("balances") or []:
            lines.append(f"  - {b['name']}：實付 NT${b['paid']:,} / 應分攤 NT${b['share']:,}（淨額 NT${b['net']:+,}）")

    lines.extend(["", "## 每日足跡回顧", ""])
    for d in stats.get("daily_timeline") or []:
        area = f" · {d['area']}" if d.get("area") else ""
        lines.append(f"### Day {d['day_index']}（{d.get('date') or ''}）{area}")
        if not d["stops"]:
            lines.append("- （無排定項目）")
        else:
            for st in d["stops"]:
                tm = f"`{st['planned_start']}` " if st.get("planned_start") else ""
                tag = "🍽️" if st.get("kind") == "food" else "📍"
                lines.append(f"- {tm}{tag} {st['name']}")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


def _render_html(stats: dict, *, rating: int | None, pace_feedback: str | None,
                 notes: str | None, narrative: str | None = None) -> str:
    cats_rows = "".join(
        f"<tr><td>{_esc(c['label'])}</td><td class='num'>NT${c['twd']:,}</td></tr>"
        for c in stats.get("by_category") or []
    )
    comp_rows = "".join(
        f"<tr><td>{_esc(p['label'])}</td><td class='num'>NT${p['planned']:,}</td>"
        f"<td class='num'>NT${p['actual']:,}</td><td class='num'>NT${p['delta']:+,}</td></tr>"
        for p in stats.get("plan_comparison") or []
    )
    settlement = stats.get("settlement")
    settle_html = ""
    if settlement:
        xfers = "".join(
            f"<li><b>{_esc(x['from'])}</b> → <b>{_esc(x['to'])}</b>：NT${x['amount']:,}</li>"
            for x in (settlement.get("transfers") or [])
        ) or "<li class='muted'>目前無須轉帳。</li>"
        bals = "".join(
            f"<li>{_esc(b['name'])}：實付 NT${b['paid']:,} · 分攤 NT${b['share']:,}</li>"
            for b in (settlement.get("balances") or [])
        )
        settle_html = f"<section class='card'><h2>同行者分帳結算</h2><ul>{xfers}</ul><ul class='sub'>{bals}</ul></section>"

    day_blocks: list[str] = []
    for d in stats.get("daily_timeline") or []:
        area_str = f" · {_esc(d.get('area'))}" if d.get("area") else ""
        if d["stops"]:
            stops_li = []
            for s in d["stops"]:
                tm_str = f"<span class=tm>{_esc(s['planned_start'])}</span> " if s.get("planned_start") else ""
                icon_str = "🍽️" if s.get("kind") == "food" else "📍"
                stops_li.append(f"<li>{tm_str}{icon_str} {_esc(s['name'])}</li>")
            stops_html = f"<ul>{''.join(stops_li)}</ul>"
        else:
            stops_html = "<p class='muted'>無排定項目</p>"
        day_blocks.append(
            f"<div class='day'><h3>Day {int(d['day_index'])} · {_esc(d.get('date') or '')}{area_str}</h3>{stops_html}</div>"
        )
    days_html = "".join(day_blocks)

    planned_str = f"NT${round(stats['planned_twd']):,}" if stats.get("planned_twd") is not None else "—"
    pace_str = f" · 節奏：{_esc(pace_feedback)}" if pace_feedback else ""
    rating_html = f"<div>評分：{int(rating)} / 5{pace_str}</div>" if rating is not None else ""
    notes_html = f"<p>{_esc(notes)}</p>" if notes else ""
    narrative_html = f"<p>{_esc(narrative)}</p>" if narrative else ""
    cats_html = (
        f"<table><thead><tr><th>分類</th><th class='num'>實花</th></tr></thead><tbody>{cats_rows}</tbody></table>"
        if cats_rows else "<p class='muted'>尚無花費明細</p>"
    )
    comp_html = (
        f"<h3 style='margin-top:14px;font-size:15px'>預估 vs 實花</h3>"
        f"<table><thead><tr><th>項目</th><th class='num'>預估</th><th class='num'>實花</th><th class='num'>差額</th></tr></thead>"
        f"<tbody>{comp_rows}</tbody></table>"
        if comp_rows else ""
    )

    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_esc(stats.get('trip_name') or stats['trip_id'])} · 回憶日誌與花費覆盤</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Noto Sans TC", sans-serif; margin: 0; background: #f8fafc; color: #0f172a; line-height: 1.6; }}
  .wrap {{ max-width: 860px; margin: 0 auto; padding: 24px 16px 48px; }}
  .hero {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 14px; padding: 20px 22px; margin-bottom: 16px; }}
  .hero h1 {{ margin: 0 0 8px; font-size: 22px; }}
  .stats {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; margin-top: 14px; }}
  .stat {{ background: #f1f5f9; border-radius: 10px; padding: 10px 12px; }}
  .stat .k {{ font-size: 12px; color: #64748b; }}
  .stat .v {{ font-size: 18px; font-weight: 700; font-variant-numeric: tabular-nums; }}
  .card {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 12px; padding: 16px 18px; margin-bottom: 14px; }}
  .card h2 {{ margin: 0 0 10px; font-size: 17px; border-bottom: 1px solid #f1f5f9; padding-bottom: 6px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
  th, td {{ padding: 6px 8px; border-bottom: 1px solid #f1f5f9; text-align: left; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .tm {{ background: #e0f2fe; color: #0369a1; padding: 1px 6px; border-radius: 6px; font-size: 12px; margin-right: 4px; }}
  .day {{ margin-bottom: 12px; }}
  .day h3 {{ margin: 0 0 6px; font-size: 15px; color: #334155; }}
  .muted {{ color: #94a3b8; font-size: 13px; }}
  .sub {{ color: #475569; font-size: 13px; }}
</style>
</head>
<body>
<div class="wrap">
  <header class="hero">
    <h1>{_esc(stats.get('trip_name') or stats['trip_id'])}｜回憶日誌與花費覆盤</h1>
    <div>{_esc(stats.get('origin'))} → {_esc(stats.get('destination'))} · {_esc(stats.get('depart_date'))} – {_esc(stats.get('return_date') or stats.get('depart_date'))}</div>
    {rating_html}
    {notes_html}
    {narrative_html}
    <div class="stats">
      <div class="stat"><div class="k">整趟實花</div><div class="v">NT${stats['total_twd']:,}</div></div>
      <div class="stat"><div class="k">出發前預估</div><div class="v">{planned_str}</div></div>
      <div class="stat"><div class="k">造訪景點</div><div class="v">{stats['visited_pois_count']} 處</div></div>
      <div class="stat"><div class="k">造訪餐廳</div><div class="v">{stats['visited_meals_count']} 家</div></div>
    </div>
  </header>
  <section class="card">
    <h2>花費明細與預估對照</h2>
    {cats_html}
    {comp_html}
  </section>
  {settle_html}
  <section class="card">
    <h2>每日足跡回顧</h2>
    {days_html}
  </section>
</div>
</body>
</html>"""


def _serialize(row: TripRetrospective) -> dict:
    try:
        stats = json.loads(row.stats_json) if row.stats_json else {}
    except (ValueError, TypeError):
        stats = {}
    return {
        "trip_id": row.trip_id,
        "rating": row.rating,
        "pace_feedback": row.pace_feedback,
        "notes": row.notes,
        "stats": stats,
        "report_md": row.report_md,
        "report_html": row.report_html,
        "created_at": _aware(row.created_at).isoformat() if row.created_at else None,
        "updated_at": _aware(row.updated_at).isoformat() if row.updated_at else None,
    }


def _persist_trip_memory(session, trip_id: str, stats: dict, rating: int | None,
                         pace_feedback: str | None, notes: str | None, now: datetime) -> None:
    """Feed compact retrospective rollup into `trip_memory` for P0-10 learning."""
    rollup = {
        "rating": rating,
        "pace_feedback": pace_feedback,
        "notes": notes,
        "total_twd": stats.get("total_twd"),
        "planned_twd": stats.get("planned_twd"),
        "budget_delta_twd": stats.get("budget_delta_twd"),
        "visited_pois_count": stats.get("visited_pois_count"),
        "visited_meals_count": stats.get("visited_meals_count"),
        "areas": stats.get("areas") or [],
        "updated_at": now.isoformat(),
    }
    mem_key = "retrospective_summary"
    row = (
        session.query(TripMemory)
        .filter(TripMemory.trip_id == trip_id, TripMemory.key == mem_key)
        .one_or_none()
    )
    if row is None:
        row = TripMemory(
            trip_id=trip_id,
            key=mem_key,
            value_json=json.dumps(rollup, ensure_ascii=False),
            updated_at=now,
        )
        session.add(row)
    else:
        row.value_json = json.dumps(rollup, ensure_ascii=False)
        row.updated_at = now


def generate(
    trip_id: str,
    *,
    rating: int | None = None,
    pace_feedback: str | None = None,
    notes: str | None = None,
    use_llm: bool = False,
) -> dict:
    """Generate and persist end-of-trip retrospective Markdown + HTML report."""
    trip = trips.get(trip_id)
    if trip is None:
        return {"error": "找不到這趟旅程", "status": 404}

    clean_rating = max(1, min(5, int(rating))) if rating is not None else None
    clean_pace = (pace_feedback or "").strip()[:40] or None
    clean_notes = (notes or "").strip()[:2000] or None

    plan = itinerary.plan(trip_id)
    cost = trips.cost_now(trip_id)
    ledger = trip_expenses.summary(trip_id, cost=cost)
    stats = _build_stats(trip, plan, ledger)

    narrative: str | None = None
    if use_llm:
        try:
            prompt = json.dumps({
                "trip": stats["trip_name"],
                "days": stats["day_count"],
                "areas": stats["areas"],
                "visited_pois": [p["name"] for p in stats["visited_pois"][:20]],
                "visited_meals": [m["name"] for m in stats["visited_meals"][:15]],
                "total_twd": stats["total_twd"],
                "planned_twd": stats["planned_twd"],
                "rating": clean_rating,
                "pace_feedback": clean_pace,
                "notes": clean_notes,
            }, ensure_ascii=False)
            res = agent.complete_json(
                "請根據這趟旅程的真實統計寫一段 2–3 句繁體中文回憶總結，只回 JSON：{\"summary\": \"...\"}",
                prompt,
                operation="trip.retrospective",
            )
            if isinstance(res, dict) and res.get("summary"):
                narrative = str(res["summary"]).strip()
        except Exception:
            narrative = None

    report_md = _render_markdown(
        stats, rating=clean_rating, pace_feedback=clean_pace,
        notes=clean_notes, narrative=narrative,
    )
    report_html = _render_html(
        stats, rating=clean_rating, pace_feedback=clean_pace,
        notes=clean_notes, narrative=narrative,
    )

    now = _utcnow()
    with get_session() as session:
        row = session.get(TripRetrospective, trip_id)
        if row is None:
            row = TripRetrospective(
                trip_id=trip_id,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
        row.rating = clean_rating
        row.pace_feedback = clean_pace
        row.notes = clean_notes
        row.report_md = report_md
        row.report_html = report_html
        row.stats_json = json.dumps(stats, ensure_ascii=False)
        row.updated_at = now
        _persist_trip_memory(session, trip_id, stats, clean_rating, clean_pace, clean_notes, now)
        session.commit()
        session.refresh(row)
        return _serialize(row)


def get_retrospective(trip_id: str) -> dict | None:
    with get_session() as session:
        row = session.get(TripRetrospective, trip_id)
        return _serialize(row) if row else None


def export_retrospective(trip_id: str, fmt: str = "html") -> dict | None:
    retro = get_retrospective(trip_id)
    if retro is None:
        generated = generate(trip_id)
        if generated.get("error"):
            return None
        retro = generated
    clean_fmt = (fmt or "html").strip().lower()
    if clean_fmt in ("md", "markdown"):
        return {
            "format": "md",
            "media_type": "text/markdown; charset=utf-8",
            "filename": f"{trip_id}-retrospective.md",
            "content": retro["report_md"] or "",
        }
    return {
        "format": "html",
        "media_type": "text/html; charset=utf-8",
        "filename": f"{trip_id}-retrospective.html",
        "content": retro["report_html"] or "",
    }


# ---------- Wave 2 TOOL_SPECS (registered in M3 tool_registry.py) ----------

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "schema": {
            "type": "function",
            "function": {
                "name": "generate_trip_retrospective",
                "description": "彙整行程、造訪景點／餐廳與花費分帳，生成並儲存旅程結束後的回憶日誌與花費覆盤報告（Markdown + HTML）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "trip_id": {"type": "string", "description": "旅程 ID"},
                        "rating": {"type": "integer", "description": "整體評分 1–5（選填）"},
                        "notes": {"type": "string", "description": "旅程心得備註（選填）"},
                    },
                    "required": ["trip_id"],
                },
            },
        },
        "impl": generate,
        "label": lambda a: "📓 生成回憶日誌與覆盤報告",
        "mutating": True,
    }
]
