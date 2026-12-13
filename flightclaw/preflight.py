"""訂票前檢查：讓「看起來便宜」跟「實際很麻煩」在按下購買之前就分開。

這個模組處理的是一整類同形狀的損失：票面便宜 NT$1,500，但要自己在第三國轉機、
行李要另外買、抵達時已經沒有機場捷運。每一項單獨看都不大，加起來常常超過當初
省下來的那筆錢，而且它們全都寫在訂票頁上 —— 只是分散在七個地方，沒有人會全部
點開看。

所以這裡不做預測，只做**歸集**：把已知的事實排成一張清單，按「會不會讓你損失
錢或趕不上飛機」排序。

三個等級：
    warn      會出事的：轉機 40 分鐘、需要過境簽、跨機場自理
    caution   會多花錢或多花力氣的：廉航沒行李、紅眼、抵達太晚
    info      該知道但不影響決策的：這是單程價、這班要換航廈

刻意不做的事：不去猜「這個價格會不會漲」。那是 advice.py 的工作，而且把預測
混進事實清單裡，會讓整張清單的可信度一起被拉下來。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

try:
    from . import airlines, airports, cities, climate, costs, events, trip_cost
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import airlines
    import airports
    import cities
    import climate
    import costs
    import events
    import trip_cost

WARN, CAUTION, INFO = "warn", "caution", "info"
LEVEL_RANK = {WARN: 3, CAUTION: 2, INFO: 1}

# 轉機時間門檻（分鐘）。國際線同一張票的官方最低銜接時間通常是 45–90 分鐘，
# 但那是「理論上來得及」，不是「行李跟得上」。90 分鐘以下就值得說一聲。
TIGHT_CONNECTION = 90
DANGEROUS_CONNECTION = 50
# 自己買兩段票時要留的緩衝：行李不直掛、前段誤點後段不負責。
SELF_TRANSFER_SAFE = 180

# 對中華民國護照而言，「只是轉機」也需要事先辦好文件的國家。這一條是清單上
# 最貴的一個錯誤 —— 沒有 ESTA 的人在桃園就會被拒絕登機，票直接作廢。
TRANSIT_RULES = {
    "美國": ("需要 ESTA（或美簽）", "美國沒有國際轉機區：即使只是轉機也要入境通關、"
                                   "提領行李再重新託運，沒有 ESTA 會在出發地就被拒絕登機。"),
    "加拿大": ("需要 eTA 或加拿大過境許可", "加拿大轉機同樣要通關，必須先申請 eTA。"),
    "英國": ("可能需要英國 ETA", "2025 起英國實施 ETA。部分機場與航廈的轉機也需要，"
                                 "跨航廈或需入境的轉機一定要。"),
    "紐西蘭": ("需要 NZeTA", "轉機也要 NZeTA。"),
    "中國": ("依城市不同有 24／144 小時過境免簽", "要確認該機場是否適用，以及是否需要出海關。"),
}

# 城市層級的機場提醒：真的會讓人跑錯地方的那幾個。
AIRPORT_NOTES = {
    "NRT": "成田距東京市區約 60 公里，進市區要一小時以上",
    "HND": "羽田離市區近很多，若同時有 NRT 與 HND 的選項，時間成本差一小時",
    "KIX": "關西機場進大阪市區約 45–60 分鐘",
    "CTS": "新千歲機場到札幌市區約 40 分鐘",
    "IST": "伊斯坦堡新機場距市區約 40 公里",
    "LGW": "蓋威克不是希斯洛，兩者相距約 75 公里",
    "STN": "史坦斯特距倫敦市中心約 60 公里",
    "NYO": "斯德哥爾摩 Skavsta 其實在 100 公里外的 Nyköping",
    "HHN": "法蘭克福 Hahn 距法蘭克福市區約 120 公里",
    "MXP": "米蘭馬爾彭薩距市區約 50 公里",
    "ICN": "仁川距首爾市區約 50 公里，金浦近很多",
}


def _leg_field(leg: dict, *names):
    for name in names:
        if leg.get(name):
            return leg[name]
    return None


def _parse_hhmm(value: str | None) -> int | None:
    """HH:MM → 從午夜起算的分鐘。"""
    if not value or ":" not in value:
        return None
    try:
        hour, minute = value.split(":")[:2]
        return int(hour) * 60 + int(minute)
    except ValueError:
        return None


def _normalize(legs: list[dict]) -> list[dict]:
    """把兩代 legs_json 的欄位名統一。舊列用 from/to/dep/arr，新的用全名。"""
    out = []
    for leg in legs or []:
        out.append({
            "airline": _leg_field(leg, "airline"),
            "airline_code": _leg_field(leg, "airline_code"),
            "flight_number": _leg_field(leg, "flight_number"),
            "from": _leg_field(leg, "from", "departure_airport"),
            "to": _leg_field(leg, "to", "arrival_airport"),
            "dep": _leg_field(leg, "dep", "departure_time"),
            "arr": _leg_field(leg, "arr", "arrival_time"),
        })
    return out


def _item(level, key, title, detail, action=None, source=None):
    return {"level": level, "rank": LEVEL_RANK[level], "key": key,
            "title": title, "detail": detail, "action": action, "source": source}


def _layovers(legs: list[dict]) -> list[dict]:
    """每一段轉機：地點、停留多久、是否跨機場、是否換航空公司。

    只有 HH:MM 沒有日期，所以「下一段比上一段早」一律當成跨日 —— 這對正常的
    行程是對的，對停留超過 24 小時的（其實是 stopover 不是 layover）會低估，
    那種情況會另外被標成「停留很久」而不是被當成短轉機。
    """
    out = []
    for first, second in zip(legs, legs[1:]):
        arr = _parse_hhmm(first.get("arr"))
        dep = _parse_hhmm(second.get("dep"))
        minutes = None
        if arr is not None and dep is not None:
            minutes = dep - arr
            if minutes < 0:
                minutes += 24 * 60
        out.append({
            "at": first.get("to"),
            "next_from": second.get("to") and second.get("from"),
            "minutes": minutes,
            "cross_airport": bool(first.get("to") and second.get("from")
                                  and first["to"] != second["from"]),
            "change_airline": bool(first.get("airline") and second.get("airline")
                                   and first["airline"] != second["airline"]),
            "airline_in": first.get("airline"),
            "airline_out": second.get("airline"),
        })
    return out


def check(
    origin: str,
    destination: str,
    depart: str,
    return_date: str | None = None,
    legs: list[dict] | None = None,
    return_legs: list[dict] | None = None,
    airline: str | None = None,
    price_basis: str | None = None,
    price_twd: float | None = None,
    adults: int = 1,
    booking_url: str | None = None,
) -> dict:
    """訂票前該知道的所有事，一張排好序的清單。"""
    origin, destination = (origin or "").upper(), (destination or "").upper()
    items: list[dict] = []
    out_legs = _normalize(legs)
    back_legs = _normalize(return_legs)

    # ---- 1. 這是不是來回總價 ----
    if price_basis == "legs":
        items.append(_item(
            INFO, "price_basis", "這是去程＋回程兩張單程票加起來的價格",
            "不是一張來回票的報價。航空公司常把來回票定得比兩張單程便宜（也有相反的），"
            "實際結帳金額可能不同。",
            action="到訂票頁用來回搜尋確認一次"))
    elif price_basis == "partial":
        items.append(_item(
            WARN, "price_basis", "只有單邊有觀測價",
            "另一段還沒掃到價格，這個數字不能當成來回票價。",
            action="先查另一段，或直接到訂票頁搜來回"))
    elif return_date and price_basis == "observed":
        items.append(_item(INFO, "price_basis", "這是來回總價",
                           "已追蹤的來回組合，數字就是整趟機票。"))
    elif not return_date:
        items.append(_item(INFO, "price_basis", "這是單程價",
                           "回程要另外算。"))

    # ---- 2. 托運行李與選位 ----
    carrier = airline or (out_legs[0]["airline"] if out_legs else None)
    policy = trip_cost.airline_policy(carrier)
    if policy:
        zh = policy.get("airline_zh") or policy["airline"]
        bd = trip_cost.baggage_breakdown(carrier, adults) or {}
        if policy["type"] == "LCC" and not policy["checked_kg"]:
            extra = bd.get("total") or (trip_cost.LCC_BAG_ROUNDTRIP + trip_cost.LCC_SEAT_ROUNDTRIP) * adults
            items.append(_item(
                CAUTION, "baggage", f"{zh} 基本票不含托運行李",
                f"{policy['note']} {adults} 人來回加購行李與選位大約再加 NT${extra:,}，"
                "把這筆算進去之後再跟全服務航空比。",
                action="在訂票頁先加購行李看總價"))
        elif policy["checked_kg"]:
            items.append(_item(
                INFO, "baggage", f"{zh} 含 {policy['checked_kg']}kg 托運",
                policy.get("note") or ""))
        if policy.get("type") == "LCC" and (policy.get("carry_on_kg") or 0) <= 7:
            items.append(_item(
                CAUTION, "carry_on", f"{zh} 手提行李上限 {policy['carry_on_kg']}kg（嚴格秤重）",
                "含隨身包包與登機箱合計重量，建議預留免稅品空間或改買託運。"))
        if policy.get("seat_fee") == "paid" and policy["type"] == "LCC":
            items.append(_item(
                INFO, "seat", "選位要另外付費",
                f"{zh} 不付費就是系統分配，同行的人可能坐不在一起。"))
    elif carrier:
        items.append(_item(INFO, "baggage", f"沒有 {carrier} 的行李規則資料",
                           "訂票前自己確認一下基本票含不含托運。"))

    # ---- 3~6. 轉機相關 ----
    for label, chain in (("去程", out_legs), ("回程", back_legs)):
        for hop in _layovers(chain):
            at = hop["at"]
            place = airports.label(at) if at else "轉機點"
            minutes = hop["minutes"]

            if hop["cross_airport"]:
                items.append(_item(
                    WARN, "cross_airport", f"{label}要跨機場轉機",
                    f"降落在 {at}，下一段從 {hop['next_from']} 起飛。"
                    "要自己出關、帶著行李搭車過去，時間與費用都要另外算。",
                    action="確認兩個機場之間的交通時間，至少留 4 小時"))
            elif minutes is not None and minutes >= 24 * 60 - 60:
                items.append(_item(
                    INFO, "long_stopover", f"{label}在{place}停留很久",
                    f"約 {minutes // 60} 小時。可以順便進市區，但要確認能不能入境。"))
            elif minutes is not None and minutes < DANGEROUS_CONNECTION:
                items.append(_item(
                    WARN, "tight_connection", f"{label}轉機只有 {minutes} 分鐘",
                    f"在{place}轉機 {minutes} 分鐘。國際線這個時間即使跑得到，"
                    "行李也很可能跟不上。前段稍微延誤就會接不上。",
                    action="換一個轉機時間 90 分鐘以上的班次"))
            elif minutes is not None and minutes < TIGHT_CONNECTION:
                items.append(_item(
                    CAUTION, "tight_connection", f"{label}轉機時間偏短（{minutes} 分鐘）",
                    f"在{place}轉機。同一張票的話航空公司要負責接駁，但仍然沒有緩衝。"))

            if hop["change_airline"]:
                level = WARN if (minutes or 999) < SELF_TRANSFER_SAFE else CAUTION
                items.append(_item(
                    level, "self_transfer", f"{label}換不同航空公司",
                    f"{hop['airline_in']} → {hop['airline_out']}。如果是兩張分開的票，"
                    "行李不會直掛，前段延誤後段也不負責 —— 這是最常見的「便宜票變成噩夢」。",
                    action="確認是否為同一張票（同一組訂位代號）"))

            country = airports.country_of(at) if at else None
            if country in TRANSIT_RULES:
                need, why = TRANSIT_RULES[country]
                items.append(_item(
                    WARN, "transit_visa", f"經{country}轉機：{need}",
                    why, action="出發前先辦好，沒有的話會在出發地就被拒絕登機"))

    # ---- 7. 紅眼與抵達時間 ----
    if out_legs:
        dep = _parse_hhmm(out_legs[0].get("dep"))
        arr = _parse_hhmm(out_legs[-1].get("arr"))
        if dep is not None and (dep >= 23 * 60 or dep < 6 * 60):
            items.append(_item(
                CAUTION, "red_eye", f"去程是紅眼班機（{out_legs[0]['dep']} 起飛）",
                "半夜出發，前一晚幾乎睡不到。抵達當天的行程要當半天算，"
                "而且出發地的機場交通這個時間也可能已經收班。"))
        if arr is not None:
            items.extend(_arrival_checks(destination, arr, out_legs[-1].get("arr")))
    if back_legs:
        arr = _parse_hhmm(back_legs[-1].get("arr"))
        if arr is not None and (arr >= 23 * 60 or arr < 6 * 60):
            items.append(_item(
                CAUTION, "return_late", f"回程 {back_legs[-1]['arr']} 才到",
                "抵達時間很晚，隔天如果要上班會很痛苦，機場聯外交通也可能已經收班。",
                action="確認回程當晚的交通，或把隔天排成休假"))

    # ---- 8. 簽證 ----
    visa = costs.visa_for_airport(destination)
    if visa:
        if visa["advance_required"]:
            days = visa.get("apply_days_before") or 3
            items.append(_item(
                WARN, "visa", f"目的地{visa['label']}",
                f"{visa['note']} 建議至少提前 {days} 天辦好。",
                action="現在就去辦", source=visa.get("source")))
        elif visa["requirement"] != "home":
            items.append(_item(
                INFO, "visa", f"目的地{visa['label']}（最長 {visa['max_stay_days']} 天）",
                visa.get("note") or "", source=visa.get("source")))
        if return_date and visa.get("max_stay_days"):
            try:
                stay = (date.fromisoformat(return_date) - date.fromisoformat(depart)).days
                if stay > visa["max_stay_days"]:
                    items.append(_item(
                        WARN, "overstay", f"停留 {stay} 天超過免簽上限",
                        f"{visa['label']}最長 {visa['max_stay_days']} 天，這趟 {stay} 天。",
                        action="改日期或申請正式簽證"))
            except (TypeError, ValueError):
                pass

    # ---- 9. 機場本身 ----
    for code in {destination, origin} | {l["from"] for l in out_legs if l["from"]} \
                                      | {l["to"] for l in out_legs if l["to"]}:
        if code in AIRPORT_NOTES:
            items.append(_item(INFO, f"airport_{code}", f"{airports.label(code)}",
                               AIRPORT_NOTES[code]))

    # ---- 10. 售票平台 ----
    if booking_url:
        items.append(_item(
            INFO, "platform", "確認你是在誰的網站上付錢",
            "同一個班次，航空公司官網、OTA 與比價網的退改規則和客服完全不同。"
            "便宜幾百塊但退票要收 3,000 的情況很常見。",
            action="有疑慮就回航空公司官網訂"))

    # ---- 11. 當地活動 ----
    city_code = cities.for_airport(destination) or destination
    pressure = events.pressure(city_code, depart, return_date or depart)
    if pressure["tone"] == "warn":
        top = pressure["events"][0]
        items.append(_item(
            WARN if top["impact"] == "closed" else CAUTION, "local_event",
            f"這幾天當地有{top['name']}",
            f"{top['note'] or ''}（{top['impact_effect']}）", source=top.get("source")))

    items.sort(key=lambda i: -i["rank"])
    counts = {level: sum(1 for i in items if i["level"] == level)
              for level in (WARN, CAUTION, INFO)}
    return {
        "origin": origin, "destination": destination,
        "depart": depart, "return_date": return_date,
        "airline": carrier,
        "price_twd": price_twd,
        "items": items,
        "counts": counts,
        "verdict": _verdict(counts),
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "note": "這些是從已知資料整理出來的事實，不是預測。訂票頁上的條款仍以該頁為準。",
    }


def _arrival_checks(destination: str, arrival_minutes: int, label: str | None) -> list[dict]:
    """抵達之後還走得動嗎 —— 大眾運輸與住宿 check-in 的時間問題。

    刻意不編造各城市末班車的確切時間（那個表會過期而且很難維護），只用一條
    到處都成立的事實：機場聯外軌道運輸大多在午夜前後收班。
    """
    out = []
    profile = costs.for_airport(destination)
    transfer = (profile or {}).get("transfer_label") or "機場聯外交通"
    if arrival_minutes >= 23 * 60 or arrival_minutes < 5 * 60:
        out.append(_item(
            WARN, "late_arrival", f"抵達時間 {label}，可能已經沒有大眾運輸",
            f"{transfer}多半在午夜前後收班。這個時間落地通常只剩計程車，"
            "或是在機場等到清晨，而且旅館的 check-in 櫃檯也可能沒人。",
            action="先確認末班車時間與旅館的深夜 check-in 規定"))
    elif arrival_minutes >= 22 * 60:
        out.append(_item(
            CAUTION, "late_arrival", f"抵達時間 {label}，接得上末班車嗎",
            f"過海關加提行李通常要 40–60 分鐘，等於實際離開機場已經接近午夜。"
            f"這班要靠 {transfer} 的話，先查一下末班時間。"))
    return out


def _verdict(counts: dict) -> dict:
    if counts[WARN]:
        return {"tone": "warn", "title": f"有 {counts[WARN]} 件事要先處理",
                "detail": "下面標紅的項目會讓你損失錢或趕不上飛機，訂之前先解決。"}
    if counts[CAUTION]:
        return {"tone": "caution", "title": f"可以訂，但有 {counts[CAUTION]} 件事要知道",
                "detail": "沒有致命問題，不過這幾項會影響實際花費或體力。"}
    return {"tone": "ok", "title": "沒有查到需要注意的事",
            "detail": "已知資料裡沒有短轉機、過境簽或行李陷阱。"}


# ---------- 智慧打包與行李額度（P2-1） ----------

def smart_packing(
    origin: str,
    destination: str,
    depart: str,
    return_date: str | None = None,
    *,
    airline: str | None = None,
    adults: int = 1,
    city_code: str | None = None,
    shopping_weight_kg: float = 0.0,
    use_forecast: bool = False,
) -> dict:
    """Generate climate-aware & baggage-policy-aware packing checklist items."""
    dest = (destination or "").upper()
    code = (city_code or cities.for_airport(dest) or dest).upper()
    end = return_date or depart
    try:
        depart_d = date.fromisoformat(depart)
    except (TypeError, ValueError):
        depart_d = None

    outlook = climate.outlook(code, depart, end) if code and depart else {"available": False}
    forecast_data = None
    if use_forecast and hasattr(climate, "forecast_16d") and code:
        try:
            forecast_data = climate.forecast_16d(code, depart, end)
        except Exception:
            forecast_data = None

    temp_min = outlook.get("temp_min")
    temp_max = outlook.get("temp_max")
    rain_pct = outlook.get("rain_day_pct")
    expected_rain = outlook.get("expected_rain_days")
    freeze_pct = outlook.get("freeze_days_pct")
    freeze_days = None

    if isinstance(forecast_data, dict) and forecast_data.get("available"):
        if forecast_data.get("temp_min") is not None:
            temp_min = forecast_data["temp_min"]
        if forecast_data.get("temp_max") is not None:
            temp_max = forecast_data["temp_max"]
        if forecast_data.get("rain_days") is not None:
            expected_rain = forecast_data["rain_days"]
        if forecast_data.get("freeze_days") is not None:
            freeze_days = forecast_data["freeze_days"]

    temp_spread = (
        round(float(temp_max) - float(temp_min), 1)
        if temp_min is not None and temp_max is not None
        else None
    )

    items: list[dict] = []

    def add_pack(key: str, label: str, detail: str, days_before: int = 2, order: int = 50):
        due = (depart_d - timedelta(days=days_before)).isoformat() if depart_d else None
        items.append({
            "key": key,
            "label": label,
            "kind": "pack",
            "due_date": due,
            "detail": detail,
            "sort_order": order,
        })

    climate_summary = (
        (forecast_data or {}).get("summary")
        or outlook.get("summary")
        or "依氣候統計建議"
    )

    if temp_spread is not None and temp_spread >= 10.0:
        add_pack(
            "layering_clothes",
            f"洋蔥式多層穿搭（溫差約 {temp_spread:.0f}°C）",
            f"當地氣溫約 {temp_min:.0f}–{temp_max:.0f}°C，早晚溫差較大，建議內搭＋防風外層。",
            days_before=3,
            order=48,
        )
    if temp_min is not None and temp_min <= 10:
        add_pack(
            "warm_clothes",
            f"帶保暖衣物（當地低溫約 {temp_min:.0f}°C）",
            climate_summary,
            days_before=2,
            order=50,
        )
    if (temp_min is not None and temp_min <= 0) or (freeze_days is not None and freeze_days >= 1) or (freeze_pct is not None and freeze_pct >= 20):
        add_pack(
            "winter_gear",
            "防滑鞋與厚外套",
            "當地可能結冰或降雪，一般球鞋在結冰路面上容易打滑，建議備手套與圍巾。",
            days_before=3,
            order=49,
        )
    if temp_max is not None and temp_max >= 28:
        add_pack(
            "sun_gear",
            f"防曬、墨鏡與透氣衣物（高溫約 {temp_max:.0f}°C）",
            climate_summary,
            days_before=2,
            order=50,
        )
    if (rain_pct is not None and rain_pct >= 30) or (expected_rain is not None and expected_rain >= 2):
        rain_label = f"歷史降雨日約 {rain_pct}%" if rain_pct is not None else f"預估降雨約 {expected_rain} 天"
        add_pack(
            "rain_gear",
            f"帶雨具／防水外套（{rain_label}）",
            climate_summary,
            days_before=2,
            order=51,
        )

    bd = trip_cost.baggage_breakdown(airline, adults, shopping_weight_kg=shopping_weight_kg)
    if bd:
        pol = bd["policy"]
        zh = pol.get("airline_zh") or pol["airline"]
        if pol.get("type") == "LCC" and bd["checked_kg"] == 0:
            add_pack(
                "baggage_allowance",
                f"{zh} 手提上限 {bd['carry_on_kg']}kg（基本票不含託運）",
                f"{bd['note']}。{adults} 人來回預估行李與選位加購約 NT${bd['total']:,}。",
                days_before=5,
                order=45,
            )
        elif bd["checked_kg"] > 0:
            add_pack(
                "baggage_allowance",
                f"{zh} 行李額度：託運 {bd['checked_kg']}kg ＋ 手提 {bd['carry_on_kg']}kg",
                pol.get("note") or bd["note"],
                days_before=5,
                order=45,
            )
        if bd["carry_on_kg"] and bd["carry_on_kg"] <= 7:
            add_pack(
                "carry_on_scale",
                f"隨身行李秤重檢查（手提限 {bd['carry_on_kg']}kg）",
                "建議帶便攜行李秤，將重物或液體放入託運，以免登機口被加收超重費。",
                days_before=2,
                order=46,
            )
        if bd.get("extra_bags"):
            add_pack(
                "baggage_shopping_extra",
                f"購物清單預估 {shopping_weight_kg:.1f}kg，建議加購 {bd['extra_bags']} 件託運",
                bd["note"],
                days_before=4,
                order=47,
            )

    return {
        "city_code": code,
        "airline": airline,
        "climate": {
            "available": bool(outlook.get("available") or (forecast_data or {}).get("available")),
            "temp_min": temp_min,
            "temp_max": temp_max,
            "temp_spread": temp_spread,
            "rain_day_pct": rain_pct,
            "expected_rain_days": expected_rain,
            "freeze_days": freeze_days,
            "freeze_days_pct": freeze_pct,
            "summary": climate_summary,
        },
        "baggage": bd,
        "lcc_baggage_cost": {
            "needed": bool(bd and bd.get("needed")),
            "bag_twd": bd.get("total_bag_twd", 0) if bd else 0,
            "seat_twd": bd.get("total_seat_twd", 0) if bd else 0,
            "total_twd": bd.get("total", 0) if bd else 0,
        },
        "items": items,
    }
