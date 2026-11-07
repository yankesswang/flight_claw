"""FlightClaw Chat Agent — LLM function-calling 迴圈，接在追蹤工具上。

Pipeline（誰做什麼）：

    ui/index.html 的 AI 助理面板（chatbot）
        │  POST /api/chat  {message, history}
        ▼
    api.py 的 chat endpoint —— 限流、注入 tool 實作（tool_impls）
        │
        ▼
    run_chat()（這個模組）
        1. 組 system prompt：今天日期、出發地、可用的區域／國家範圍
        2. 跑 OpenAI function-calling 迴圈（上限 MAX_TOOL_ROUNDS）
           模型決定呼叫哪些工具 → 這裡執行 → 結果回餵給模型
        3. 記帳：token 用量以 digest 相同的 JSONL 格式寫進
           ~/.arthur-digest/cost_log/flightclaw.jsonl，
           portal 的「API 花費」儀表板直接看得到

模型預設 gpt-4o-mini（FLIGHTCLAW_LLM_MODEL 可換），端點可用
OPENAI_BASE_URL 指到相容服務。不依賴 openai SDK —— chat/completions
就是一個 JSON POST，urllib 就夠了，專案依賴保持最小。
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

try:
    from . import airports, holidays, settings, usage
    from .database import get_setting
    from .scripts.env_config import env_str
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import airports
    import holidays
    import settings
    import usage
    from database import get_setting
    from env_config import env_str

MAX_TOOL_ROUNDS = 8          # 一次對話最多幾輪工具呼叫（防迴圈失控）
MAX_HISTORY_TURNS = 16       # 只帶最近 N 則歷史訊息進 prompt
TOOL_RESULT_MAX_CHARS = 7000  # 單一工具結果餵回模型前的截斷上限
LLM_TIMEOUT = 90             # 單次 LLM 呼叫逾時（秒）

_WEEKDAYS = ["一", "二", "三", "四", "五", "六", "日"]


def _setting_or_env(setting_key: str, env_key: str, default: str = "") -> str:
    """UI 設定（app_settings 表）優先，其次 .env／環境變數，最後預設值。"""
    try:
        val = get_setting(setting_key)
    except Exception:  # DB 還沒 init 時仍要能運作（退回 env）
        val = None
    return (val or "").strip() or env_str(env_key, default)


def model_name() -> str:
    return _setting_or_env("chat_model", "FLIGHTCLAW_LLM_MODEL", "gpt-4o-mini")


def api_key_value() -> str:
    return _setting_or_env("chat_api_key", "OPENAI_API_KEY")


def base_url_value() -> str:
    return _setting_or_env("chat_base_url", "OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")


# ---------- 工具定義（schema 在這裡，實作由 api.py 注入） ----------

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "resolve_airports",
            "description": (
                "把城市／國家／區域名稱（中英文皆可，如「東京」「日本」「東北亞」）"
                "解析成 IATA 機場代碼。查價或追蹤前，只要使用者給的不是代碼就先呼叫這個。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "地名，如 東京、大阪、日本、首爾"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "resolve_holiday",
            "description": (
                "查台灣國定假日／連假的官方公布日期範圍，例如「國慶」「過年」「中秋」「228」。"
                "使用者提到假日名稱而不是明確日期時（尤其是「幫我追蹤明年國慶」這種），"
                "一定要先呼叫這個，不要自己用農曆或補假規則猜 —— 台灣的補假規則每年由"
                "政院公告決定，不是固定公式，猜錯會讓使用者訂錯出發日期。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "假日名稱，如 國慶、過年、中秋、228、光復節、勞動節"},
                    "year": {"type": "integer", "description": "西元年份。「明年」「今年」先自己換算成年份再填"},
                },
                "required": ["name", "year"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_flights",
            "description": "查指定日期的即時機票價格（Google Flights）。需要具體日期；日期彈性時改用 search_cheapest_dates。",
            "parameters": {
                "type": "object",
                "properties": {
                    "origin": {"type": "string", "description": "出發地 IATA 代碼，如 TPE"},
                    "destination": {"type": "string", "description": "目的地 IATA 代碼，如 NRT"},
                    "date": {"type": "string", "description": "出發日期 YYYY-MM-DD"},
                    "return_date": {"type": "string", "description": "回程日期 YYYY-MM-DD（來回票才填）"},
                    "cabin": {"type": "string", "enum": ["ECONOMY", "PREMIUM_ECONOMY", "BUSINESS", "FIRST"]},
                    "stops": {"type": "string", "enum": ["ANY", "NON_STOP", "ONE_STOP"]},
                    "limit": {"type": "integer", "description": "回傳幾個選項，預設 5"},
                },
                "required": ["origin", "destination", "date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_cheapest_dates",
            "description": (
                "在一段日期區間內找最便宜的出發日（價格月曆）。適合「十月去東京哪天最便宜」"
                "「過年想出去玩 5 天」這類彈性日期問題。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "origin": {"type": "string", "description": "出發地 IATA 代碼"},
                    "destination": {"type": "string", "description": "目的地 IATA 代碼"},
                    "from_date": {"type": "string", "description": "區間起 YYYY-MM-DD"},
                    "to_date": {"type": "string", "description": "區間迄 YYYY-MM-DD"},
                    "trip_duration": {"type": "integer", "description": "來回票的停留天數（填了就是來回票）"},
                },
                "required": ["origin", "destination", "from_date", "to_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "track_flight",
            "description": "把一條航線加入每日價格追蹤。追蹤後系統每天自動查價、跌價會透過 Telegram 通知。",
            "parameters": {
                "type": "object",
                "properties": {
                    "origin": {"type": "string", "description": "出發地 IATA 代碼"},
                    "destination": {"type": "string", "description": "目的地 IATA 代碼"},
                    "date": {"type": "string", "description": "出發日期 YYYY-MM-DD"},
                    "return_date": {"type": "string", "description": "回程日期 YYYY-MM-DD（來回票才填）"},
                    "cabin": {"type": "string", "enum": ["ECONOMY", "PREMIUM_ECONOMY", "BUSINESS", "FIRST"]},
                    "stops": {
                        "type": "string",
                        "enum": ["ANY", "NON_STOP", "ONE_STOP"],
                        "description": "轉機條件。使用者說「只要直飛」「不要轉機」就填 NON_STOP",
                    },
                    "target_price": {"type": "number", "description": "目標價（TWD），低於它就提醒"},
                    "board": {"type": "string", "description": "放進哪個追蹤版面，預設「AI助理」"},
                },
                "required": ["origin", "destination", "date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_tracked",
            "description": "列出目前追蹤中的航線（最新價、歷史最低、目標價、買點建議）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "board": {"type": "string", "description": "只看某個版面；不填 = 全部"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "untrack_flight",
            "description": "移除一條追蹤。需要確切的 flight_id；不確定就先 list_tracked。",
            "parameters": {
                "type": "object",
                "properties": {
                    "flight_id": {"type": "string", "description": "如 TPE-NRT-2026-12-20-RT-2026-12-25"},
                },
                "required": ["flight_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_boards",
            "description": "列出所有追蹤版面與各自的追蹤數。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_price_history",
            "description": "看一條追蹤航線的價格歷史與買點建議（BUY_NOW / WAIT、歷史最低、距最低 %）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "flight_id": {"type": "string"},
                },
                "required": ["flight_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_stays",
            "description": (
                "找住宿。回傳依「適合度」排序的候選（位置／價格分位／評分／條件），"
                "以及那幾天的價格帶。使用者說「找飯店」「住哪裡」「住宿多少錢」時用這個。"
                "務必先確認人數與房數 —— 住宿是按房計價，跟機票按人計價相反。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市名、城市代碼或機場代碼（東京 / TYO / NRT 都可）"},
                    "checkin": {"type": "string", "description": "入住日 YYYY-MM-DD"},
                    "checkout": {"type": "string", "description": "退房日 YYYY-MM-DD"},
                    "adults": {"type": "integer", "description": "住幾個人（沒說就問，不要假設）"},
                    "area_id": {"type": "string", "description": "住宿區域 id，如 OSA:namba。不確定就省略"},
                    "budget_nightly": {"type": "number", "description": "每晚預算上限 TWD"},
                    "limit": {"type": "integer", "description": "回幾間，預設 3"}
                },
                "required": ["city", "checkin", "checkout"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_stay_by_name",
            "description": (
                "指名找一間住宿：使用者直接說了旅館名字（「XX 飯店這幾天多少」「幫我查 Kyostay Iroha」）"
                "時用這個，不要用 search_stays 再從清單裡猜。回傳那一間的房價、取消條款與"
                "相對市場的位置。城市仍然必填 —— 同名旅館到處都有，而且價格歷史掛在城市上。"
                "回傳的 name_matched=0 代表來源找不到名稱對得上的，要照實說，"
                "不要把它旁邊的飯店當成使用者要的那間。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "旅館名稱，照使用者說的原字（中英文皆可）"},
                    "city": {"type": "string", "description": "城市名、城市代碼或機場代碼；不確定就先問使用者"},
                    "checkin": {"type": "string", "description": "入住日 YYYY-MM-DD"},
                    "checkout": {"type": "string", "description": "退房日 YYYY-MM-DD"},
                    "adults": {"type": "integer", "description": "住幾個人（沒說就問，不要假設）"},
                    "limit": {"type": "integer", "description": "回幾間，預設 3"}
                },
                "required": ["query", "city", "checkin", "checkout"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recommend_stays_for_itinerary",
            "description": (
                "根據一趟已排好的逐日行程推薦住宿。工具會先用景點座標、每天分布與晚歸地點"
                "選住宿區，再搜尋該區的實際住宿候選。使用者說『照我的行程住哪』時，"
                "先用 list_itineraries 取得 trip_id，再用這個；不要改用一般 search_stays 猜區域。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "budget_nightly": {"type": "number", "description": "每晚預算上限 TWD"},
                    "min_rating": {"type": "number", "description": "最低住宿評分"},
                    "limit": {"type": "integer", "description": "回幾間，預設 3"},
                },
                "required": ["trip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "track_stay",
            "description": (
                "把一間旅館加入每日追蹤（釘選）。可用 flight_id 綁到已追蹤的機票，"
                "這樣那趟行程就能算出機票＋住宿的總成本。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "property_id": {"type": "string", "description": "search_stays 回傳的 property_id"},
                    "city": {"type": "string"},
                    "checkin": {"type": "string"},
                    "checkout": {"type": "string"},
                    "adults": {"type": "integer"},
                    "rooms": {"type": "integer"},
                    "target_nightly": {"type": "number", "description": "每晚目標價 TWD"},
                    "flight_id": {"type": "string", "description": "要綁的機票追蹤 id（可省略）"}
                },
                "required": ["property_id", "city", "checkin", "checkout"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "record_booking",
            "description": (
                "記錄使用者已經訂了哪一間、訂在多少錢、免費取消到哪天。"
                "有了這筆資料，之後價格跌破時系統才會通知「可改訂省 X 元」——"
                "這是住宿功能最值錢的一件事。使用者說「我訂了」就呼叫。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "stay_track_id": {"type": "string", "description": "track_stay 回傳的 id；不知道就先 list_stays"},
                    "booked_price": {"type": "number", "description": "每晚訂到的價格"},
                    "currency": {"type": "string", "description": "幣別，預設 TWD"},
                    "free_cancel_until": {"type": "string", "description": "免費取消截止日 YYYY-MM-DD"},
                    "platform": {"type": "string", "description": "訂房平台，如 Booking.com、Agoda"}
                },
                "required": ["stay_track_id", "booked_price"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_stays",
            "description": "列出目前的住宿追蹤，含最新每晚價、建議動作與免費取消期限。",
            "parameters": {
                "type": "object",
                "properties": {
                    "flight_id": {"type": "string", "description": "只列綁在這個機票追蹤上的住宿"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "trip_cost",
            "description": (
                "一趟行程的總成本：機票（按人）＋住宿（按房×晚）。"
                "使用者問「這趟總共多少」「加住宿要多少」時用這個。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "flight_id": {"type": "string", "description": "已追蹤的機票 id"},
                    "adults": {"type": "integer", "description": "幾個人，預設用設定值"}
                },
                "required": ["flight_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_itineraries",
            "description": (
                "列出使用者的旅程與 trip_id。使用者說『我的大阪行程』『下個月那趟』"
                "但沒有給 trip_id 時先呼叫；不要猜 trip_id。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "include_past": {"type": "boolean", "description": "是否包含已結束的旅程"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_itinerary",
            "description": (
                "讀一趟目前的逐日行程、景點 item_id、順序、時間與警告。"
                "修改行程前一定先呼叫，不能憑對話記憶猜景點或 item_id。"
            ),
            "parameters": {
                "type": "object",
                "properties": {"trip_id": {"type": "string"}},
                "required": ["trip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_itinerary_item",
            "description": (
                "修改、移動或刪除行程裡的一個既有景點。position 從 1 開始。"
                "只在使用者明確要求修改時呼叫；先用 get_itinerary 取得 item_id。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "action": {"type": "string", "enum": ["update", "move", "delete"]},
                    "item_id": {"type": "integer"},
                    "item_name": {"type": "string", "description": "沒有 item_id 時才用名稱"},
                    "target_day": {"type": "integer", "description": "要移到第幾天"},
                    "position": {"type": "integer", "description": "該天第幾站，從 1 開始"},
                    "name": {"type": "string", "description": "新的名稱"},
                    "kind": {"type": "string", "enum": ["sight", "food", "shop", "activity", "rest", "transport", "stay"]},
                    "dwell_min": {"type": "integer", "description": "停留分鐘"},
                    "note": {"type": "string"},
                    "locked": {"type": "boolean", "description": "重排時是否保留這一站"},
                },
                "required": ["trip_id", "action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_itinerary_day",
            "description": "修改某一天可用時間、步調或備註，完成後會照原順序重算時間。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "day_index": {"type": "integer"},
                    "window_start": {"type": "string", "description": "HH:MM"},
                    "window_end": {"type": "string", "description": "HH:MM"},
                    "pace": {"type": "string", "enum": ["relaxed", "normal", "packed"]},
                    "note": {"type": "string"},
                },
                "required": ["trip_id", "day_index"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_itinerary_place",
            "description": (
                "把使用者明確指名的地點加到某一天。會查 Google 驗證地點、座標與營業時間；"
                "找不到原名時不會拿別家代替。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "place_name": {"type": "string"},
                    "day_index": {"type": "integer"},
                    "kind": {"type": "string", "enum": ["sight", "food", "shop", "activity", "rest", "transport", "stay"]},
                    "dwell_min": {"type": "integer"},
                },
                "required": ["trip_id", "place_name", "day_index"],
            },
        },
    },
]

# 動作膠囊（前端顯示用）的中文標籤
_ACTION_LABELS = {
    "resolve_holiday": lambda a: f"📅 查「{a.get('name', '')}」{a.get('year', '')}",
    "resolve_airports": lambda a: f"🗺️ 解析「{a.get('query', '')}」",
    "search_flights": lambda a: "🔍 查價 {}→{} {}{}".format(
        a.get("origin", "?"), a.get("destination", "?"), a.get("date", ""),
        f" ↩ {a['return_date']}" if a.get("return_date") else ""),
    "search_cheapest_dates": lambda a: "📅 找便宜日期 {}→{} {}~{}".format(
        a.get("origin", "?"), a.get("destination", "?"),
        a.get("from_date", ""), a.get("to_date", "")),
    # 轉機條件寫進膠囊：使用者說了「只要直飛」，要看得到它真的被套用。
    "track_flight": lambda a: "📌 追蹤 {}→{} {}{}".format(
        a.get("origin", "?"), a.get("destination", "?"), a.get("date", ""),
        {"NON_STOP": "・直飛", "ONE_STOP": "・最多一轉"}.get(a.get("stops"), "")),
    "list_tracked": lambda a: "📋 讀取追蹤清單",
    "untrack_flight": lambda a: f"🗑️ 移除 {a.get('flight_id', '')}",
    "list_boards": lambda a: "🗂️ 讀取版面",
    "get_price_history": lambda a: f"📈 價格歷史 {a.get('flight_id', '')}",
    "search_stays": lambda a: "🏨 找住宿 {} {}~{}".format(
        a.get("city", "?"), a.get("checkin", ""), a.get("checkout", "")),
    "search_stay_by_name": lambda a: "🏨 查指定旅館 {} {}~{}".format(
        a.get("query", "?"), a.get("checkin", ""), a.get("checkout", "")),
    "recommend_stays_for_itinerary": lambda a: "依行程分析住宿 {}".format(
        a.get("trip_id", "")),
    "track_stay": lambda a: f"📌 追蹤住宿 {a.get('property_id', '')}",
    "record_booking": lambda a: "🧾 記錄訂房 NT${:,.0f}".format(a.get("booked_price") or 0),
    "list_stays": lambda a: "🏨 讀取住宿追蹤",
    "trip_cost": lambda a: f"🧮 總成本 {a.get('flight_id', '')}",
    "list_itineraries": lambda a: "讀取旅程清單",
    "get_itinerary": lambda a: f"讀取行程 {a.get('trip_id', '')}",
    "edit_itinerary_item": lambda a: "修改行程：{}".format(
        a.get("item_name") or f"項目 {a.get('item_id', '')}"),
    "update_itinerary_day": lambda a: f"修改 Day {a.get('day_index', '')}",
    "add_itinerary_place": lambda a: f"加入 {a.get('place_name', '')}",
}

_MUTATING_TOOLS = {
    "track_flight", "untrack_flight", "track_stay", "record_booking",
    "edit_itinerary_item", "update_itinerary_day", "add_itinerary_place",
}


# ---------- System prompt ----------

def _today_taipei() -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=8)


def build_system_prompt() -> str:
    now = _today_taipei()
    today = now.strftime("%Y-%m-%d")
    weekday = _WEEKDAYS[now.weekday()]
    home = settings.home_origin()
    home_label = airports.label(home)
    try:
        regions = "、".join(airports.region_names())
        countries = "、".join(airports.country_names()[:25])
    except Exception:
        regions, countries = "", ""
    try:
        holiday_names = "、".join(holidays.known_names())
    except Exception:
        holiday_names = ""
    return f"""你是 FlightClaw 的旅行助理，透過工具幫使用者查機票、追蹤價格、管理追蹤清單與動態修改當地行程。

今天日期：{today}（台北時間，星期{weekday}）
使用者出發地：{home_label} —— 使用者沒講出發地時一律用它。
價格幣別：TWD（新台幣）。

規則：
1. 日期一律 YYYY-MM-DD。使用者只講月日沒講年份時，取「未來最近」的那個日期；絕不查過去的日期。
2. 使用者講城市／國家名（「東京」「日本」）而不是機場代碼時，先用 resolve_airports 解析。
   目的地是「日本」這種國家時，先問想去哪個城市，或用該國主要機場（東京 NRT、大阪 KIX、首爾 ICN）。
3. 使用者提到台灣國定假日名稱（國慶、過年、中秋、端午、清明、228、光復節、行憲紀念日、
   元旦、勞動節……）而不是明確日期時，一定要先呼叫 resolve_holiday 拿官方公布的連假範圍 ——
   絕對不要自己用農曆或補假規則猜日期，台灣從 2025 下半年起「遇週末只補假不補班」，
   實際連假範圍每年由政院公告決定，不是固定公式，猜錯會讓使用者訂錯出發日期。
   「明年」「今年」先自己換算成西元年份再呼叫。如果那年官方行事曆還沒公布，工具會如實說
   「還沒公布」並給出基準日期（如果那個假日有固定西曆日期的話）——照實轉達給使用者，
   不要假裝自己知道確切連假範圍。查到範圍後，出發／回程日期要跟使用者確認一次再查價或追蹤，
   不要自己假設要玩幾天。
4. 具體日期用 search_flights；「哪天最便宜」「大概幾月去」這種彈性需求用 search_cheapest_dates。
5. 使用者明確要求追蹤才呼叫 track_flight。追蹤成功後告訴使用者：系統每天會自動查價，
   可到「追蹤」頁查看，跌破目標價會通知。
6. 移除追蹤前，不知道確切 flight_id 就先 list_tracked 查。
7. 「值不值得買」用 get_price_history 的 advice 與歷史最低價回答，並說明資料點多寡。
8. 即時查價每次要 5–20 秒，別呼叫不必要的工具。
9. 住宿：**問住宿一定先確認人數與房數**。機票按人計價、住宿按房計價，方向相反，
   猜錯價格會差一倍。使用者沒講就問，不要自己假設兩個人。
10. 使用者說「我訂了 X 飯店，一晚 Y，可以免費取消到 Z」時，一定要呼叫 record_booking ——
   沒有這筆資料，之後就算價格跌了也沒辦法告訴他「可以改訂省多少」。
   免費取消截止日沒講就問一次，那是整個改訂機制的關鍵。
11. 推薦住宿時把工具回傳的 reasons 照實講（步行幾分、在價格帶哪個位置、評分與評論數），
   不要說「非常適合您」這種沒有依據的話。工具回 unverifiable 的條件要如實講「這個查不到」。
12. 住宿報價若標了 is_demo，一定要明講「這是示範資料，不是真實房價」。
12.5 使用者直接講出旅館名字（「XX 飯店這幾天多少」「幫我追 Kyostay Iroha」）時用
   search_stay_by_name，不要用 search_stays 再從一堆候選裡挑一間名字像的給他。
   工具回 name_matched=0 就照實說「找不到名稱對得上的」，並問是不是別的城市或別的寫法。
13. 使用者問「依我的行程住哪裡」時，用 recommend_stays_for_itinerary；它會讀旅程裡已設定的
    人數、房數與日期，不要再問一次，也不要只看目的城市就猜住宿區。
14. 行程：使用者沒有給 trip_id 時先 list_itineraries；任何修改前先 get_itinerary，
    用它回傳的 item_id 操作。不要靠名稱猜同名景點，也不要把對話裡的舊行程當成現況。
15. 使用者明確說要移動、刪除、改時間、改停留時間或加入地點時才修改。修改後用工具
    回傳的新時間簡短確認；如果排不下或出現公休警告，要一起說。
16. 『移到下午』不是一個精確時間：依照當天現有順序把它移到下午附近；如果工具結果
    仍不是下午，直接說目前排程結果並請使用者給希望的開始時間或調整前面的項目。

輸出格式（嚴格遵守）：
- 全部用繁體中文；航空公司一律用工具結果裡的中文名，不要自己翻譯或改回英文。
- 金額寫 NT$ 加千分位（NT$4,990），重點數字用粗體。
- 航班選項用精簡列表，一個選項一行、格式固定：
  - **樂桃航空** NT$4,990｜直飛｜02:25 → 07:00
  - **台灣虎航** NT$5,199｜直飛｜06:30 → 11:05
- 預設最多列 3 個選項，使用者要求更多才多列。
- 不要在文字裡貼任何網址 —— 訂票連結會自動變成回覆下方的按鈕，貼了反而重複。
- 不要用表格、不要 # 標題、不要結尾客套（「如有需要隨時告訴我」這類一律省略）。
- 一兩句話能答完的問題就直接用短句，不要硬列點。
- 先給結論（最便宜的是誰、值不值得買），再給細節。

可用的區域名稱：{regions}
可用的國家名稱（部分）：{countries}
認得的台灣假日名稱：{holiday_names}"""


# ---------- OpenAI chat/completions ----------

class AgentError(Exception):
    pass


def _chat_completion(messages: list, api_key: str) -> dict:
    payload = {
        "model": model_name(),
        "messages": messages,
        "tools": TOOL_SCHEMAS,
        "tool_choice": "auto",
        "temperature": 0.3,
    }
    req = urllib.request.Request(
        f"{base_url_value()}/chat/completions",
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    last_err = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=LLM_TIMEOUT) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:500]
            # 429／5xx 退避重試；4xx（key 錯、prompt 過長）直接放棄
            if e.code == 429 or e.code >= 500:
                last_err = AgentError(f"LLM HTTP {e.code}: {body}")
                time.sleep(2 * (attempt + 1))
                continue
            raise AgentError(f"LLM HTTP {e.code}: {body}")
        except Exception as e:  # timeout, connection reset…
            last_err = AgentError(f"LLM 連線失敗: {e}")
            time.sleep(2 * (attempt + 1))
    raise last_err or AgentError("LLM 呼叫失敗")


# ---------- 記帳（與 digest 相同格式，portal API 花費儀表板直接讀） ----------

_cost_lock = threading.Lock()


def _cost_log_path() -> str:
    log_dir = os.path.expanduser(
        env_str("FLIGHTCLAW_COST_LOG_DIR", "~/.arthur-digest/cost_log")
    )
    return os.path.join(log_dir, "flightclaw.jsonl")


def _log_cost(input_tokens: int, output_tokens: int, calls: int,
              operation: str = "chat.completions") -> None:
    """一次 LLM 用量記兩本帳。記帳失敗絕不影響回覆。

    兩本是有意的，不是忘了刪：
      * `flightclaw.jsonl` —— portal 的跨服務「API 花費」頁在讀，格式是跟 AI／
        Stock digest 對齊的，這裡不能改。
      * `api_usage` 表 —— FlightClaw 自己的帳，多了 `actor`，才答得出「誰花的」。
        呼叫端不必說自己是誰，`usage.attribute()` 已經在進入點設好了。
    """
    if not (input_tokens or output_tokens):
        return
    usage.record(
        "openai", operation,
        units=calls, model=model_name(),
        input_tokens=input_tokens, output_tokens=output_tokens,
    )
    now = datetime.now(timezone.utc)
    line = {
        "ts": now.isoformat(),
        "date": (_today_taipei()).strftime("%Y%m%d"),
        "digest": "flightclaw",
        "provider": "openai",
        "model": model_name(),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "calls": calls,
        "stages": {
            "chat": {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "calls": calls,
            }
        },
    }
    try:
        path = _cost_log_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with _cost_lock:
            with open(path, "a") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except Exception:
        pass


# ---------- Agent 主迴圈 ----------

def _sanitize_history(history: list) -> list:
    """前端帶回來的歷史只留 user／assistant 的純文字訊息，並截尾。"""
    clean = []
    for msg in history or []:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = msg.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            clean.append({"role": role, "content": content[:4000]})
    return clean[-MAX_HISTORY_TURNS:]


def _truncate_result(text: str) -> str:
    if len(text) <= TOOL_RESULT_MAX_CHARS:
        return text
    return text[:TOOL_RESULT_MAX_CHARS] + "…(截斷)"


def run_chat(message: str, history: list, tool_impls: dict) -> dict:
    """跑一輪對話。回傳 {reply, actions, mutated, usage}。

    tool_impls: {tool_name: callable(**args) -> JSON-serializable}
    工具丟出的例外會被包成 {"error": ...} 回餵給模型，讓它自己向使用者解釋，
    而不是讓整個請求 500。
    """
    api_key = api_key_value()
    if not api_key:
        return {
            "reply": "AI 助理還沒有 API key：點右上角 ⚙️ 填入 OpenAI API key（或在 flight_claw/.env 設 OPENAI_API_KEY）。",
            "actions": [], "mutated": False, "usage": {}, "model": model_name(),
        }

    messages: list[dict] = [{"role": "system", "content": build_system_prompt()}]
    messages += _sanitize_history(history)
    messages.append({"role": "user", "content": (message or "").strip()[:4000]})

    actions: list[dict] = []
    mutated = False
    total_in = total_out = llm_calls = 0
    reply = ""

    for _round in range(MAX_TOOL_ROUNDS):
        data = _chat_completion(messages, api_key)
        llm_calls += 1
        usage = data.get("usage") or {}
        total_in += usage.get("prompt_tokens", 0)
        total_out += usage.get("completion_tokens", 0)

        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        tool_calls = msg.get("tool_calls")

        if not tool_calls:
            reply = (msg.get("content") or "").strip()
            break

        # 把 assistant 的 tool_calls 訊息原樣放回去，再逐一執行
        messages.append({
            "role": "assistant",
            "content": msg.get("content"),
            "tool_calls": tool_calls,
        })
        for call in tool_calls:
            fn = (call.get("function") or {})
            name = fn.get("name", "")
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}

            label_fn = _ACTION_LABELS.get(name)
            impl = tool_impls.get(name)
            if impl is None:
                result: object = {"error": f"未知工具 {name}"}
            else:
                try:
                    result = impl(**args)
                except TypeError as e:
                    result = {"error": f"參數錯誤: {e}"}
                except Exception as e:
                    result = {"error": str(e)}

            # 工具實作可帶 _refs（訂票／查價連結）：取出放進 action 給前端當
            # reference 膠囊直接點，不回餵給模型（結果裡已有 booking_url）。
            refs = []
            if isinstance(result, dict):
                raw_refs = result.pop("_refs", None)
                if isinstance(raw_refs, list):
                    refs = [r for r in raw_refs
                            if isinstance(r, dict) and r.get("url")][:4]

            ok = not (isinstance(result, dict) and result.get("error"))
            if ok and name in _MUTATING_TOOLS:
                mutated = True
            actions.append({
                "tool": name,
                "label": label_fn(args) if label_fn else name,
                "ok": ok,
                "refs": refs,
            })
            messages.append({
                "role": "tool",
                "tool_call_id": call.get("id", ""),
                "content": _truncate_result(json.dumps(result, ensure_ascii=False, default=str)),
            })
    else:
        reply = "這個問題需要的查詢太多輪了，我先停在這裡 —— 請把需求拆小一點再問我一次。"

    _log_cost(total_in, total_out, llm_calls)
    return {
        "reply": reply or "（沒有產生回覆，請再試一次）",
        "actions": actions,
        "mutated": mutated,
        "model": model_name(),
        "usage": {"input_tokens": total_in, "output_tokens": total_out, "llm_calls": llm_calls},
    }
