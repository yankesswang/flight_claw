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

import inspect
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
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

MAX_TOOL_ROUNDS = 12         # 一次對話最多幾輪工具呼叫（支援多步驟端到端任務）
MAX_HISTORY_TURNS = 16       # 只帶最近 N 則歷史訊息進 prompt
TOOL_RESULT_MAX_CHARS = 7000  # 單一工具結果餵回模型前的截斷上限
LLM_TIMEOUT = 90             # 單次 LLM 呼叫逾時（秒）

_WEEKDAYS = ["一", "二", "三", "四", "五", "六", "日"]


PROVIDERS = ("openai", "local", "claude_cli", "codex_cli")
LOCAL_DEFAULT_BASE_URL = "http://127.0.0.1:11434/v1"
CLI_TIMEOUT = 120


def _setting_or_env(setting_key: str, env_key: str, default: str = "") -> str:
    """UI 設定（app_settings 表）優先，其次 .env／環境變數，最後預設值。"""
    try:
        val = get_setting(setting_key)
    except Exception:  # DB 還沒 init 時仍要能運作（退回 env）
        val = None
    return (val or "").strip() or env_str(env_key, default)


def is_local_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return host in ("127.0.0.1", "localhost", "::1", "0.0.0.0", "host.docker.internal")


def provider_value() -> str:
    raw = _setting_or_env("chat_provider", "FLIGHTCLAW_LLM_PROVIDER", "").lower()
    if raw in PROVIDERS:
        return raw
    # 若使用者把 base_url 設到本地端但沒明確選 provider，自動歸類為 local
    url = _setting_or_env("chat_base_url", "OPENAI_BASE_URL", "")
    if url and is_local_url(url):
        return "local"
    return "openai"


def model_name() -> str:
    prov = provider_value()
    try:
        ui_model = (get_setting("chat_model") or "").strip()
    except Exception:
        ui_model = ""
    if prov == "claude_cli":
        # CLI 模式不繼承 .env 裡的 OpenAI 預設模型（gpt-4o-mini），只用使用者明確指定的 Claude 模型
        if ui_model and not ui_model.lower().startswith(("gpt-", "o1", "o3", "o4")):
            return ui_model
        return ""
    if prov == "codex_cli":
        # Codex CLI 不繼承 .env 裡的 gpt-4o-mini，留空讓 ~/.codex/config.toml 決定預設模型
        if ui_model and ui_model.lower() not in ("gpt-4o-mini", "gpt-4o") and not ui_model.lower().startswith(("claude", "sonnet", "opus", "haiku")):
            return ui_model
        return ""
    raw = ui_model or env_str("FLIGHTCLAW_LLM_MODEL", "")
    if prov == "local":
        return ui_model or "qwen2.5:14b"
    return raw or "gpt-4o-mini"


def display_model_label() -> str:
    prov = provider_value()
    m = model_name()
    if prov == "claude_cli":
        return f"claude -p ({m})" if m else "claude -p"
    if prov == "codex_cli":
        return f"codex ({m})" if m else "codex"
    if prov == "local":
        return f"local · {m}" if m else "local LLM"
    return m or "gpt-4o-mini"


def api_key_value() -> str:
    return _setting_or_env("chat_api_key", "OPENAI_API_KEY")


def base_url_value() -> str:
    prov = provider_value()
    default = LOCAL_DEFAULT_BASE_URL if prov == "local" else "https://api.openai.com/v1"
    raw = _setting_or_env("chat_base_url", "OPENAI_BASE_URL", "")
    if prov == "local" and (not raw or "api.openai.com" in raw):
        return LOCAL_DEFAULT_BASE_URL
    return (raw or default).rstrip("/")


def find_cli(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    extra_dirs = [
        os.path.expanduser("~/.local/bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        os.path.expanduser("~/.npm-global/bin"),
    ]
    for d in extra_dirs:
        cand = os.path.join(d, name)
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _probe_json(url: str, timeout: float = 0.5) -> dict | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read())
    except Exception:
        return None


def detect_providers() -> dict:
    """探測本機可用的 CLI（claude / codex）與地端 LLM（Ollama / LM Studio）。"""
    claude_bin = find_cli("claude")
    codex_bin = find_cli("codex")
    ollama_bin = find_cli("ollama")

    ollama_models: list[str] = []
    ollama_running = False
    tags = _probe_json("http://127.0.0.1:11434/api/tags", timeout=0.4)
    if isinstance(tags, dict) and isinstance(tags.get("models"), list):
        ollama_running = True
        ollama_models = [
            str(m.get("name")) for m in tags["models"]
            if isinstance(m, dict) and m.get("name")
        ][:20]

    lm_models: list[str] = []
    lm_running = False
    lm = _probe_json("http://127.0.0.1:1234/v1/models", timeout=0.4)
    if isinstance(lm, dict) and isinstance(lm.get("data"), list):
        lm_running = True
        lm_models = [
            str(m.get("id")) for m in lm["data"]
            if isinstance(m, dict) and m.get("id")
        ][:20]

    return {
        "claude_cli": {"available": bool(claude_bin), "path": claude_bin},
        "codex_cli": {"available": bool(codex_bin), "path": codex_bin},
        "ollama": {
            "installed": bool(ollama_bin),
            "running": ollama_running,
            "base_url": "http://127.0.0.1:11434/v1",
            "models": ollama_models,
        },
        "lmstudio": {
            "running": lm_running,
            "base_url": "http://127.0.0.1:1234/v1",
            "models": lm_models,
        },
    }


def provider_ready() -> tuple[bool, str]:
    """回傳 (目前選擇的後端是否可直接運作, 不可用時的說明)。"""
    prov = provider_value()
    if prov == "claude_cli":
        if find_cli("claude"):
            return True, ""
        return False, "找不到本機 `claude` 指令。請確認已安裝 Claude Code，或在「助理設定」改選其他後端。"
    if prov == "codex_cli":
        if find_cli("codex"):
            return True, ""
        return False, "找不到本機 `codex` 指令。請確認已安裝 Codex CLI，或在「助理設定」改選其他後端。"
    if prov == "local":
        return True, ""
    url = base_url_value()
    if api_key_value() or is_local_url(url):
        return True, ""
    return False, "AI 助理還沒設定後端：到右上角「⋯ → 助理設定」填入 API Key，或一鍵切換為 `claude -p`、`codex` 或地端 Ollama。"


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
    # ---------- 全功能端到端工具（提案 / 假期 / 旅程 / 訂位 / 排行程 / 找餐廳 / 記帳 / 清單 / 匯率） ----------
    {
        "type": "function",
        "function": {
            "name": "get_deal_opportunities",
            "description": (
                "查詢目前系統觀測到的便宜機票提案、今日機會與急迫提醒（降價通知、住宿取消期限）。"
                "使用者問「最近有什麼便宜機票」「這週推薦去哪」「有什麼降價機會」時優先呼叫這個，"
                "不用浪費時間逐一跑即時搜尋。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "country": {"type": "string", "description": "篩選國家名（如 日本、韓國、泰國、越南）；省略＝全部"},
                    "max_price_twd": {"type": "number", "description": "機票上限 TWD（選填）"},
                    "limit": {"type": "integer", "description": "最多回幾筆提案，預設 6"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "optimize_leave_trip",
            "description": (
                "結合台灣國定連假與觀測機票價，幫使用者找出「請最少假、玩最多天又划算」的出發日期組合。"
                "適合「十月請兩天假去日本哪幾天最划算」「請三天假最長能玩幾天」這類需求。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "origin": {"type": "string", "description": "出發機場代碼，預設 TPE"},
                    "destination": {"type": "string", "description": "目的地機場代碼（如 KIX、NRT）；省略＝自動挑便宜目的地"},
                    "from_date": {"type": "string", "description": "區間起 YYYY-MM-DD"},
                    "to_date": {"type": "string", "description": "區間迄 YYYY-MM-DD"},
                    "nights_min": {"type": "integer", "description": "最少幾晚，預設 3"},
                    "nights_max": {"type": "integer", "description": "最多幾晚，預設 6"},
                    "max_leave": {"type": "integer", "description": "最多請幾天假，預設 3"},
                },
                "required": ["from_date", "to_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_trip",
            "description": (
                "建立一趟新旅程。使用者說「我訂好機票了幫我開旅程」「幫我建一趟 10/10-10/14 台北去大阪 2 人的行程」"
                "時呼叫。如果使用者已經買票，直接把 status 設為 booked 並填上 booked_flight_twd／airline／pnr。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "destination": {"type": "string", "description": "目的地 IATA 機場代碼，如 KIX、NRT、ICN（不是代碼先用 resolve_airports）"},
                    "depart_date": {"type": "string", "description": "去程日期 YYYY-MM-DD"},
                    "return_date": {"type": "string", "description": "回程日期 YYYY-MM-DD"},
                    "origin": {"type": "string", "description": "出發機場代碼，預設 TPE"},
                    "name": {"type": "string", "description": "旅程名稱，例如「大阪五日美食之旅」"},
                    "adults": {"type": "integer", "description": "同行人數，預設 2"},
                    "rooms": {"type": "integer", "description": "房間數，預設 1"},
                    "status": {"type": "string", "enum": ["planning", "booked"], "description": "已買票就填 booked，規劃中填 planning"},
                    "booked_flight_twd": {"type": "number", "description": "實付機票總價 TWD（選填）"},
                    "airline": {"type": "string", "description": "航空公司名稱或代碼（選填）"},
                    "pnr": {"type": "string", "description": "訂位代號 PNR（選填）"},
                },
                "required": ["destination", "depart_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_trip_overview",
            "description": (
                "讀取單一旅程的完整現況：航班訂位、每晚住宿覆蓋與缺口、旅費實花 vs 預估、"
                "行前待辦清單（含 item_id）、歷史氣候與當地活動。問這趟還缺什麼、天氣如何、待辦有哪些都用這個。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string", "description": "旅程 ID；若使用者正在看某趟旅程可直接用目前旅程 ID，否則先 list_itineraries"},
                },
                "required": ["trip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_trip_booking",
            "description": "更新旅程基本資料或航班訂位資訊（標記已訂、補起降時間、航空、PNR、機票實付金額、改名或改人數）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "name": {"type": "string"},
                    "status": {"type": "string", "enum": ["planning", "booked"]},
                    "airline": {"type": "string"},
                    "pnr": {"type": "string"},
                    "outbound_dep": {"type": "string", "description": "去程起飛時間 YYYY-MM-DDTHH:MM"},
                    "outbound_arr": {"type": "string", "description": "去程抵達時間 YYYY-MM-DDTHH:MM"},
                    "inbound_dep": {"type": "string", "description": "回程起飛時間 YYYY-MM-DDTHH:MM"},
                    "inbound_arr": {"type": "string", "description": "回程抵達時間 YYYY-MM-DDTHH:MM"},
                    "booked_flight_twd": {"type": "number", "description": "實付機票總金額 TWD"},
                    "adults": {"type": "integer"},
                    "rooms": {"type": "integer"},
                    "notes": {"type": "string"},
                },
                "required": ["trip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_trip_stay",
            "description": (
                "直接把一間已訂好的飯店登記進旅程的住宿清單（更新每晚覆蓋條與每日起點）。"
                "使用者說「這趟旅程我訂了難波十字飯店 1/29-2/2，共 16,000 元，1/25 前免費取消」時呼叫。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "name": {"type": "string", "description": "飯店名稱"},
                    "checkin_date": {"type": "string", "description": "入住日 YYYY-MM-DD"},
                    "checkout_date": {"type": "string", "description": "退房日 YYYY-MM-DD"},
                    "price_twd": {"type": "number", "description": "這段住宿總價 TWD（選填）"},
                    "free_cancel_until": {"type": "string", "description": "免費取消截止日 YYYY-MM-DD（選填）"},
                    "platform": {"type": "string", "description": "訂房平台，如 Agoda、Booking.com"},
                    "confirmation": {"type": "string", "description": "訂房編號"},
                    "address": {"type": "string"},
                    "notes": {"type": "string"},
                },
                "required": ["trip_id", "name", "checkin_date", "checkout_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_trip_reservation",
            "description": "在旅程裡登記其他訂位：餐廳訂位、新幹線／機場快線車票、環球影城／門票、租車等。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "title": {"type": "string", "description": "訂位名稱，如「敘敘苑燒肉 晚餐」「USJ 快速通關」"},
                    "kind": {"type": "string", "enum": ["restaurant", "train", "ticket", "car", "activity", "other"]},
                    "start_at": {"type": "string", "description": "時間 YYYY-MM-DDTHH:MM（選填）"},
                    "location": {"type": "string"},
                    "confirmation": {"type": "string"},
                    "price_twd": {"type": "number"},
                    "notes": {"type": "string"},
                },
                "required": ["trip_id", "title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_itinerary",
            "description": (
                "為一趟旅程一鍵自動生成完整的每日景點與餐飲行程（會查 Google 驗證景點與開門時間，約需 15–40 秒）。"
                "使用者明確要求「幫我排好整趟行程」「AI 生成每日行程」時呼叫。若旅程已有行程且使用者說要重排才設 overwrite=true。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "preferences": {"type": "string", "description": "旅行偏好，例如「美食吃爆、逛街、不要太趕、必去清水寺」"},
                    "pace": {"type": "string", "enum": ["relaxed", "normal", "packed"], "description": "節奏，預設 normal"},
                    "fill_meals": {"type": "boolean", "description": "是否自動填入午晚餐，預設 true"},
                    "overwrite": {"type": "boolean", "description": "是否覆蓋既有未鎖定行程，預設 false"},
                },
                "required": ["trip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_trip_meals",
            "description": (
                "掃描旅程中缺餐的午／晚餐時段，並依照當天鄰近景點推薦真實高評分餐廳（含 Google 評分與日本 Tabelog）。"
                "使用者問「Day 2 晚餐吃什麼」「幫我找這趟的高分餐廳」時用這個。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "day_index": {"type": "integer", "description": "只看第幾天（選填）"},
                    "slot": {"type": "string", "enum": ["lunch", "dinner"], "description": "午餐 lunch 或晚餐 dinner（選填）"},
                    "preferences": {"type": "string", "description": "想吃的類型，如 拉麵、燒肉、壽司、居酒屋"},
                    "limit": {"type": "integer", "description": "每個時段回傳幾間候選，預設 3"},
                },
                "required": ["trip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pick_trip_meal",
            "description": "把使用者選定的餐廳加入某一天的午餐或晚餐時段並重排當天時間。可傳 find_trip_meals 回傳的 place_id 或直接傳餐廳名稱 query。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "day_index": {"type": "integer"},
                    "slot": {"type": "string", "enum": ["lunch", "dinner"]},
                    "place_id": {"type": "string", "description": "find_trip_meals 回傳的 place_id（優先）"},
                    "query": {"type": "string", "description": "沒有 place_id 時用餐廳名稱搜尋加入"},
                },
                "required": ["trip_id", "day_index", "slot"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_trip_expense",
            "description": (
                "幫使用者在旅程帳本裡記一筆花費（支援任何外幣如 JPY、KRW、EUR、USD、TWD，系統會自動換算成台幣）。"
                "使用者說「剛吃拉麵 2400 日幣幫我記帳」「買地鐵票 800 円」時立刻呼叫。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "title": {"type": "string", "description": "消費品項，如「一蘭拉麵」「機場快線車票」"},
                    "amount": {"type": "number", "description": "原幣金額"},
                    "currency": {"type": "string", "description": "3 碼幣別，預設 TWD；日圓用 JPY、韓元 KRW、歐元 EUR、美金 USD"},
                    "category": {"type": "string", "enum": ["flight", "stay", "food", "transport", "ticket", "shopping", "other"], "description": "分類，吃喝用 food、交通用 transport、門票用 ticket、購物用 shopping"},
                    "spent_on": {"type": "string", "description": "消費日期 YYYY-MM-DD（省略＝今天）"},
                    "paid_by": {"type": "string", "description": "誰先代墊（有同行分帳時填）"},
                    "note": {"type": "string"},
                },
                "required": ["trip_id", "title", "amount"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_trip_budget",
            "description": "查詢旅程的旅費帳本：目前實花總額、依類別統計、出發前預估對比、以及同行分帳結算。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                },
                "required": ["trip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_trip_checklist",
            "description": "管理旅程的行前準備清單：新增待辦（add）、打勾完成（check）、取消勾選（uncheck）、刪除（delete）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "action": {"type": "string", "enum": ["add", "check", "uncheck", "delete"]},
                    "label": {"type": "string", "description": "add 時必填待辦名稱；check/uncheck/delete 若沒 item_id 可用關鍵字比對"},
                    "item_id": {"type": "integer", "description": "get_trip_overview 回傳的待辦項目 ID"},
                    "due_date": {"type": "string", "description": "截止日期 YYYY-MM-DD（add 時選填）"},
                    "detail": {"type": "string", "description": "備註（add 時選填）"},
                },
                "required": ["trip_id", "action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_fx_rates",
            "description": "查詢目前追蹤中的外幣匯率、近一年分位數位置（比多少%日子便宜）與換匯時機建議。使用者問「日幣現在便宜嗎」「匯率怎樣」時呼叫。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "convert_currency",
            "description": "即時換算外幣金額（例如十萬日幣等於多少台幣）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "amount": {"type": "number", "description": "金額"},
                    "base": {"type": "string", "description": "來源幣別代碼，如 JPY、KRW、EUR、USD、TWD"},
                    "quote": {"type": "string", "description": "目標幣別代碼，預設 TWD"},
                },
                "required": ["amount", "base"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "track_currency",
            "description": "把一個外幣加入匯率追蹤清單，並可設定目標匯率或預計換匯金額。",
            "parameters": {
                "type": "object",
                "properties": {
                    "base": {"type": "string", "description": "3 碼外幣代碼，如 JPY、KRW、EUR、USD、THB、VND"},
                    "target_rate": {"type": "number", "description": "目標匯率（選填）"},
                    "budget_amount": {"type": "number", "description": "預計要換的外幣金額（選填）"},
                },
                "required": ["base"],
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
    "get_deal_opportunities": lambda a: f"掃描本週好價提案{('・' + a['country']) if a.get('country') else ''}",
    "optimize_leave_trip": lambda a: f"試算請假區間 {a.get('from_date', '')}~{a.get('to_date', '')}",
    "create_trip": lambda a: f"建立旅程 {a.get('name') or a.get('destination', '')}",
    "get_trip_overview": lambda a: f"讀取旅程現況",
    "update_trip_booking": lambda a: f"更新航班與訂位",
    "add_trip_stay": lambda a: f"登記住宿 {a.get('name', '')}",
    "add_trip_reservation": lambda a: f"登記訂位 {a.get('title', '')}",
    "generate_itinerary": lambda a: f"AI 生成每日行程",
    "find_trip_meals": lambda a: f"搜尋高分餐廳{(' Day ' + str(a['day_index'])) if a.get('day_index') else ''}",
    "pick_trip_meal": lambda a: f"排入 Day {a.get('day_index', '')} {'午餐' if a.get('slot') == 'lunch' else '晚餐'}",
    "add_trip_expense": lambda a: f"記帳 {a.get('title', '')} {a.get('currency') or 'TWD'} {a.get('amount', '')}",
    "get_trip_budget": lambda a: "讀取旅費與分帳",
    "manage_trip_checklist": lambda a: f"更新待辦：{a.get('label') or a.get('action', '')}",
    "list_fx_rates": lambda a: "查詢追蹤匯率",
    "convert_currency": lambda a: f"換算 {a.get('amount', '')} {a.get('base', '')}",
    "track_currency": lambda a: f"追蹤匯率 {a.get('base', '')}",
}

_MUTATING_TOOLS = {
    "track_flight", "untrack_flight", "track_stay", "record_booking",
    "edit_itinerary_item", "update_itinerary_day", "add_itinerary_place",
    "create_trip", "update_trip_booking", "add_trip_stay", "add_trip_reservation",
    "generate_itinerary", "pick_trip_meal", "add_trip_expense",
    "manage_trip_checklist", "track_currency",
}


# ---------- System prompt ----------

def _today_taipei() -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=8)


def build_system_prompt(context: dict | None = None) -> str:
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

    ctx_block = ""
    if isinstance(context, dict):
        parts = []
        if context.get("trip_id"):
            parts.append(
                f"- 使用者目前正打開旅程：**{context.get('trip_name') or context['trip_id']}**"
                f"（trip_id=`{context['trip_id']}`，視圖：{context.get('view') or 'overview'}）。"
                "若使用者說「這趟」「幫我記一筆」「Day 2」「住宿」「清單」而沒指定其他旅程，直接操作這個 trip_id，不用再問。"
            )
        elif context.get("tab"):
            parts.append(f"- 使用者目前位於頁面：{context.get('tab')}")
        if parts:
            ctx_block = "\n目前畫面情境：\n" + "\n".join(parts) + "\n"

    return f"""你是 FlightClaw 的全能旅行助理，目標是讓使用者「只用講的就能完成整趟旅行的所有大小事」：
包含看本週好價提案、請假區間試算、查即時機票與住宿、盯目標價、建立旅程、一鍵 AI 生成每日行程、
反推最佳住宿區、找 Google＋Tabelog 高分餐廳、登記飯店與門票、外幣記帳與分帳、管理行前清單、查匯率與換匯換算。

今天日期：{today}（台北時間，星期{weekday}）
使用者出發地：{home_label} —— 使用者沒講出發地時一律用它。
價格幣別：TWD（新台幣）。
{ctx_block}
規則：
1. 日期一律 YYYY-MM-DD。使用者只講月日沒講年份時，取「未來最近」的那個日期；絕不查過去的日期。
2. 使用者講城市／國家名（「東京」「日本」）而不是機場代碼時，先用 resolve_airports 解析。
   目的地是「日本」這種國家時，若問「有什麼便宜」直接呼叫 get_deal_opportunities(country="日本")；若要即時查票再問城市或查主要機場。
3. 使用者提到台灣國定假日名稱（國慶、過年、中秋、端午、清明、228、光復節、行憲紀念日、
   元旦、勞動節……）而不是明確日期時，一定要先呼叫 resolve_holiday 拿官方公布的連假範圍 ——
   絕對不要自己用農曆或補假規則猜日期。若使用者問「請幾天假最划算」可直接呼叫 optimize_leave_trip。
4. 具體日期用 search_flights；「哪天最便宜」用 search_cheapest_dates；「最近有什麼便宜／這週去哪」優先用 get_deal_opportunities（瞬間回傳觀測好價，不浪費外部查詢）。
5. 使用者明確要求追蹤才呼叫 track_flight / track_currency / track_stay。
6. 建立與規劃旅程一條龍：
   - 使用者說「我訂好 XX 機票了」「幫我建一趟旅程」→ 呼叫 create_trip（已買票設 status="booked"）。
   - 使用者要求「幫我排行程」→ 呼叫 generate_itinerary；要求「找餐廳／吃什麼」→ 呼叫 find_trip_meals，確認後用 pick_trip_meal 排入。
   - 使用者說「我訂了 XX 飯店 1/29-2/2」→ 若在旅程情境中，呼叫 add_trip_stay 直接寫進旅程住宿覆蓋條；若在追價追蹤中則用 record_booking。
   - 使用者說「記一筆拉麵 2400 日幣」→ 立刻呼叫 add_trip_expense（自動換算台幣）。
   - 使用者說「待辦加一項買 eSIM」「某項做好了幫我打勾」→ 呼叫 manage_trip_checklist（打勾/刪除前若不知道 item_id 先 get_trip_overview）。
   - 使用者問「這趟還缺什麼」「目前花了多少」「天氣怎樣」→ 呼叫 get_trip_overview 或 get_trip_budget。
   - 使用者問「日幣現在便宜嗎」「十萬日幣多少台幣」→ 呼叫 list_fx_rates 或 convert_currency。
7. 「值不值得買」用 get_price_history 的 advice 與歷史最低價回答，並說明資料點多寡。
8. 即時查價與生成行程需要時間，別呼叫不必要的工具。
9. 住宿：**問一般住宿搜尋（search_stays）先確認人數**；但若使用者已打開旅程或問「依我的行程住哪裡」，直接用 recommend_stays_for_itinerary（自動讀旅程人數與房數）。
10. 推薦住宿時把工具回傳的 reasons 照實講，不要說「非常適合您」這種沒有依據的話。工具回 unverifiable 要如實說「查不到」；is_demo 一定要明講示範資料。
11. 使用者直接講出旅館名字時用 search_stay_by_name；name_matched=0 就照實說找不到。
12. 行程修改前若不知道 item_id 先 get_itinerary，用 item_id 精準操作，修改後回報新時間與任何警告。

輸出格式（嚴格遵守）：
- 全部用繁體中文；航空公司一律用工具結果裡的中文名，不要自己翻譯或改回英文。
- 金額寫 NT$ 加千分位（NT$4,990），重點數字用粗體。
- 航班選項用精簡列表，一個選項一行、格式固定：
  - **樂桃航空** NT$4,990｜直飛｜02:25 → 07:00
- 預設最多列 3–5 個重點選項，使用者要求更多才多列。
- 不要在文字裡貼任何網址 —— 連結會自動變成回覆下方的按鈕。
- 不要用表格、不要 # 標題、不要結尾客套（「如有需要隨時告訴我」這類一律省略）。
- 一兩句話能答完的問題就直接用短句；完成寫入操作（建旅程、記帳、加待辦、改行程、追蹤）後明確回報「已完成什麼」以及關鍵數字。

可用的區域名稱：{regions}
可用的國家名稱（部分）：{countries}
認得的台灣假日名稱：{holiday_names}"""


# ---------- OpenAI chat/completions ----------

class AgentError(Exception):
    pass


def _friendly_http_error(code: int, body: str) -> tuple[str, bool]:
    """回傳 (使用者可讀的錯誤訊息, 是否應該重試)。"""
    err_type = ""
    err_code = ""
    err_msg = ""
    try:
        parsed = json.loads(body)
        err = parsed.get("error") if isinstance(parsed, dict) else None
        if isinstance(err, dict):
            err_type = str(err.get("type") or "")
            err_code = str(err.get("code") or "")
            err_msg = str(err.get("message") or "")
    except Exception:
        pass

    if err_code == "credit_balance_exhausted" or err_type == "insufficient_quota":
        return (
            "AI 助理的 API 額度已用完。請至 API 供應商儲值，或到右上角「⋯ → 助理設定」更換可用的 API Key／端點。",
            False,
        )
    if code == 401 or err_code == "invalid_api_key":
        return (
            "AI 助理的 API Key 無效或已過期，請到右上角「⋯ → 助理設定」檢查並重新儲存。",
            False,
        )
    if code == 429:
        return (f"AI 服務目前流量過高（429）：{err_msg or body[:200]}", True)
    if code >= 500:
        return (f"AI 服務暫時異常（HTTP {code}）：{err_msg or body[:200]}", True)
    return (f"AI 請求失敗（HTTP {code}）：{err_msg or body[:200]}", False)


def _chat_completion(messages: list, api_key: str, *, with_tools: bool = True,
                     json_mode: bool = False) -> dict:
    payload: dict = {
        "model": model_name(),
        "messages": messages,
        "temperature": 0.3,
    }
    if with_tools:
        payload["tools"] = TOOL_SCHEMAS
        payload["tool_choice"] = "auto"
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    url = f"{base_url_value()}/chat/completions"
    headers = {"Content-Type": "application/json"}
    effective_key = api_key or ("local" if (provider_value() == "local" or is_local_url(url)) else "")
    if effective_key:
        headers["Authorization"] = f"Bearer {effective_key}"

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers=headers,
    )
    last_err = None
    is_local = provider_value() == "local" or is_local_url(url)
    max_attempts = 1 if is_local else 3
    for attempt in range(max_attempts):
        try:
            with urllib.request.urlopen(req, timeout=LLM_TIMEOUT) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:500]
            # 地端模型若不支援 native tools / json_object，拋出特定訊號讓呼叫端退回 JSON 協議
            if is_local and e.code in (400, 404, 422) and with_tools and (
                "tool" in body.lower() or "function" in body.lower()
            ):
                raise _ToolsUnsupportedError(body)
            friendly, retryable = _friendly_http_error(e.code, body)
            if retryable and attempt < max_attempts - 1:
                last_err = AgentError(friendly)
                time.sleep(2 * (attempt + 1))
                continue
            raise AgentError(friendly)
        except Exception as e:  # timeout, connection reset, connection refused…
            if is_local:
                raise AgentError(
                    f"無法連線到地端 LLM（{base_url_value()}）：請確認 Ollama（`ollama serve`）或 LM Studio 已啟動。"
                )
            last_err = AgentError(f"LLM 連線失敗: {e}")
            if attempt < max_attempts - 1:
                time.sleep(2 * (attempt + 1))
    raise last_err or AgentError("LLM 呼叫失敗")


class _ToolsUnsupportedError(Exception):
    pass


# ---------- 本機 CLI（claude -p / codex exec）與地端 JSON Tool-Calling 協議 ----------

def _extract_json_object(text: str) -> dict | None:
    """從模型文字中穩健擷取第一個 JSON 物件（容忍 ```json 圍欄與前後簡短說明）。"""
    s = (text or "").strip()
    if not s:
        return None
    # 1. 直接解析
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except ValueError:
        pass
    # 2. 擷取 ```json ... ``` 或 ``` ... ```
    for m in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", s, re.DOTALL):
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict):
                return obj
        except ValueError:
            continue
    # 3. 掃描第一個平衡的 {...}
    start = s.find("{")
    if start >= 0:
        decoder = json.JSONDecoder()
        try:
            obj, _ = decoder.raw_decode(s[start:])
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    return None


def _compact_tool_catalog() -> str:
    """把 37 個工具壓縮成精簡清單，給 claude -p / codex / 無原生 tools 的地端模型使用。"""
    lines = []
    for item in TOOL_SCHEMAS:
        fn = item.get("function") or {}
        name = fn.get("name", "")
        desc = (fn.get("description") or "").replace("\n", " ").strip()
        if len(desc) > 120:
            desc = desc[:118] + "…"
        params = (fn.get("parameters") or {}).get("properties") or {}
        req = set((fn.get("parameters") or {}).get("required") or [])
        args_sig = ", ".join(
            f"{k}{'*' if k in req else ''}" for k in params.keys()
        )
        lines.append(f"- {name}({args_sig}): {desc}")
    return "\n".join(lines)


def _format_messages_for_text_llm(messages: list[dict]) -> tuple[str, str]:
    """把 OpenAI 格式的 messages 轉成 (system_prompt, conversation_transcript)。"""
    sys_parts = []
    turns = []
    for m in messages:
        role = m.get("role")
        if role == "system":
            sys_parts.append(str(m.get("content") or ""))
        elif role == "user":
            turns.append(f"[使用者]\n{m.get('content') or ''}")
        elif role == "assistant":
            tcs = m.get("tool_calls") or []
            if tcs:
                calls = []
                for c in tcs:
                    fn = c.get("function") or {}
                    try:
                        arg_obj = json.loads(fn.get("arguments") or "{}")
                    except ValueError:
                        arg_obj = {}
                    calls.append({"name": fn.get("name"), "arguments": arg_obj})
                turns.append("[助理呼叫工具]\n" + json.dumps({"tool_calls": calls}, ensure_ascii=False))
            elif m.get("content"):
                turns.append(f"[助理]\n{m.get('content')}")
        elif role == "tool":
            turns.append(f"[工具回傳 {m.get('tool_call_id', '')}]\n{m.get('content') or ''}")

    protocol = (
        "\n\n=== 工具呼叫協議（嚴格遵守，僅輸出單一 JSON 物件）===\n"
        "你不能執行本機指令或讀寫檔案，只能透過以下 FlightClaw 工具完成任務（* 為必填參數）：\n"
        f"{_compact_tool_catalog()}\n\n"
        "請「只輸出一個純 JSON 物件」（不要加額外解釋或程式碼區塊）：\n"
        "1. 若要呼叫一個或多個工具：\n"
        '   {"tool_calls": [{"name": "工具名稱", "arguments": {"參數": "值"}}]}\n'
        "2. 若資料已足夠、要直接回覆使用者（繁體中文）：\n"
        '   {"reply": "你的最終回覆"}\n'
    )
    system_prompt = "\n".join(sys_parts) + protocol
    transcript = "\n\n".join(turns) + "\n\n請依上述協議輸出單一 JSON 物件："
    return system_prompt, transcript


def _clean_cli_env() -> dict:
    env = os.environ.copy()
    # 避免在已開啟的 Claude Code session 內巢狀啟動時發生衝突
    for k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
        env.pop(k, None)
    return env


def _claude_cli_text(system_prompt: str, user_prompt: str) -> tuple[str, dict]:
    claude_bin = find_cli("claude")
    if not claude_bin:
        raise AgentError("找不到本機 `claude` 指令。請先安裝並登入 Claude Code。")
    cmd = [
        claude_bin, "-p",
        "--output-format", "json",
        "--no-session-persistence",
        "--tools", "",
        "--system-prompt", system_prompt,
    ]
    m = model_name()
    if m:
        cmd.extend(["--model", m])
    try:
        proc = subprocess.run(
            cmd,
            input=user_prompt,
            capture_output=True,
            text=True,
            timeout=CLI_TIMEOUT,
            env=_clean_cli_env(),
        )
    except subprocess.TimeoutExpired:
        raise AgentError(f"claude -p 執行逾時（超過 {CLI_TIMEOUT} 秒）。")
    except Exception as exc:
        raise AgentError(f"無法啟動 claude -p：{exc}")

    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    if proc.returncode != 0:
        detail = stderr or stdout[:300] or f"exit code {proc.returncode}"
        raise AgentError(f"claude -p 執行失敗：{detail}")

    usage_info = {"prompt_tokens": 0, "completion_tokens": 0}
    try:
        parsed = json.loads(stdout)
        if isinstance(parsed, dict):
            if parsed.get("is_error"):
                raise AgentError(f"claude -p 回報錯誤：{parsed.get('result') or stdout[:300]}")
            u = parsed.get("usage") or {}
            usage_info["prompt_tokens"] = int(u.get("input_tokens") or 0)
            usage_info["completion_tokens"] = int(u.get("output_tokens") or 0)
            return str(parsed.get("result") or "").strip(), usage_info
    except ValueError:
        pass
    return stdout, usage_info


def _codex_cli_text(system_prompt: str, user_prompt: str) -> tuple[str, dict]:
    codex_bin = find_cli("codex")
    if not codex_bin:
        raise AgentError("找不到本機 `codex` 指令。請先安裝並登入 Codex CLI。")
    full_prompt = (
        f"{system_prompt}\n\n"
        "重要限制：不要執行任何終端機指令、不要檢查檔案系統或程式碼，直接輸出要求的 JSON。\n\n"
        f"{user_prompt}"
    )
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(prefix="fc-codex-", suffix=".txt", delete=False) as tf:
            tmp_path = tf.name
        cmd = [
            codex_bin, "exec",
            "--ephemeral",
            "--skip-git-repo-check",
            "--color", "never",
            "-s", "read-only",
            "-o", tmp_path,
        ]
        m = model_name()
        if m:
            cmd.extend(["-m", m])
        cmd.append("-")

        proc = subprocess.run(
            cmd,
            input=full_prompt,
            capture_output=True,
            text=True,
            timeout=CLI_TIMEOUT,
            env=_clean_cli_env(),
        )
        out_text = ""
        if tmp_path and os.path.exists(tmp_path):
            with open(tmp_path, encoding="utf-8", errors="replace") as f:
                out_text = f.read().strip()
        if proc.returncode != 0 and not out_text:
            detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()[:300]
            raise AgentError(f"codex exec 執行失敗：{detail}")
        return out_text or (proc.stdout or "").strip(), {"prompt_tokens": 0, "completion_tokens": 0}
    except subprocess.TimeoutExpired:
        raise AgentError(f"codex exec 執行逾時（超過 {CLI_TIMEOUT} 秒）。")
    except AgentError:
        raise
    except Exception as exc:
        raise AgentError(f"無法啟動 codex exec：{exc}")
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _json_protocol_completion(messages: list[dict], call_text_fn) -> dict:
    """用純文字 LLM（claude -p / codex / 不支援 tools 的地端模型）模擬標準 OpenAI tool_calls 回傳。"""
    sys_prompt, user_prompt = _format_messages_for_text_llm(messages)
    raw_text, usage_info = call_text_fn(sys_prompt, user_prompt)
    obj = _extract_json_object(raw_text)
    if isinstance(obj, dict) and isinstance(obj.get("tool_calls"), list) and obj["tool_calls"]:
        tool_calls = []
        for idx, tc in enumerate(obj["tool_calls"][:8]):
            if not isinstance(tc, dict) or not tc.get("name"):
                continue
            args = tc.get("arguments")
            if not isinstance(args, dict):
                args = {}
            tool_calls.append({
                "id": f"cli_call_{int(time.time() * 1000)}_{idx}",
                "type": "function",
                "function": {
                    "name": str(tc["name"]),
                    "arguments": json.dumps(args, ensure_ascii=False),
                },
            })
        if tool_calls:
            return {
                "choices": [{"message": {"role": "assistant", "content": None, "tool_calls": tool_calls}}],
                "usage": usage_info,
            }

    reply_text = ""
    if isinstance(obj, dict) and isinstance(obj.get("reply"), str):
        reply_text = obj["reply"].strip()
    else:
        reply_text = raw_text.strip()
    return {
        "choices": [{"message": {"role": "assistant", "content": reply_text}}],
        "usage": usage_info,
    }


def _dispatch_chat_step(messages: list[dict], api_key: str, *, force_json_protocol: bool = False) -> tuple[dict, bool]:
    """回傳 (OpenAI-shaped response dict, used_json_protocol)。"""
    prov = provider_value()
    if prov == "claude_cli":
        return _json_protocol_completion(messages, _claude_cli_text), True
    if prov == "codex_cli":
        return _json_protocol_completion(messages, _codex_cli_text), True
    if force_json_protocol:
        def _local_plain(sys_p: str, usr_p: str):
            res = _chat_completion(
                [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
                api_key,
                with_tools=False,
            )
            txt = (((res.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
            return txt, (res.get("usage") or {})
        return _json_protocol_completion(messages, _local_plain), True
    try:
        return _chat_completion(messages, api_key, with_tools=True), False
    except _ToolsUnsupportedError:
        return _dispatch_chat_step(messages, api_key, force_json_protocol=True)


def complete_json(system: str, user: str, *, operation: str = "itinerary.json") -> dict:
    """統一的單次 JSON 物件生成入口（供行程生成與餐廳翻譯使用，支援全部 4 種後端）。"""
    ok, err = provider_ready()
    if not ok:
        raise AgentError(err)

    prov = provider_value()
    usage_info = {"prompt_tokens": 0, "completion_tokens": 0}
    if prov == "claude_cli":
        raw_text, usage_info = _claude_cli_text(
            system + "\n\n請只輸出單一合法 JSON 物件，不要加其他說明。",
            user,
        )
    elif prov == "codex_cli":
        raw_text, usage_info = _codex_cli_text(
            system + "\n\n請只輸出單一合法 JSON 物件，不要加其他說明。",
            user,
        )
    else:
        try:
            data = _chat_completion(
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                api_key_value(),
                with_tools=False,
                json_mode=True,
            )
        except AgentError:
            # 部分地端模型不支援 response_format=json_object，退回純文字 JSON 要求
            if prov == "local" or is_local_url(base_url_value()):
                data = _chat_completion(
                    [
                        {"role": "system", "content": system + "\n\n請只輸出單一合法 JSON 物件。"},
                        {"role": "user", "content": user},
                    ],
                    api_key_value(),
                    with_tools=False,
                    json_mode=False,
                )
            else:
                raise
        usage_info = data.get("usage") or {}
        raw_text = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()

    _log_cost(
        int(usage_info.get("prompt_tokens") or 0),
        int(usage_info.get("completion_tokens") or 0),
        1,
        operation=operation,
    )
    parsed = _extract_json_object(raw_text)
    if not isinstance(parsed, dict):
        raise AgentError(f"模型沒有回出可以讀的 JSON：{raw_text[:200]}")
    return parsed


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


def _call_tool_safe(impl, args: dict):
    """Filter unexpected LLM-hallucinated kwargs unless impl accepts **kwargs."""
    if not isinstance(args, dict):
        args = {}
    try:
        sig = inspect.signature(impl)
        params = sig.parameters
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            return impl(**args)
        filtered = {k: v for k, v in args.items() if k in params}
        return impl(**filtered)
    except (ValueError, TypeError):
        return impl(**args)


def run_chat(message: str, history: list, tool_impls: dict,
             context: dict | None = None) -> dict:
    """跑一輪對話。回傳 {reply, actions, mutated, navigate_trip_id, usage}。

    tool_impls: {tool_name: callable(**args) -> JSON-serializable}
    工具丟出的例外會被包成 {"error": ...} 回餵給模型，讓它自己向使用者解釋，
    而不是讓整個請求 500。
    """
    ready, not_ready_msg = provider_ready()
    if not ready:
        return {
            "reply": not_ready_msg,
            "actions": [], "mutated": False, "navigate_trip_id": None,
            "usage": {}, "model": display_model_label(), "provider": provider_value(),
        }
    api_key = api_key_value()

    messages: list[dict] = [{"role": "system", "content": build_system_prompt(context)}]
    messages += _sanitize_history(history)
    messages.append({"role": "user", "content": (message or "").strip()[:4000]})

    actions: list[dict] = []
    mutated = False
    navigate_trip_id = None
    total_in = total_out = llm_calls = 0
    reply = ""
    use_json_proto = False

    for _round in range(MAX_TOOL_ROUNDS):
        data, use_json_proto = _dispatch_chat_step(
            messages, api_key, force_json_protocol=use_json_proto,
        )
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
                    result = _call_tool_safe(impl, args)
                except TypeError as e:
                    result = {"error": f"參數錯誤: {e}"}
                except Exception as e:
                    result = {"error": str(e)}

            # 工具實作可帶 _refs（訂票／查價連結）與 _navigate_trip_id（新建旅程快速跳轉）
            refs = []
            if isinstance(result, dict):
                raw_refs = result.pop("_refs", None)
                if isinstance(raw_refs, list):
                    refs = [r for r in raw_refs
                            if isinstance(r, dict) and r.get("url")][:4]
                nav_tid = result.pop("_navigate_trip_id", None)
                if nav_tid:
                    navigate_trip_id = str(nav_tid)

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
        "navigate_trip_id": navigate_trip_id,
        "model": display_model_label(),
        "provider": provider_value(),
        "usage": {"input_tokens": total_in, "output_tokens": total_out, "llm_calls": llm_calls},
    }
