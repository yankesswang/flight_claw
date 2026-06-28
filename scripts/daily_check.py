#!/usr/bin/env python3
"""
Standalone daily price checker — runs independently of the FastAPI server.
Reads tracked flights from DB, fetches latest prices, and saves history back.
Sends Telegram alerts when BUY_NOW, price drops ≥ threshold, or target reached.

Usage:
    python3 scripts/daily_check.py
"""

import os
import sys
import json
import urllib.request
from datetime import datetime, timezone

# Resolve paths
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLIGHTCLAW = os.path.join(ROOT, "flightclaw")
SCRIPTS    = os.path.join(FLIGHTCLAW, "scripts")
sys.path.insert(0, FLIGHTCLAW)
sys.path.insert(0, SCRIPTS)

from database import PriceHistory, TrackedFlight, get_session, init_db
from advice import build_price_advice
from helpers import build_filters
from search_utils import search_with_currency


# ---------- .env loader ----------

def _load_env(env_path: str):
    """Parse key=value lines from a .env file into os.environ (no override)."""
    try:
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                val = val.strip().strip('"').strip("'")
                os.environ.setdefault(key, val)
    except FileNotFoundError:
        pass


# Load root .env (two levels up from this script)
_load_env(os.path.join(ROOT, "..", ".env"))
_load_env(os.path.join(ROOT, ".env"))


# ---------- Telegram helpers ----------

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("ADMIN_ID", "")

_AIRPORT_NAMES = {
    # Taiwan
    "TPE": "台北",
    # Japan
    "NRT": "東京成田", "HND": "東京羽田", "KIX": "大阪",   "NGO": "名古屋",
    "CTS": "札幌",     "FUK": "福岡",     "OKA": "沖繩",   "SDJ": "仙台",
    "HIJ": "廣島",     "KOJ": "鹿兒島",   "FKS": "福島",   "AXT": "秋田",
    "HNA": "花卷",     "KIJ": "新潟",     "KMQ": "小松",   "TOY": "富山",
    "YGJ": "米子",     "OKJ": "岡山",     "TAK": "高松",   "MYJ": "松山",
    "KCZ": "高知",     "KMI": "宮崎",     "KMJ": "熊本",   "OIT": "大分",
    "HKD": "函館",     "AKJ": "旭川",     "IBR": "茨城",   "HSG": "佐賀",
    # Korea
    "ICN": "首爾",
    # Europe
    "LHR": "倫敦",     "LGW": "倫敦蓋威克", "MAN": "曼徹斯特", "EDI": "愛丁堡",
    "CDG": "巴黎",     "ORY": "巴黎奧利",   "LYS": "里昂",    "NCE": "尼斯",
    "FRA": "法蘭克福", "MUC": "慕尼黑",     "BER": "柏林",    "HAM": "漢堡",
    "DUS": "杜塞爾多夫","STR": "斯圖加特",  "NUE": "紐倫堡",
    "AMS": "阿姆斯特丹","BRU": "布魯塞爾",  "LUX": "盧森堡",
    "ZRH": "蘇黎世",   "GVA": "日內瓦",
    "MAD": "馬德里",   "BCN": "巴塞隆納",   "LIS": "里斯本",  "OPO": "波爾圖",
    "FCO": "羅馬",     "MXP": "米蘭",       "VCE": "威尼斯",
    "VIE": "維也納",   "PRG": "布拉格",     "BUD": "布達佩斯","WAW": "華沙",
    "KRK": "克拉科夫", "SOF": "索菲亞",     "BEG": "貝爾格勒","ZAG": "薩格勒布",
    "OTP": "布加勒斯特","ATH": "雅典",      "SKG": "塞薩洛尼基","HER": "赫拉克利翁",
    "RHO": "羅德島",   "LCA": "拉納卡",     "MLA": "馬爾他",
    "HEL": "赫爾辛基", "TLL": "塔林",       "RIX": "里加",    "VNO": "維爾紐斯",
    "CPH": "哥本哈根", "ARN": "斯德哥爾摩", "OSL": "奧斯陸",  "GOT": "哥德堡",
    "BGO": "卑爾根",   "SVG": "斯塔萬格",   "TRD": "特倫赫姆","TOS": "特羅姆瑟",
    "BLL": "比隆",     "KEF": "雷克雅維克",
    "DUB": "都柏林",   "LJU": "盧比安納",   "SKP": "斯科普里","PRN": "普里斯提納",
    "TIA": "地拉那",   "TGD": "波德哥里察", "SJJ": "塞拉耶佛","PMI": "帕爾馬",
    "IST": "伊斯坦堡", "SAW": "伊斯坦堡薩比哈",
}


def _airport_label(code: str) -> str:
    name = _AIRPORT_NAMES.get(code.upper())
    return f"{name}({code})" if name else code
_DROP_THRESHOLD_PCT = 8.0   # flag when price drops ≥ this %
_MAX_ALERTS = 5              # cap on flagged flights per digest


def _valid_price(price) -> bool:
    return price is not None and price > 0


def _tg_send(text: str) -> bool:
    """Send a Telegram message. Returns True on success."""
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = json.dumps({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }).encode()
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status == 200
    except Exception as e:
        print(f"  [Telegram] 發送失敗: {e}")
        return False


def _fmt_timing(outbound, ret) -> str:
    """Extract dep→arr times from flight legs. Returns e.g. '去 08:30→13:45  回 18:00→22:15'"""
    def _leg_times(f):
        if not f or not getattr(f, "legs", None):
            return None
        dep = f.legs[0].departure_datetime.strftime("%H:%M")
        arr = f.legs[-1].arrival_datetime.strftime("%H:%M")
        return f"{dep}→{arr}"

    out_t = _leg_times(outbound)
    if ret is None:
        return f"出發 {out_t}" if out_t else ""
    ret_t = _leg_times(ret)
    parts = []
    if out_t:
        parts.append(f"去 {out_t}")
    if ret_t:
        parts.append(f"回 {ret_t}")
    return "  ".join(parts)


def _check_alert(price: float, currency: str, airline,  # noqa: ARG001
                 prev_price: float | None, advice: dict,
                 target_price: float | None) -> list[str]:
    """Return list of alert reason strings, empty if nothing notable."""
    reasons = []
    action = advice.get("action", "WAIT")
    score = advice.get("score", 0)

    if prev_price and prev_price > 0:
        drop_pct = ((prev_price - price) / prev_price) * 100
        if drop_pct >= _DROP_THRESHOLD_PCT:
            reasons.append(f"📉 跌 {drop_pct:.0f}%（{prev_price:,.0f}→{price:,.0f} {currency}）")

    if target_price and price <= target_price:
        reasons.append(f"🎯 達目標價 {target_price:,.0f} {currency}")

    if action == "BUY_NOW":
        reasons.append(f"🔥 BUY NOW（{score}分）")

    return reasons


def _send_digest(alerts: list[dict], ok: int, skipped: int, errors: int):
    """Send one batched digest message. alerts is a list of dicts."""
    if not alerts:
        # No notable events — still send a quiet daily summary
        msg = (
            f"✈️ <b>FlightClaw 每日報告</b> {datetime.now().strftime('%m/%d')}\n"
            f"已更新 {ok} 筆，{skipped} 查無結果，{errors} 錯誤\n"
            f"今日無特別提醒。"
        )
        _tg_send(msg)
        return

    lines = [
        f"✈️ <b>FlightClaw 每日報告</b> {datetime.now().strftime('%m/%d')}",
        f"更新 {ok} 筆 ｜ {len(alerts)} 則提醒",
        "",
    ]
    for a in alerts[:_MAX_ALERTS]:
        orig, dest = a["route"].split(" → ")
        label = f"{_airport_label(orig)} → {_airport_label(dest)}"
        lines.append(f"<b>{label}</b>")
        lines.append(f"  {a['trip_type']}")
        if a.get("timing"):
            lines.append(f"  🕐 {a['timing']}")
        lines.append(f"  {a['price']:,.0f} {a['currency']} • {a['airline'] or '?'}")
        for r in a["reasons"]:
            lines.append(f"  {r}")
        lines.append(f'  <a href="{a["url"]}">Google Flights</a>')
        lines.append("")

    if len(alerts) > _MAX_ALERTS:
        lines.append(f"…及另外 {len(alerts) - _MAX_ALERTS} 則（詳見 check.log）")

    _tg_send("\n".join(lines))


# ---------- Booking URL ----------

def booking_url(origin: str, destination: str, date: str, return_date: str | None, currency: str | None):
    cur = (currency or "TWD").upper()
    if return_date:
        flt = f"{origin}.{destination}.{date}*{destination}.{origin}.{return_date}"
    else:
        flt = f"{origin}.{destination}.{date}"
    return f"https://www.google.com/travel/flights?hl=zh-TW&curr={cur}#flt={flt}"


# ---------- Main ----------

def run():
    init_db()

    with get_session() as session:
        # Only check manually-tracked flights. The thousands of "-OW" rows are
        # full-year scan data owned by scan_fullyear.py (03:00); re-querying them
        # here every day at 09:00 multiplied request volume ~17x and was the main
        # driver of Google Flights HTTP 429 rate-limiting.
        flights = (
            session.query(TrackedFlight)
            .filter(~TrackedFlight.id.like("%-OW"))
            .all()
        )

    if not flights:
        print("No flights tracked.")
        return

    now = datetime.now(timezone.utc)
    ok = 0
    skipped = 0
    errors = 0
    alerts: list[dict] = []

    for flight in flights:
        route = f"{flight.origin} → {flight.destination} ({flight.date})"
        try:
            filters = build_filters(
                flight.origin, flight.destination,
                flight.date, flight.return_date,
                str(flight.cabin), str(flight.stops),
            )
            results, currency = search_with_currency(filters, top_n=1)
        except Exception as e:
            print(f"  ✗ {route}: {e}")
            errors += 1
            continue

        if not results:
            print(f"  — {route}: 查無結果（票尚未開賣）")
            skipped += 1
            continue

        result, _token = results[0]
        if isinstance(result, tuple):
            outbound, ret = result
            price = round(outbound.price + ret.price, 2)
            airline = outbound.legs[0].airline.name if outbound.legs else None
            timing = _fmt_timing(outbound, ret)
        else:
            price = round(result.price, 2)
            airline = result.legs[0].airline.name if result.legs else None
            timing = _fmt_timing(result, None)
        if not _valid_price(price):
            print(f"  — {route}: 無效價格（{price}），略過寫入")
            skipped += 1
            continue
        url = booking_url(flight.origin, flight.destination, flight.date, flight.return_date, currency)

        # Grab previous price before writing
        with get_session() as session:
            prev_histories = (
                session.query(PriceHistory)
                .filter(PriceHistory.flight_id == flight.id, PriceHistory.best_price.isnot(None))
                .order_by(PriceHistory.timestamp.desc())
                .limit(1)
                .all()
            )
            prev_price = prev_histories[0].best_price if prev_histories else None

        with get_session() as session:
            history_row = PriceHistory(
                flight_id=flight.id,
                timestamp=now,
                best_price=price,
                airline=airline,
                booking_url=url,
            )
            session.add(history_row)
            tracked = session.get(TrackedFlight, flight.id)
            if tracked:
                tracked.currency = currency
                tracked.price_history.append(history_row)
                advice = build_price_advice(tracked.date, tracked.target_price, tracked.price_history, now=now)
            else:
                advice = {"action": "WAIT", "score": 0, "reasons": []}
            session.commit()

        print(
            f"  ✓ {route}: {price:,.0f} {currency} ({airline})"
            f" | 建議: {advice['action']} ({advice['score']})"
        )
        ok += 1

        # Collect alerts (no per-flight sends)
        reasons = _check_alert(price, currency, airline, prev_price, advice, flight.target_price)
        if reasons:
            trip_type = f"去 {flight.date} 回 {flight.return_date}" if flight.return_date else f"單趟 {flight.date}"
            alerts.append({
                "route": f"{flight.origin} → {flight.destination}",
                "trip_type": trip_type,
                "timing": timing,
                "price": price,
                "currency": currency,
                "airline": airline,
                "reasons": reasons,
                "url": url,
            })

    # One digest message at the end
    _send_digest(alerts, ok, skipped, errors)
    print(f"\n完成：✓ {ok}  — {skipped} 查無結果  ✗ {errors} 錯誤  📨 {len(alerts)} 則提醒（已彙整發送）")


if __name__ == "__main__":
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] FlightClaw 每日價格刷新")
    run()
