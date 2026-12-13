"""航空公司英文名 → 中文名對照與政策查詢（分級、行李/選位估價、品牌與準點率）。

fli（Google Flights RPC）回傳的是英文顯示名（Airline enum 的 .value），
聊天助理要給使用者看中文。用查表而不是叫 LLM 翻譯：翻譯是確定性的，
交給 prompt 只會偶爾翻錯（「捷星日本」vs「日本捷星」這種）。
沒收錄的公司原文返回 —— 不會錯，只是沒翻。

Key 以 fli Airline enum 的 .value 為準（例如 'XiamenAir'、"T'way Air"），
另外收了幾個 enum 之外但可能出現在歷史資料的名字（Starlux、Air Premia）。
"""

from __future__ import annotations

import csv
import os
import threading

AIRLINE_ZH = {
    # ---- 台灣 ----
    "EVA Air": "長榮航空",
    "China Airlines": "中華航空",
    "Tigerair Taiwan": "台灣虎航",
    "Starlux Airlines": "星宇航空",
    "STARLUX Airlines": "星宇航空",
    "Uni Airways": "立榮航空",
    "Mandarin Airlines": "華信航空",
    "Far Eastern Air Transport": "遠東航空",
    "TransAsia Airways": "復興航空",
    # ---- 日本 ----
    "Japan Airlines": "日本航空",
    "All Nippon Airways": "全日空",
    "ANA Wings": "全日空（ANA Wings）",
    "Peach Aviation": "樂桃航空",
    "Jetstar Japan": "捷星日本",
    "Zipair": "ZIPAIR",
    "Spring Airlines Japan": "春秋航空日本",
    "Skymark Airlines": "天馬航空",
    "Solaseed Air": "索拉西德航空",
    "Fuji Dream Airlines": "富士夢幻航空",
    "Air Japan": "AirJapan",
    "Japan Air Commuter": "日本空中通勤",
    # ---- 韓國 ----
    "Korean Air": "大韓航空",
    "Asiana Airlines": "韓亞航空",
    "Jeju Air": "濟州航空",
    "Jin Air": "真航空",
    "T'way Air": "德威航空",
    "Air Busan": "釜山航空",
    "Air Seoul": "首爾航空",
    "Eastar Jet": "易斯達航空",
    "Air Premia": "Air Premia",
    # ---- 港澳 ----
    "Cathay Pacific": "國泰航空",
    "Cathay Dragon": "國泰港龍航空",
    "Hong Kong Airlines": "香港航空",
    "Hong Kong Express Airways": "香港快運",
    "Air Macau": "澳門航空",
    "Greater Bay Airlines": "大灣區航空",
    # ---- 中國大陸 ----
    "Air China": "中國國際航空",
    "China Eastern Airlines": "中國東方航空",
    "China Southern Airlines": "中國南方航空",
    "XiamenAir": "廈門航空",
    "Juneyao Airlines": "吉祥航空",
    "Spring Airlines": "春秋航空",
    "Sichuan Airlines": "四川航空",
    "Shandong Airlines": "山東航空",
    "Shanghai Airlines": "上海航空",
    "Shenzhen Airlines": "深圳航空",
    "Hainan Airlines": "海南航空",
    "Beijing Capital Airlines": "北京首都航空",
    "China United Airlines": "中國聯合航空",
    "Tianjin Airlines": "天津航空",
    # ---- 東南亞 ----
    "Singapore Airlines": "新加坡航空",
    "Scoot": "酷航",
    "Jetstar Asia Airways": "捷星亞洲",
    "Jetstar": "捷星航空",
    "Jetstar Pacific Airlines": "捷星太平洋",
    "VietJet Air": "越捷航空",
    "Thai Vietjet Air": "泰國越捷航空",
    "Vietnam Airlines": "越南航空",
    "Bamboo Airways": "越竹航空",
    "Thai Airways": "泰國航空",
    "Thai Smile Airways": "泰國微笑航空",
    "Thai Lion Air": "泰國獅子航空",
    "Lion Air": "獅子航空",
    "Nok Air": "皇雀航空",
    "NokScoot": "酷鳥航空",
    "Bangkok Airways": "曼谷航空",
    "AirAsia": "亞洲航空",
    "AirAsia X": "亞洲航空 X",
    "Thai AirAsia": "泰國亞洲航空",
    "Thai AirAsia X": "泰國亞洲航空 X",
    "AirAsia Philippines": "菲律賓亞洲航空",
    "Indonesia AirAsia": "印尼亞洲航空",
    "Malaysia Airlines": "馬來西亞航空",
    "Batik Air": "巴澤航空",
    "Cebu Pacific": "宿霧太平洋航空",
    "Philippine Airlines": "菲律賓航空",
    "Garuda Indonesia": "嘉魯達印尼航空",
    "Royal Brunei": "汶萊皇家航空",
    # ---- 中東、歐洲 ----
    "Emirates": "阿聯酋航空",
    "Qatar Airways": "卡達航空",
    "Etihad Airways": "阿提哈德航空",
    "Turkish Airlines": "土耳其航空",
    "Saudia": "沙烏地阿拉伯航空",
    "Oman Air": "阿曼航空",
    "Gulf Air": "海灣航空",
    "Kuwait Airways": "科威特航空",
    "Royal Jordanian": "皇家約旦航空",
    "EgyptAir": "埃及航空",
    "Ethiopian Airlines": "衣索比亞航空",
    "Air France": "法國航空",
    "KLM": "荷蘭皇家航空",
    "British Airways": "英國航空",
    "Lufthansa": "漢莎航空",
    "Swiss International Air Lines": "瑞士國際航空",
    "Austrian Airlines": "奧地利航空",
    "Finnair": "芬蘭航空",
    "LOT Polish Airlines": "波蘭航空",
    "Iberia": "西班牙國家航空",
    "Alitalia": "義大利航空",
    "Aegean Airlines": "愛琴海航空",
    "Aeroflot": "俄羅斯航空",
    "Norse Atlantic Airways": "挪威大西洋航空",
    "French Bee": "法國蜂航空",
    "Virgin Atlantic": "維珍航空",
    # ---- 美洲、大洋洲 ----
    "United Airlines": "聯合航空",
    "Delta Air Lines": "達美航空",
    "American Airlines": "美國航空",
    "Air Canada": "加拿大航空",
    "Hawaiian Airlines": "夏威夷航空",
    "Alaska Airlines": "阿拉斯加航空",
    "WestJet": "西捷航空",
    "Copa Airlines": "巴拿馬航空",
    "Qantas": "澳洲航空",
    "Air New Zealand": "紐西蘭航空",
    "Virgin Australia": "維珍澳洲航空",
    "Tigerair Australia": "澳洲虎航",
    "Fiji Airways": "斐濟航空",
    "Air Tahiti Nui": "大溪地航空",
    # ---- 南亞 ----
    "Air India": "印度航空",
    "Air India Express": "印度快運航空",
    "IndiGo": "靛藍航空",
    "Vistara": "Vistara 航空",
    "SriLankan Airlines": "斯里蘭卡航空",
}


def zh(name: str | None) -> str | None:
    """英文顯示名 → 中文；沒收錄就原文返回。"""
    if not name:
        return name
    return AIRLINE_ZH.get(name, name)


# 廉價航空（LCC）。Key 與 AIRLINE_ZH 同源（fli Airline enum 的 .value）。
# 只列 LCC，沒列到的一律視為傳統／全服務航空 —— 判斷有爭議的（如 Bamboo Airways、
# Thai Smile、Bangkok Airways、Fuji Dream）保守歸類為傳統航空，之後看實際狀況再調。
AIRLINE_LCC = {
    "Tigerair Taiwan",
    "Peach Aviation", "Jetstar Japan", "Zipair", "Spring Airlines Japan",
    "Skymark Airlines", "Solaseed Air", "Air Japan",
    "Jeju Air", "Jin Air", "T'way Air", "Air Busan", "Air Seoul",
    "Eastar Jet", "Air Premia",
    "Hong Kong Express Airways", "Greater Bay Airlines",
    "Spring Airlines", "China United Airlines",
    "Scoot", "Jetstar Asia Airways", "Jetstar", "Jetstar Pacific Airlines",
    "VietJet Air", "Thai Vietjet Air", "Thai Lion Air", "Lion Air",
    "Nok Air", "NokScoot", "AirAsia", "AirAsia X", "Thai AirAsia",
    "Thai AirAsia X", "AirAsia Philippines", "Indonesia AirAsia",
    "Batik Air", "Cebu Pacific",
    "Norse Atlantic Airways", "French Bee",
    "WestJet", "Tigerair Australia",
    "IndiGo",
}


def is_lcc(name: str | None) -> bool:
    """是否為廉價航空。沒收錄一律視為傳統航空（保守預設）。"""
    if not name:
        return False
    return name in AIRLINE_LCC


_POLICY_LOCK = threading.Lock()
_POLICY_TABLE: dict[str, dict] | None = None
_ZH_TO_EN: dict[str, str] = {}
for _en, _zh_name in AIRLINE_ZH.items():
    _ZH_TO_EN.setdefault(_zh_name.lower(), _en)

_PROVIDER_TO_EN = {
    "tigerair_official": "Tigerair Taiwan",
    "虎航官網": "Tigerair Taiwan",
    "台灣虎航": "Tigerair Taiwan",
    "airasia_official": "AirAsia",
    "亞航官網": "AirAsia",
    "亞洲航空": "AirAsia",
    "starlux": "Starlux Airlines",
}

DEFAULT_LCC_BAG_FEE_TWD = 1800
DEFAULT_LCC_SEAT_FEE_TWD = 600
DEFAULT_FSC_MOAT_TWD = 2000

BRAND_TIER_SCORES = {
    "premium_fsc": 1.0,
    "standard_fsc": 0.85,
    "hybrid": 0.65,
    "lcc": 0.45,
}


def _policy_csv_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "airline_policy.csv")


def _load_policies() -> dict[str, dict]:
    global _POLICY_TABLE
    with _POLICY_LOCK:
        if _POLICY_TABLE is not None:
            return _POLICY_TABLE
        table: dict[str, dict] = {}
        try:
            with open(_policy_csv_path(), newline="", encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    airline_name = (row.get("airline") or "").strip()
                    if not airline_name:
                        continue
                    tier = (row.get("type") or "FSC").strip()
                    default_bt = "lcc" if tier == "LCC" else "hybrid" if tier == "hybrid" else "standard_fsc"
                    try:
                        ontime = float(row.get("ontime_score") or 0.8)
                    except ValueError:
                        ontime = 0.8
                    ontime = max(0.0, min(1.0, ontime))
                    table[airline_name.lower()] = {
                        "airline": airline_name,
                        "airline_zh": zh(airline_name),
                        "type": tier,
                        "checked_kg": int(row.get("checked_kg") or 0),
                        "carry_on_kg": int(row.get("carry_on_kg") or 0),
                        "seat_fee": (row.get("seat_fee") or "free").strip(),
                        "bag_fee_twd": int(row.get("bag_fee_twd") or 0),
                        "seat_fee_twd": int(row.get("seat_fee_twd") or 0),
                        "brand_tier": (row.get("brand_tier") or default_bt).strip(),
                        "ontime_score": ontime,
                        "note": (row.get("note") or "").strip(),
                    }
        except OSError:
            table = {}
        _POLICY_TABLE = table
        return _POLICY_TABLE


def refresh_policy() -> None:
    """Clear the cached airline policy table (useful for tests)."""
    global _POLICY_TABLE
    with _POLICY_LOCK:
        _POLICY_TABLE = None


def _split_airlines(name: str | None) -> list[str]:
    if not name:
        return []
    parts = [p.strip() for p in str(name).split("/") if p.strip()]
    return parts or [str(name).strip()]


def policy(name: str | None) -> dict | None:
    """Look up airline policy row from data/airline_policy.csv (English/ZH/provider alias)."""
    if not name:
        return None
    table = _load_policies()
    token = str(name).strip()
    if not token:
        return None
    low = token.lower()
    if low in table:
        return dict(table[low])
    alias = _PROVIDER_TO_EN.get(low) or _ZH_TO_EN.get(low)
    if alias and alias.lower() in table:
        return dict(table[alias.lower()])
    return None


def _single_tier(name: str | None) -> str:
    if not name:
        return "FSC"
    row = policy(name)
    if row and row.get("type") in ("FSC", "LCC", "hybrid"):
        return row["type"]
    token = str(name).strip()
    low = token.lower()
    canonical = _PROVIDER_TO_EN.get(low) or _ZH_TO_EN.get(low) or token
    if is_lcc(canonical) or is_lcc(token):
        return "LCC"
    return "FSC"


def tier_of(name: str | None) -> str:
    """Return airline tier: 'FSC', 'LCC', or 'hybrid'.

    Composite round-trip names like 'EVA Air / Tigerair Taiwan' resolve to 'hybrid'
    when legs mix FSC and LCC.
    """
    parts = _split_airlines(name)
    if not parts:
        return "FSC"
    tiers = {_single_tier(p) for p in parts}
    if len(tiers) == 1:
        return next(iter(tiers))
    return "hybrid"


def brand_tier_of(name: str | None) -> str:
    """Return 'premium_fsc', 'standard_fsc', 'hybrid', or 'lcc'."""
    parts = _split_airlines(name)
    if not parts:
        return "standard_fsc"
    if len(parts) == 1:
        row = policy(parts[0])
        if row and row.get("brand_tier") in BRAND_TIER_SCORES:
            return row["brand_tier"]
        t = _single_tier(parts[0])
        return "lcc" if t == "LCC" else "hybrid" if t == "hybrid" else "standard_fsc"
    sub_tiers = [brand_tier_of(p) for p in parts]
    if len(set(sub_tiers)) == 1:
        return sub_tiers[0]
    # Average score maps to nearest tier for mixed carriers
    avg = sum(BRAND_TIER_SCORES.get(t, 0.85) for t in sub_tiers) / len(sub_tiers)
    if avg >= 0.92:
        return "premium_fsc"
    if avg >= 0.75:
        return "standard_fsc"
    if avg >= 0.55:
        return "hybrid"
    return "lcc"


def _single_addon(name: str | None, *, include_bag: bool = True, include_seat: bool = True) -> tuple[int, int]:
    row = policy(name)
    if row is not None:
        bag = int(row.get("bag_fee_twd") or 0) if include_bag else 0
        seat = int(row.get("seat_fee_twd") or 0) if include_seat else 0
        return bag, seat
    if _single_tier(name) == "LCC":
        bag = DEFAULT_LCC_BAG_FEE_TWD if include_bag else 0
        seat = DEFAULT_LCC_SEAT_FEE_TWD if include_seat else 0
        return bag, seat
    return 0, 0


def all_in_addon_twd(
    name: str | None,
    *,
    include_bag: bool = True,
    include_seat: bool = True,
) -> dict:
    """Return estimated round-trip baggage + seat add-on fees in TWD."""
    parts = _split_airlines(name)
    if not parts:
        return {"bag_fee_twd": 0, "seat_fee_twd": 0, "addon_twd": 0}
    bags, seats = zip(*(_single_addon(p, include_bag=include_bag, include_seat=include_seat) for p in parts))
    bag_twd = round(sum(bags) / len(bags))
    seat_twd = round(sum(seats) / len(seats))
    return {
        "bag_fee_twd": bag_twd,
        "seat_fee_twd": seat_twd,
        "addon_twd": bag_twd + seat_twd,
    }


def all_in_price_twd(
    base_twd: float | int,
    name: str | None,
    *,
    include_bag: bool = True,
    include_seat: bool = True,
) -> int:
    """All-in Fair Price = base_twd + bag_fee_twd + seat_fee_twd."""
    addon = all_in_addon_twd(name, include_bag=include_bag, include_seat=include_seat)
    return round(float(base_twd) + addon["addon_twd"])


def fsc_moat_recommendation(
    fsc_all_in: float,
    lcc_all_in: float,
    threshold_twd: float = DEFAULT_FSC_MOAT_TWD,
) -> dict | None:
    """Recommend FSC when all-in FSC minus all-in LCC is within threshold_twd."""
    gap = round(float(fsc_all_in) - float(lcc_all_in))
    if gap <= float(threshold_twd):
        if gap <= 0:
            reason = f"含行李與選位後，傳統航空反而省 NT${abs(gap):,}，建議直上傳統航空"
        else:
            reason = f"含行李與選位後，傳統航空僅貴 NT${gap:,}（低於 NT${round(threshold_twd):,} 護城河），建議直上傳統航空"
        return {
            "recommended": True,
            "gap_twd": gap,
            "threshold_twd": round(float(threshold_twd)),
            "fsc_all_in_twd": round(float(fsc_all_in)),
            "lcc_all_in_twd": round(float(lcc_all_in)),
            "reason": reason,
        }
    return None
