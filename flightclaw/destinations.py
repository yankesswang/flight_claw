"""目的地推薦：「我不知道要去哪」的答案，3–5 個，不是 40 個。

一個列出四十個城市的清單不是推薦，是把工作丟回給使用者。所以這裡的產出刻意
很小，而且每一個選項都必須帶著**它為什麼在這張清單上**的那一句話：

    預算 NT$25,000、四天、直飛、想避寒：
    峴港最便宜；沖繩天氣較穩；曼谷航班選擇最多。

三個選項、三個不同的理由 —— 這才是有用的。三個都寫「便宜又好玩」等於沒說。
所以最後一步不是排序，是**挑角度**：從通過篩選的城市裡，各挑出在某一個維度
上真的最好的那一個，同一個角度不重複。

篩選用的每一項都必須有依據，沒有依據的就不篩：

  預算    → pricebook 的實際觀測價（沒觀測價的城市直接不在候選裡）
  飛行時間 → 大圓距離推算，標成估算
  直飛    → data/city_tags.csv 查證過的 nonstop_from；沒把握的標「未確認」，
            不會被當成「有直飛」推薦出去
  天氣    → climate.py 的歷史統計，抓過才有；沒抓過就是沒有，不猜
  想看什麼 → data/city_tags.csv 的標籤 ＋ events.py 的季節窗口
  帶小孩／長輩 → city_tags.csv 的 suits，寧可少給
"""

from __future__ import annotations

import csv
import math
import os
import threading
from datetime import date, timedelta

try:
    from . import airports, cities, climate, costs, events, pricebook, trip_cost
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import airports
    import cities
    import climate
    import costs
    import events
    import pricebook
    import trip_cost

TAGS_CSV = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "data", "city_tags.csv")

_lock = threading.Lock()
_tags: dict | None = None

TAG_LABEL = {
    "beach": "海邊", "snow": "雪與滑雪", "foliage": "賞楓", "sakura": "賞櫻",
    "aurora": "極光", "food": "美食", "city": "都會", "nature": "自然風景",
    "onsen": "溫泉", "shopping": "購物", "history": "古蹟歷史",
    "theme_park": "主題樂園", "island": "島嶼", "desert": "沙漠",
    "wildlife": "野生動物", "diving": "潛水浮潛",
}

SUITS_LABEL = {"family": "適合帶小孩", "senior": "適合帶長輩"}

# 巡航速度與起降、滑行、爬升的固定開銷。用來把大圓距離換成「大概飛多久」：
# 這是估算，但誤差通常在 20 分鐘內，足以回答「四小時內飛得到嗎」。
CRUISE_KMH = 830.0
GROUND_MINUTES = 40


def _load_tags() -> dict:
    global _tags
    with _lock:
        if _tags is not None:
            return _tags
        table = {}
        try:
            with open(TAGS_CSV, newline="", encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    table[row["city_code"]] = {
                        "tags": [t for t in (row.get("tags") or "").split(",") if t],
                        "nonstop_from": [t for t in (row.get("nonstop_from") or "").split(",") if t],
                        "suits": [t for t in (row.get("suits") or "").split(",") if t],
                    }
        except OSError:
            table = {}
        _tags = table
        return table


def refresh() -> None:
    global _tags
    with _lock:
        _tags = None


def tag_vocabulary() -> list[dict]:
    return [{"key": k, "label": v} for k, v in TAG_LABEL.items()]


def _great_circle_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(h))


def flight_time_estimate(origin: str, destination: str) -> dict | None:
    a, b = airports.coords_of(origin), airports.coords_of(destination)
    if not a or not b:
        return None
    km = _great_circle_km(a, b)
    minutes = km / CRUISE_KMH * 60 + GROUND_MINUTES
    return {"km": round(km), "minutes": round(minutes),
            "hours": round(minutes / 60, 1), "basis": "大圓距離推算"}


def _season_hits(city_code: str, start: str, end: str) -> list[dict]:
    """這段期間該城市正在發生、而且是「值得為此去」的季節或活動。"""
    return [e for e in events.during(city_code, start, end) if e["tone"] == "good"]


def _warnings(city_code: str, start: str, end: str) -> list[dict]:
    return [e for e in events.during(city_code, start, end) if e["tone"] == "warn"]


def _candidate(origin, destination, depart, back, price, adults, rooms, style) -> dict | None:
    city_code = cities.for_airport(destination) or destination
    tags = _load_tags().get(city_code, {"tags": [], "nonstop_from": [], "suits": []})
    timing = flight_time_estimate(origin, destination)
    weather = climate.outlook(city_code, depart, back or depart)
    season = _season_hits(city_code, depart, back or depart)
    warnings = _warnings(city_code, depart, back or depart)
    profile = costs.city_profile(city_code)

    return {
        "destination": destination,
        "city_code": city_code,
        "city_name": cities.name(city_code),
        "country": airports.country_of(destination),
        "region": airports.region_of(destination),
        "depart": depart,
        "return_date": back,
        "flight_twd": price["min_twd"],
        "flight_median_twd": price["median_twd"],
        "days_observed": price["days_observed"],
        "cheapest_date": price["cheapest_date"],
        "flight_time": timing,
        "nonstop": ("yes" if origin in tags["nonstop_from"]
                    else "unknown" if not tags["nonstop_from"] else "unknown"),
        "tags": tags["tags"],
        "tag_labels": [TAG_LABEL.get(t, t) for t in tags["tags"]],
        "suits": tags["suits"],
        "suits_labels": [SUITS_LABEL.get(s, s) for s in tags["suits"]],
        "weather": {
            "available": weather.get("available"),
            "summary": weather.get("summary"),
            "temp_min": weather.get("temp_min"),
            "temp_max": weather.get("temp_max"),
            "rain_day_pct": weather.get("rain_day_pct"),
            "risks": weather.get("risks") or [],
        },
        "season": season,
        "warnings": warnings,
        "has_cost_data": bool(profile),
        "_adults": adults, "_rooms": rooms, "_style": style,
    }


def _matches(candidate: dict, want_tags: list[str], suits: list[str],
             max_hours: float | None, nonstop_only: bool,
             avoid_rain_pct: int | None) -> tuple[bool, list[str]]:
    """通過／不通過，以及不通過的理由 —— 理由要留著，UI 才說得出『為什麼沒有它』。"""
    reasons = []
    if want_tags and not set(want_tags) & set(candidate["tags"]):
        reasons.append("沒有你想看的類型")
    for need in suits:
        if need not in candidate["suits"]:
            reasons.append(f"沒有標為{SUITS_LABEL.get(need, need)}")
    if max_hours and candidate["flight_time"] and candidate["flight_time"]["hours"] > max_hours:
        reasons.append(f"飛行時間約 {candidate['flight_time']['hours']} 小時，超過你的上限")
    if nonstop_only and candidate["nonstop"] != "yes":
        reasons.append("沒有查證過的直飛航線")
    rain = candidate["weather"].get("rain_day_pct")
    if avoid_rain_pct is not None and rain is not None and rain > avoid_rain_pct:
        reasons.append(f"歷史降雨日約 {rain}%，高於你設的上限")
    if any(w["impact"] in ("closed", "avoid") for w in candidate["warnings"]):
        reasons.append(candidate["warnings"][0]["name"] + "：" + candidate["warnings"][0]["impact_effect"])
    return (not reasons), reasons


# 挑角度的順序＝它們對決策的份量。「最便宜」永遠第一個，因為那是使用者
# 自己說出口的條件；「天氣最穩」第二，因為那是他沒說但會後悔的那個。
ANGLES = [
    ("cheapest", "最便宜", lambda c: c["flight_twd"], False),
    ("weather", "天氣最穩", lambda c: _weather_score(c), True),
    ("most_flights", "航班選擇最多", lambda c: c["days_observed"], True),
    ("shortest", "飛最近", lambda c: (c["flight_time"] or {}).get("minutes", 10**6), False),
    ("season", "剛好遇上season", lambda c: len(c["season"]), True),
    ("value", "整趟最划算", lambda c: -(c.get("trip_total") or 10**9), True),
]


def _weather_score(candidate: dict) -> float:
    """越高越舒服。沒有氣候資料時回 -1，永遠不會被選成「天氣最穩」。"""
    weather = candidate["weather"]
    if not weather.get("available"):
        return -1
    score = 100.0
    rain = weather.get("rain_day_pct")
    if rain is not None:
        score -= rain * 1.2
    high, low = weather.get("temp_max"), weather.get("temp_min")
    if high is not None and low is not None:
        mid = (high + low) / 2
        # 18–26°C 幾乎不扣分，往兩邊每度扣 2 分。
        score -= max(0, abs(mid - 22) - 4) * 2
    for risk in weather.get("risks") or []:
        score -= {"high": 25, "medium": 12, "low": 4}.get(risk.get("severity"), 8)
    return score


def suggest(
    origin: str,
    from_date: str,
    to_date: str,
    nights: int = 4,
    budget_twd: int | None = None,
    want_tags: list[str] | None = None,
    suits: list[str] | None = None,
    max_hours: float | None = None,
    nonstop_only: bool = False,
    avoid_rain_pct: int | None = None,
    adults: int = 2,
    rooms: int = 1,
    style: str = "standard",
    budget_is_total: bool = False,
    limit: int = 4,
) -> dict:
    """回傳少量、每個都說得出理由的選項。"""
    origin = (origin or "").upper()
    want_tags = [t for t in (want_tags or []) if t in TAG_LABEL]
    suits = [s for s in (suits or []) if s in SUITS_LABEL]

    try:
        first = date.fromisoformat(from_date)
        last = date.fromisoformat(to_date)
    except (TypeError, ValueError):
        return {"error": "日期格式需為 YYYY-MM-DD"}
    if last <= first:
        return {"error": "結束日期必須晚於開始日期"}

    observed = pricebook.destinations_with_prices(origin, from_date, to_date)
    if not observed:
        return {"error": "這段期間還沒有任何觀測價格，先跑一次掃描再回來",
                "options": [], "considered": 0}

    candidates = []
    rejected = []
    for destination, price in observed.items():
        if destination == origin:
            continue
        depart = price["cheapest_date"]
        back_dt = date.fromisoformat(depart) + timedelta(days=nights)
        back = back_dt.isoformat()
        candidate = _candidate(origin, destination, depart, back, price,
                               adults, rooms, style)
        # 預算：沒說是不是總預算就當機票預算。總預算要等總成本算完才篩，
        # 所以先放行，後面再擋 —— 提早擋掉會讓「機票貴但住宿便宜」的城市消失。
        if budget_twd and not budget_is_total and candidate["flight_twd"] > budget_twd:
            rejected.append({"destination": destination,
                             "reasons": [f"最低票價 NT${candidate['flight_twd']:,} 超過預算"]})
            continue
        ok, reasons = _matches(candidate, want_tags, suits, max_hours,
                               nonstop_only, avoid_rain_pct)
        if not ok:
            rejected.append({"destination": destination, "city_name": candidate["city_name"],
                             "reasons": reasons})
            continue
        candidates.append(candidate)

    if not candidates:
        return {"error": "沒有同時符合這些條件的目的地，放寬一項再試",
                "options": [], "considered": len(observed),
                "rejected": rejected[:12]}

    # 總成本只算給前面幾名 —— 每個城市一次 trip_cost 不便宜，而且對後段
    # 排不上的城市沒有意義。
    shortlist = sorted(candidates, key=lambda c: c["flight_twd"])[:12]
    for candidate in shortlist:
        cost = trip_cost.estimate(
            origin, candidate["destination"], candidate["depart"], candidate["return_date"],
            adults=adults, rooms=rooms, style=style, flight_twd=candidate["flight_twd"],
        )
        candidate["trip_total"] = cost["total"]["mid"]
        candidate["trip_total_low"] = cost["total"]["low"]
        candidate["trip_total_high"] = cost["total"]["high"]
        candidate["trip_summary"] = cost["summary"]
        candidate["cost_lines"] = cost["lines"]

    if budget_twd and budget_is_total:
        over = [c for c in shortlist if (c.get("trip_total") or 0) > budget_twd]
        shortlist = [c for c in shortlist if c not in over]
        rejected.extend({"destination": c["destination"], "city_name": c["city_name"],
                         "reasons": [f"整趟估算 NT${c['trip_total']:,} 超過總預算"]}
                        for c in over)
    if not shortlist:
        return {"error": "沒有一個目的地的整趟成本落在預算內，把預算或天數放寬一點",
                "options": [], "considered": len(observed), "rejected": rejected[:12]}

    picks, used = [], set()
    for key, label, scorer, higher_is_better in ANGLES:
        if len(picks) >= limit:
            break
        pool = [c for c in shortlist if c["destination"] not in used]
        if not pool:
            break
        best = (max if higher_is_better else min)(pool, key=scorer)
        if key == "weather" and _weather_score(best) < 0:
            continue  # 沒有氣候資料就沒有「天氣最穩」這個角度
        if key == "season" and not best["season"]:
            continue
        used.add(best["destination"])
        picks.append({**best, "angle": key,
                      "angle_label": _angle_label(key, label, best),
                      "why": _why(key, best)})

    for candidate in sorted(shortlist, key=lambda c: c.get("trip_total") or c["flight_twd"]):
        if len(picks) >= limit:
            break
        if candidate["destination"] in used:
            continue
        used.add(candidate["destination"])
        picks.append({**candidate, "angle": "value", "angle_label": "整體均衡",
                      "why": _why("value", candidate)})

    return {
        "origin": origin,
        "from_date": from_date,
        "to_date": to_date,
        "nights": nights,
        "adults": adults,
        "rooms": rooms,
        "filters": {
            "budget_twd": budget_twd, "budget_is_total": budget_is_total,
            "want_tags": want_tags, "suits": suits, "max_hours": max_hours,
            "nonstop_only": nonstop_only, "avoid_rain_pct": avoid_rain_pct,
        },
        "considered": len(observed),
        "passed": len(candidates),
        "options": [{k: v for k, v in p.items() if not k.startswith("_")} for p in picks],
        "rejected": rejected[:12],
        "headline": _headline(picks),
    }


def _angle_label(key: str, label: str, candidate: dict) -> str:
    if key == "season" and candidate["season"]:
        return f"剛好遇上{candidate['season'][0]['name']}"
    return label


def _why(key: str, candidate: dict) -> str:
    name = candidate["city_name"]
    if key == "cheapest":
        return f"{name}最便宜：{candidate['depart']} 出發最低 NT${candidate['flight_twd']:,}"
    if key == "weather":
        return f"{name}天氣較穩：{candidate['weather']['summary']}"
    if key == "most_flights":
        return (f"{name}航班選擇最多：這段期間有 {candidate['days_observed']} 天"
                "掃到可買的價格，日期彈性最大")
    if key == "shortest":
        timing = candidate["flight_time"] or {}
        return f"{name}飛最近：約 {timing.get('hours', '?')} 小時（估算）"
    if key == "season":
        season = candidate["season"][0]
        return f"{name}剛好遇上{season['name']}（{season['display']}）"
    total = candidate.get("trip_total")
    if total:
        return f"{name}整趟最划算：估算 NT${total:,}（含住宿與當地花費）"
    return f"{name}整體均衡"


def _headline(picks: list[dict]) -> str:
    if not picks:
        return "沒有符合的目的地"
    return "；".join(
        f"{p['city_name']}{p['angle_label']}" if p["angle_label"].startswith("剛好")
        else f"{p['city_name']}{p['angle_label']}"
        for p in picks
    ) + "。"
