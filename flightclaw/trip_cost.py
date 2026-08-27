"""整趟旅行成本：把「最低機票」升級成「最划算旅行」。

起點是一個用現有資料就能證明、但這個 App 到目前為止說不出口的事實：

    東京機票便宜 NT$2,100，但住宿比福岡貴 NT$6,800。
    同樣玩 5 天，福岡整體便宜約 NT$4,300。

只看票價的排序會把東京排在前面，而那個排序是錯的 —— 不是誤差，是方向相反。

這個模組的設計重點不是加總，加總很簡單。重點是**不要把觀測值和估算值混成一個
數字**。機票是真的有人報過的價；「一天吃三餐大概多少」不是。所以每一行成本都
帶著自己的 `basis`：

    observed   實際觀測到的報價（機票、已查到的房價、已訂的房間）
    estimated  區域行情估算（每日花費、沒查到房價時的住宿、機場交通）
    fixed      規則決定的固定金額（簽證費、觀光稅）

總額因此是一個**區間加一個下限**，而不是一個假裝很準的數字：
「已確定 NT$19,400，加上估算後大約 NT$34,000–41,000」。使用者一眼就看得出
哪一段是硬的、哪一段是軟的，也就知道還要不要去查住宿。

`overrides` 讓使用者把任何一行改成自己的數字（「住宿我實際付 12,000」），
改過的那一行永遠不會再飄回估算值。
"""

from __future__ import annotations

import json
from datetime import date

try:
    from . import airlines, cities, costs, events, pricebook, settings
    from .database import (
        StayBooking, StayProperty, StayPropertyQuote, StayQuote, StayTrack, get_session,
    )
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import airlines
    import cities
    import costs
    import events
    import pricebook
    import settings
    from database import (
        StayBooking, StayProperty, StayPropertyQuote, StayQuote, StayTrack, get_session,
    )

OBSERVED = "observed"
ESTIMATED = "estimated"
FIXED = "fixed"

BASIS_LABEL = {
    OBSERVED: "實際報價",
    ESTIMATED: "區域行情估算",
    FIXED: "規費／固定金額",
}

# 廉航基本票不含托運時，來回加購一件行李的常見金額（TWD）。線上加購比機場
# 便宜很多，這裡取線上價的中間值 —— 這筆錢是「看起來便宜」與「實際多少」
# 之間最常見的一道落差，不列出來的話比價本身就是失真的。
LCC_BAG_ROUNDTRIP = 1400
# 廉航幾乎都要付費選位；兩個人坐一起是多數人會付的錢。
LCC_SEAT_ROUNDTRIP = 600


def _cost_line(key, label, basis, low, mid, high, note=None, source=None, detail=None):
    return {
        "key": key, "label": label, "basis": basis,
        "basis_label": BASIS_LABEL.get(basis, basis),
        "low": round(low), "mid": round(mid), "high": round(high),
        "note": note, "source": source, "detail": detail,
    }


# ---------- 住宿：先找真的，找不到才估 ----------

def stay_component(city_code: str, checkin: str, checkout: str,
                   rooms: int, stay_track_id: str | None = None) -> dict:
    """這幾晚的住宿要多少，以及那個數字有多硬。

    順序就是可信度的順序，而且不會往下掉一層就不說：已經訂了的房間是事實，
    釘選物件的最新報價是報價，城市分位帶是市場，最後才是區域行情估算。
    """
    nights = _nights(checkin, checkout)
    if nights <= 0:
        return {"basis": ESTIMATED, "nights": 0, "nightly": None,
                "total": 0, "low": 0, "high": 0, "note": "日期無效"}

    with get_session() as session:
        if stay_track_id:
            booking = (
                session.query(StayBooking)
                .filter(StayBooking.stay_track_id == stay_track_id,
                        StayBooking.cancelled_at.is_(None))
                .order_by(StayBooking.booked_at.desc())
                .first()
            )
            if booking and (booking.booked_twd or booking.booked_price):
                nightly = booking.booked_twd or booking.booked_price
                total = nightly * nights * rooms
                return {"basis": OBSERVED, "nights": nights, "nightly": round(nightly),
                        "total": round(total), "low": round(total), "high": round(total),
                        "source": "已訂房",
                        "note": f"已訂 NT${round(nightly):,}／晚，這是已經確定的金額",
                        "free_cancel_until": booking.free_cancel_until}

            track = session.get(StayTrack, stay_track_id)
            if track and track.property_id:
                quote = (
                    session.query(StayPropertyQuote)
                    .filter(StayPropertyQuote.property_id == track.property_id,
                            StayPropertyQuote.checkin == checkin,
                            StayPropertyQuote.nights == nights)
                    .order_by(StayPropertyQuote.fetched_at.desc())
                    .first()
                )
                if quote and (quote.price_twd or quote.price):
                    nightly = quote.price_twd or quote.price
                    prop = session.get(StayProperty, track.property_id)
                    total = nightly * nights * rooms
                    return {"basis": OBSERVED, "nights": nights, "nightly": round(nightly),
                            "total": round(total), "low": round(total), "high": round(total),
                            "source": prop.name if prop else quote.provider,
                            "note": f"追蹤中的「{prop.name if prop else '物件'}」最新報價"}

        band = (
            session.query(StayQuote)
            .filter(StayQuote.city_code == city_code,
                    StayQuote.checkin == checkin,
                    StayQuote.nights == nights)
            .order_by(StayQuote.fetched_at.desc())
            .first()
        )
        if band and band.p50_twd:
            low = (band.p25 or band.p50_twd) * nights * rooms
            mid = band.p50_twd * nights * rooms
            high = (band.p75 or band.p50_twd) * nights * rooms
            return {"basis": OBSERVED, "nights": nights, "nightly": round(band.p50_twd),
                    "total": round(mid), "low": round(low), "high": round(high),
                    "source": band.provider or "市場分位帶",
                    "note": f"這幾天該城市 3★+ 的實際價格帶（{band.sample_count} 筆樣本）"}

    estimate = costs.stay_estimate(city_code)
    if not estimate:
        return {"basis": ESTIMATED, "nights": nights, "nightly": None,
                "total": None, "low": None, "high": None,
                "note": "這個城市還沒有住宿參考資料"}
    return {
        "basis": ESTIMATED, "nights": nights, "nightly": estimate["p50"],
        "total": round(estimate["p50"] * nights * rooms),
        "low": round(estimate["p25"] * nights * rooms),
        "high": round(estimate["p75"] * nights * rooms),
        "source": "區域行情",
        "confidence": estimate["confidence"],
        "note": estimate["note"],
    }


def _nights(checkin: str, checkout: str) -> int:
    try:
        return max((date.fromisoformat(checkout) - date.fromisoformat(checkin)).days, 0)
    except (TypeError, ValueError):
        return 0


# ---------- 行李與選位 ----------

def baggage_component(airline: str | None, adults: int) -> dict | None:
    """廉航基本票不含托運時，把那筆錢算進來。

    這是「看起來便宜」的最大單一來源：一張比全服務航空便宜 NT$1,200 的廉航
    票，加上來回托運與選位之後常常反而比較貴。不加進來的比較是無效的。
    """
    policy = airlines.policy(airline) if hasattr(airlines, "policy") else None
    if policy is None:
        policy = _policy_fallback(airline)
    if not policy:
        return None
    if policy.get("type") != "LCC" or policy.get("checked_kg"):
        return {"needed": False, "policy": policy, "total": 0}
    total = (LCC_BAG_ROUNDTRIP + LCC_SEAT_ROUNDTRIP) * adults
    return {
        "needed": True, "policy": policy, "total": total,
        "note": (f"{policy['airline']} 是廉航且基本票不含托運，"
                 f"來回加購行李約 NT${LCC_BAG_ROUNDTRIP:,}、選位約 "
                 f"NT${LCC_SEAT_ROUNDTRIP:,}／人"),
    }


_POLICY_CACHE: dict | None = None


def _policy_fallback(airline: str | None) -> dict | None:
    """讀 data/airline_policy.csv。放在這裡而不是 airlines.py，是為了不去動
    另一個模組 —— 它的責任是中英文名對照，行李規則是另一件事。"""
    global _POLICY_CACHE
    if _POLICY_CACHE is None:
        import csv
        import os

        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "data", "airline_policy.csv")
        table = {}
        try:
            with open(path, newline="", encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    table[row["airline"].lower()] = {
                        "airline": row["airline"],
                        "airline_zh": airlines.AIRLINE_ZH.get(row["airline"], row["airline"]),
                        "type": row.get("type"),
                        "checked_kg": int(row.get("checked_kg") or 0),
                        "carry_on_kg": int(row.get("carry_on_kg") or 0),
                        "seat_fee": row.get("seat_fee"),
                        "note": row.get("note"),
                    }
        except OSError:
            table = {}
        _POLICY_CACHE = table
    if not airline:
        return None
    return _POLICY_CACHE.get(airline.strip().lower())


def airline_policy(airline: str | None) -> dict | None:
    return _policy_fallback(airline)


# ---------- 主入口 ----------

def estimate(
    origin: str,
    destination: str,
    depart: str,
    return_date: str | None,
    adults: int = 2,
    rooms: int = 1,
    style: str = "standard",
    flight_twd: float | None = None,
    airline: str | None = None,
    stay_track_id: str | None = None,
    overrides: dict | None = None,
    include_home_transfer: bool = True,
) -> dict:
    """一趟旅行的完整成本，每一行都標明是報價還是估算。"""
    origin, destination = (origin or "").upper(), (destination or "").upper()
    overrides = overrides or {}
    adults = max(1, adults)
    rooms = max(1, rooms)

    city_code = cities.for_airport(destination) or destination
    profile = costs.city_profile(city_code)
    nights = _nights(depart, return_date) if return_date else 0
    days = nights + 1 if return_date else 1

    lines: list[dict] = []

    # --- 機票 ---
    if flight_twd is None:
        quote = pricebook.RoutePrices(origin, destination,
                                      [d for d in (depart, return_date) if d]).quote(depart, return_date)
        flight_twd = (quote or {}).get("twd")
        flight_basis = (quote or {}).get("basis_label")
        airline = airline or (quote or {}).get("airline")
    else:
        flight_basis = "已輸入的票價"
    if flight_twd:
        total_air = flight_twd * adults
        lines.append(_cost_line(
            "flight", f"機票 × {adults} 人", OBSERVED, total_air, total_air, total_air,
            note=f"每人 NT${round(flight_twd):,}",
            source=flight_basis,
        ))
    else:
        lines.append(_cost_line("flight", f"機票 × {adults} 人", ESTIMATED, 0, 0, 0,
                                note="這條航線這個日期還沒有觀測價"))

    # --- 住宿 ---
    if return_date and nights > 0:
        stay = stay_component(city_code, depart, return_date, rooms, stay_track_id)
        if stay.get("total") is not None:
            lines.append(_cost_line(
                "stay", f"住宿 {nights} 晚 × {rooms} 間",
                stay["basis"], stay["low"], stay["total"], stay["high"],
                note=stay.get("note"), source=stay.get("source"),
                detail={"nightly": stay.get("nightly"),
                        "free_cancel_until": stay.get("free_cancel_until")},
            ))
        else:
            lines.append(_cost_line("stay", f"住宿 {nights} 晚", ESTIMATED, 0, 0, 0,
                                    note=stay.get("note")))

    # --- 機場交通 ---
    if profile:
        transfer = profile["transfer"] * 2 * adults
        lines.append(_cost_line(
            "transfer_dest", f"{cities.name(city_code)}機場往返市區 × {adults} 人",
            ESTIMATED, transfer * 0.8, transfer, transfer * 1.4,
            note=profile.get("transfer_label"),
            detail={"minutes": profile.get("transfer_min")},
        ))
    if include_home_transfer:
        home = costs.for_airport(origin)
        if home:
            home_transfer = home["transfer"] * 2 * adults
            lines.append(_cost_line(
                "transfer_home", f"出發地機場往返 × {adults} 人",
                ESTIMATED, home_transfer * 0.6, home_transfer, home_transfer * 1.6,
                note=home.get("transfer_label"),
            ))

    # --- 當地每日花費 ---
    if profile:
        low, high = costs.daily_band(profile, style)
        lines.append(_cost_line(
            "daily", f"當地每日花費 {days} 天 × {adults} 人",
            ESTIMATED, low * days * adults, (low + high) / 2 * days * adults,
            high * days * adults,
            note=f"每人每天約 NT${low:,}–{high:,}（{_STYLE_LABEL.get(style, style)}）",
            source=costs.CONFIDENCE_LABEL.get(profile.get("confidence")),
        ))

    # --- 行李與選位 ---
    bags = baggage_component(airline, adults)
    if bags and bags.get("needed"):
        lines.append(_cost_line(
            "baggage", "托運行李與選位", ESTIMATED,
            bags["total"] * 0.7, bags["total"], bags["total"] * 1.3,
            note=bags["note"],
        ))

    # --- 簽證與稅費 ---
    visa = costs.visa_for_airport(destination)
    if visa and visa.get("cost_twd"):
        amount = visa["cost_twd"] * adults
        lines.append(_cost_line(
            "visa", f"{visa['label']} × {adults} 人", FIXED, amount, amount, amount,
            note=visa.get("note"), source=visa.get("source"),
        ))
    for item in events.during(city_code, depart, return_date or depart):
        if item.get("impact") == "cost":
            lines.append(_cost_line(
                "local_tax", item["name"], FIXED, 0, 0, 0,
                note=item.get("note"), source=item.get("source"),
            ))

    # --- 使用者覆寫 ---
    for line in lines:
        if line["key"] in overrides and overrides[line["key"]] is not None:
            value = float(overrides[line["key"]])
            line.update({"low": round(value), "mid": round(value), "high": round(value),
                         "basis": OBSERVED, "basis_label": "你輸入的實際金額",
                         "overridden": True})

    observed = sum(l["mid"] for l in lines if l["basis"] in (OBSERVED, FIXED))
    low = sum(l["low"] for l in lines)
    mid = sum(l["mid"] for l in lines)
    high = sum(l["high"] for l in lines)
    estimated_share = (mid - observed) / mid if mid else 0

    return {
        "origin": origin,
        "destination": destination,
        "city_code": city_code,
        "city_name": cities.name(city_code),
        "depart": depart,
        "return_date": return_date,
        "nights": nights,
        "days": days,
        "adults": adults,
        "rooms": rooms,
        "style": style,
        "style_label": _STYLE_LABEL.get(style, style),
        "lines": lines,
        "total": {"low": round(low), "mid": round(mid), "high": round(high)},
        "per_person": {"low": round(low / adults), "mid": round(mid / adults),
                       "high": round(high / adults)},
        "observed_twd": round(observed),
        "estimated_twd": round(mid - observed),
        "estimated_share": round(estimated_share * 100),
        "has_city_data": bool(profile),
        "summary": _summary(round(observed), round(low), round(high), adults, days,
                            bool(profile)),
    }


_STYLE_LABEL = {"saver": "省著花", "standard": "標準", "comfort": "舒服玩"}


def _summary(observed: int, low: int, high: int, adults: int, days: int,
             has_city_data: bool) -> str:
    if not has_city_data:
        return (f"已確定 NT${observed:,}。這個城市還沒有當地花費資料，"
                "所以只算得出機票與住宿的部分。")
    return (f"已確定 NT${observed:,}，加上估算後整趟約 NT${low:,}–{high:,}"
            f"（{adults} 人 {days} 天，每人約 NT${low // adults:,}–{high // adults:,}）。")


# ---------- 比較 ----------

def compare(options: list[dict]) -> dict:
    """兩個以上目的地／日期的總成本比較，附上「為什麼是這個結論」的那一句。

    刻意輸出一整句話而不是一張表：使用者要的結論是
    「同樣玩 5 天，福岡整體便宜約 NT$4,300」，而那句話需要知道兩邊哪一項差最多
    —— 一張並排的表格把這個工作丟回給讀的人。
    """
    priced = [o for o in options if o.get("total")]
    if len(priced) < 2:
        return {"options": options, "verdict": None}

    ranked = sorted(priced, key=lambda o: o["total"]["mid"])
    best, runner = ranked[0], ranked[1]
    gap = runner["total"]["mid"] - best["total"]["mid"]

    # 哪一行差最多 —— 那就是這個比較真正在講的事情。
    by_key = {}
    for option in (best, runner):
        for line in option["lines"]:
            by_key.setdefault(line["key"], {})[option["destination"]] = line["mid"]
    swings = []
    for key, values in by_key.items():
        if len(values) < 2:
            continue
        items = list(values.items())
        swings.append((abs(items[0][1] - items[1][1]), key, items))
    swings.sort(reverse=True)

    detail = ""
    if swings:
        _, key, items = swings[0]
        label = next((l["label"] for l in best["lines"] if l["key"] == key), key)
        cheaper, dearer = sorted(items, key=lambda kv: kv[1])
        detail = (f"差距主要在「{label}」："
                  f"{cheaper[0]} NT${cheaper[1]:,}，{dearer[0]} NT${dearer[1]:,}。")

    return {
        "options": ranked,
        "winner": best["destination"],
        "gap_twd": round(gap),
        "verdict": (f"同樣玩 {best['days']} 天，{best['city_name']}整體便宜約 "
                    f"NT${round(gap):,}。{detail}"),
    }
