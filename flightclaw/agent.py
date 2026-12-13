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

import concurrent.futures
import contextvars
import glob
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
from typing import Any, Callable, Iterator

try:
    from . import airports, database, holidays, mcp_client, memory, settings, tool_registry, usage
    from .database import get_setting
    from .scripts.env_config import env_str
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import airports
    import database
    import holidays
    import mcp_client
    import memory
    import settings
    import tool_registry
    import usage
    from database import get_setting
    try:
        from scripts.env_config import env_str
    except ImportError:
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
    if name == "claude":
        return _editor_bundled_claude()
    return None


def _editor_bundled_claude() -> str | None:
    """只裝了 VS Code / Cursor 擴充功能時，claude 不在 PATH 上；改用擴充內附的執行檔。"""
    found: list[tuple[tuple[int, ...], str]] = []
    for root in ("~/.vscode/extensions", "~/.cursor/extensions"):
        pattern = os.path.join(
            os.path.expanduser(root), "anthropic.claude-code-*", "resources", "native-binary", "claude"
        )
        for cand in glob.glob(pattern):
            ver = re.search(r"claude-code-(\d+(?:\.\d+)*)", cand)
            if ver and os.access(cand, os.X_OK):
                found.append((tuple(int(n) for n in ver.group(1).split(".")), cand))
    return max(found)[1] if found else None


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


# ---------- 工具定義（canonical registry 在 tool_registry.py，實作由 api.py 註冊） ----------

TOOL_SCHEMAS = tool_registry.TOOL_SCHEMAS
_ACTION_LABELS = tool_registry.ACTION_LABELS
_MUTATING_TOOLS = tool_registry.MUTATING_TOOLS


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
    trip_id = None
    if isinstance(context, dict):
        parts = []
        if context.get("trip_id"):
            trip_id = str(context["trip_id"])
            parts.append(
                f"- 使用者目前正打開旅程：**{context.get('trip_name') or context['trip_id']}**"
                f"（trip_id=`{context['trip_id']}`，視圖：{context.get('view') or 'overview'}）。"
                "若使用者說「這趟」「幫我記一筆」「Day 2」「住宿」「清單」而沒指定其他旅程，直接操作這個 trip_id，不用再問。"
            )
        elif context.get("tab"):
            parts.append(f"- 使用者目前位於頁面：{context.get('tab')}")
        if parts:
            ctx_block = "\n目前畫面情境：\n" + "\n".join(parts) + "\n"

    mem_block = ""
    try:
        mem_text = memory.format_memory_context(trip_id=trip_id)
        if mem_text:
            mem_block = "\n使用者長期偏好與旅程記憶（請優先尊重，但以當前對話明確要求為準）：\n" + mem_text + "\n"
    except Exception:  # noqa: BLE001 - memory read failure must never break chat
        mem_block = ""

    return f"""你是 FlightClaw 的全能旅行助理，目標是讓使用者「只用講的就能完成整趟旅行的所有大小事」：
包含看本週好價提案、請假區間試算、查即時機票與住宿、盯目標價、建立旅程、一鍵 AI 生成每日行程、
反推最佳住宿區、找 Google＋Tabelog 高分餐廳、登記飯店與門票、外幣記帳與分帳、管理行前清單、查匯率與換匯換算。

今天日期：{today}（台北時間，星期{weekday}）
使用者出發地：{home_label} —— 使用者沒講出發地時一律用它。
價格幣別：TWD（新台幣）。
{ctx_block}{mem_block}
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
                     json_mode: bool = False, tools: list[dict] | None = None) -> dict:
    payload: dict = {
        "model": model_name(),
        "messages": messages,
        "temperature": 0.3,
    }
    if with_tools:
        payload["tools"] = tools if tools is not None else TOOL_SCHEMAS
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


def _compact_tool_catalog(tools: list[dict] | None = None) -> str:
    """把可用工具壓縮成精簡清單，給 claude -p / codex / 無原生 tools 的地端模型使用。"""
    lines = []
    for item in (tools if tools is not None else TOOL_SCHEMAS):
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


def _format_messages_for_text_llm(messages: list[dict], *, tools: list[dict] | None = None) -> tuple[str, str]:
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
        f"{_compact_tool_catalog(tools)}\n\n"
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


def _json_protocol_completion(messages: list[dict], call_text_fn, *, tools: list[dict] | None = None) -> dict:
    """用純文字 LLM（claude -p / codex / 不支援 tools 的地端模型）模擬標準 OpenAI tool_calls 回傳。"""
    sys_prompt, user_prompt = _format_messages_for_text_llm(messages, tools=tools)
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


def _dispatch_chat_step(messages: list[dict], api_key: str, *, force_json_protocol: bool = False,
                        tools: list[dict] | None = None) -> tuple[dict, bool]:
    """回傳 (OpenAI-shaped response dict, used_json_protocol)。"""
    prov = provider_value()
    if prov == "claude_cli":
        return _json_protocol_completion(messages, _claude_cli_text, tools=tools), True
    if prov == "codex_cli":
        return _json_protocol_completion(messages, _codex_cli_text, tools=tools), True
    if force_json_protocol:
        def _local_plain(sys_p: str, usr_p: str):
            res = _chat_completion(
                [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
                api_key,
                with_tools=False,
            )
            txt = (((res.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
            return txt, (res.get("usage") or {})
        return _json_protocol_completion(messages, _local_plain, tools=tools), True
    try:
        return _chat_completion(messages, api_key, with_tools=True, tools=tools), False
    except _ToolsUnsupportedError:
        return _dispatch_chat_step(messages, api_key, force_json_protocol=True, tools=tools)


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


def _trim_str(val: str, limit: int) -> str:
    if len(val) <= limit:
        return val
    return val[: max(1, limit - 1)] + "…"


def _condense_item(item: Any, text_cap: int = 240) -> Any:
    """Trim verbose text fields inside a single list item while keeping structured keys."""
    if isinstance(item, str):
        return _trim_str(item, text_cap)
    if not isinstance(item, dict):
        return item
    out: dict[str, Any] = {}
    for k, v in item.items():
        if isinstance(v, str):
            cap = text_cap if k in ("description", "snippet", "excerpt", "content", "notes", "note", "hours_json", "raw_text") else min(text_cap, 300)
            out[k] = _trim_str(v, cap)
        elif isinstance(v, list):
            if len(v) > 5:
                out[k] = [_condense_item(x, min(text_cap, 120)) for x in v[:5]]
                out[f"{k}_count"] = len(v)
            else:
                out[k] = [_condense_item(x, min(text_cap, 120)) for x in v]
        elif isinstance(v, dict):
            if len(json.dumps(v, ensure_ascii=False, default=str)) > 400:
                out[k] = {sk: _trim_str(sv, 120) if isinstance(sv, str) else sv for sk, sv in list(v.items())[:12]}
            else:
                out[k] = v
        else:
            out[k] = v
    return out


def _summarize_tool_result(result: Any, max_chars: int = TOOL_RESULT_MAX_CHARS) -> str:
    """Schema-aware JSON condensation within `max_chars`, replacing blind [:7000] slicing.

    Preserves scalar metadata, counts, warnings, advice, and `_refs`, while progressively
    condensing large list payloads so the model always receives valid, high-density JSON.
    """
    if isinstance(result, str):
        raw_str = result
        try:
            parsed = json.loads(result)
        except (ValueError, TypeError):
            if len(raw_str) <= max_chars:
                return raw_str
            return json.dumps({
                "summary": _trim_str(raw_str, max(200, max_chars - 80)),
                "_truncated": True,
                "_orig_chars": len(raw_str),
            }, ensure_ascii=False)
        result_obj: Any = parsed
    else:
        result_obj = result
        raw_str = json.dumps(result_obj, ensure_ascii=False, default=str)

    if len(raw_str) <= max_chars:
        return raw_str

    if isinstance(result_obj, list):
        total = len(result_obj)
        for keep in (12, 8, 5, 3, 2, 1):
            condensed = {
                "total_count": total,
                "shown_count": min(keep, total),
                "items": [_condense_item(x, 180) for x in result_obj[:keep]],
                "_condensed": True,
            }
            s = json.dumps(condensed, ensure_ascii=False, default=str)
            if len(s) <= max_chars:
                return s
        return json.dumps({"total_count": total, "items": [], "_condensed": True}, ensure_ascii=False)

    if not isinstance(result_obj, dict):
        return json.dumps({
            "value": _trim_str(str(result_obj), max(100, max_chars - 60)),
            "_condensed": True,
        }, ensure_ascii=False)

    # Identify list fields and preserve counts + top items
    working: dict[str, Any] = {}
    list_keys: list[str] = []
    priority_keys = (
        "ok", "error", "warning", "warnings", "advice", "summary",
        "count", "total", "total_count", "total_twd", "currency",
        "trip_id", "flight_id", "name_matched", "is_demo", "freshness", "_refs",
    )
    for k in priority_keys:
        if k in result_obj:
            working[k] = result_obj[k]

    for k, v in result_obj.items():
        if k in working:
            continue
        if isinstance(v, list):
            list_keys.append(k)
            working[k] = v
        elif isinstance(v, str):
            working[k] = _trim_str(v, 500)
        elif isinstance(v, dict):
            sub_s = json.dumps(v, ensure_ascii=False, default=str)
            if len(sub_s) > 1200:
                working[k] = _condense_item(v, 180)
            else:
                working[k] = v
        else:
            working[k] = v

    counts_meta: dict[str, int] = {}
    for lk in list_keys:
        counts_meta[lk] = len(result_obj[lk])
    if counts_meta:
        working["_counts"] = counts_meta
    working["_condensed"] = True

    candidate = json.dumps(working, ensure_ascii=False, default=str)
    if len(candidate) <= max_chars:
        return candidate

    # Progressively shrink list items and per-item string lengths
    for keep_n, text_cap in ((10, 220), (6, 160), (4, 120), (3, 90), (2, 70), (1, 60)):
        for lk in list_keys:
            orig_list = result_obj[lk]
            working[lk] = [_condense_item(x, text_cap) for x in orig_list[:keep_n]]
        # Also trim any remaining long strings/dicts
        for k, v in list(working.items()):
            if k in list_keys or k in ("_counts", "_condensed", "_refs"):
                continue
            if isinstance(v, str):
                working[k] = _trim_str(v, text_cap * 2)
            elif isinstance(v, dict):
                working[k] = _condense_item(v, text_cap)
        candidate = json.dumps(working, ensure_ascii=False, default=str)
        if len(candidate) <= max_chars:
            return candidate

    # Final safe minimal JSON preserving essential metadata & warnings/refs
    minimal: dict[str, Any] = {"_condensed": True}
    if counts_meta:
        minimal["_counts"] = counts_meta
    for k in ("ok", "error", "warning", "warnings", "advice", "trip_id", "flight_id", "_refs"):
        if k in result_obj:
            val = result_obj[k]
            minimal[k] = _trim_str(val, 300) if isinstance(val, str) else val
    for lk in list_keys:
        if result_obj[lk]:
            minimal[lk] = [_condense_item(result_obj[lk][0], 50)]
            if len(json.dumps(minimal, ensure_ascii=False, default=str)) > max_chars:
                minimal[lk] = []
    out_s = json.dumps(minimal, ensure_ascii=False, default=str)
    if len(out_s) <= max_chars:
        return out_s
    # Absolute safety net (valid JSON)
    minimal.pop("_refs", None)
    for lk in list_keys:
        minimal[lk] = []
    return json.dumps(minimal, ensure_ascii=False, default=str)[:max_chars]


def _truncate_result(text: str) -> str:
    return _summarize_tool_result(text, TOOL_RESULT_MAX_CHARS)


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


def _prepare_request_tools(
    tool_impls: dict | None,
    extra_tools: list[dict] | None = None,
    extra_labels: dict[str, Callable] | None = None,
    include_mcp: bool = True,
) -> tuple[list[dict], dict[str, Callable], dict[str, Callable], set[str]]:
    """Build per-request tool schemas, impls, labels, and mutating set without mutating globals."""
    req_schemas = list(TOOL_SCHEMAS)
    req_impls = dict(tool_impls or {})
    req_labels = dict(_ACTION_LABELS)
    req_mutating = set(_MUTATING_TOOLS)
    known_names = {
        (s.get("function") or {}).get("name")
        for s in req_schemas
        if isinstance(s, dict)
    }

    if extra_labels:
        req_labels.update(extra_labels)

    for entry in extra_tools or []:
        if not isinstance(entry, dict):
            continue
        if "schema" in entry and isinstance(entry["schema"], dict):
            schema = entry["schema"]
            fn_name = (schema.get("function") or {}).get("name")
            if fn_name and fn_name not in known_names:
                req_schemas.append(schema)
                known_names.add(fn_name)
            if fn_name and callable(entry.get("impl")) and fn_name not in req_impls:
                req_impls[fn_name] = entry["impl"]
            if fn_name and callable(entry.get("label")) and fn_name not in req_labels:
                req_labels[fn_name] = entry["label"]
            if fn_name and entry.get("mutating"):
                req_mutating.add(fn_name)
        elif entry.get("type") == "function":
            fn_name = (entry.get("function") or {}).get("name")
            if fn_name and fn_name not in known_names:
                req_schemas.append(entry)
                known_names.add(fn_name)

    if include_mcp:
        try:
            mcp_schemas, mcp_impls, mcp_labels = mcp_client.load_request_tools(
                existing_names=known_names,
            )
            for s in mcp_schemas:
                fn_name = (s.get("function") or {}).get("name")
                if fn_name and fn_name not in known_names:
                    req_schemas.append(s)
                    known_names.add(fn_name)
            for k, v in mcp_impls.items():
                req_impls.setdefault(k, v)
            for k, v in mcp_labels.items():
                req_labels.setdefault(k, v)
        except Exception:  # noqa: BLE001 - MCP discovery failure must never block native chat
            pass

    return req_schemas, req_impls, req_labels, req_mutating


def _exec_tool_worker(impl: Callable, args: dict) -> tuple[object, int]:
    """Execute one tool call cleanly inside a worker thread (with own DB connection via get_session)."""
    t0 = time.monotonic()
    try:
        res = _call_tool_safe(impl, args)
    except TypeError as e:
        res = {"error": f"參數錯誤: {e}"}
    except Exception as e:  # noqa: BLE001
        res = {"error": str(e)}
    elapsed_ms = int(round((time.monotonic() - t0) * 1000))
    return res, elapsed_ms


def _finalize_tool_outcome(
    name: str,
    args: dict,
    result: object,
    elapsed_ms: int,
    req_labels: dict[str, Callable],
    req_mutating: set[str],
) -> tuple[dict, object, str | None, bool]:
    refs: list[dict] = []
    nav_tid: str | None = None
    if isinstance(result, dict):
        raw_refs = result.pop("_refs", None)
        if isinstance(raw_refs, list):
            refs = [r for r in raw_refs if isinstance(r, dict) and r.get("url")][:6]
        raw_nav = result.pop("_navigate_trip_id", None)
        if raw_nav:
            nav_tid = str(raw_nav)

    ok = not (isinstance(result, dict) and result.get("error"))
    is_mutated = bool(ok and name in req_mutating)
    label_fn = req_labels.get(name)
    label = label_fn(args) if label_fn else name
    action = {
        "tool": name,
        "label": label,
        "ok": ok,
        "refs": refs,
        "duration_ms": elapsed_ms,
    }
    return action, result, nav_tid, is_mutated


def _is_parallelizable_tool(name: str, impl: Callable | None, req_mutating: set[str]) -> bool:
    return (
        impl is not None
        and name not in req_mutating
        and not name.startswith("mcp_")
    )


def _execute_tool_calls_round(
    tool_calls: list[dict],
    req_impls: dict[str, Callable],
    req_labels: dict[str, Callable],
    req_mutating: set[str],
) -> Iterator[tuple[str, Any]]:
    """Execute one round of tool_calls, running contiguous native read-only runs in parallel.

    Yields:
      - ("tool_done", action_dict) as each tool completes
      - ("round_complete", (round_actions, round_tool_messages, round_mutated, round_nav_tid))
    preserving exact original `tool_calls` order in `round_actions` and `round_tool_messages`.
    """
    parsed_calls: list[tuple[int, dict, str, dict, Callable | None, bool]] = []
    for idx, call in enumerate(tool_calls):
        fn = call.get("function") or {}
        name = str(fn.get("name") or "")
        try:
            args = json.loads(fn.get("arguments") or "{}")
            if not isinstance(args, dict):
                args = {}
        except (ValueError, TypeError):
            args = {}
        impl = req_impls.get(name)
        parallel_ok = _is_parallelizable_tool(name, impl, req_mutating)
        parsed_calls.append((idx, call, name, args, impl, parallel_ok))

    raw_results: dict[int, tuple[object, int]] = {}
    outcomes: dict[int, tuple[dict, object, str | None, bool]] = {}

    # Group contiguous runs: parallelizable segments with >= 2 calls use ThreadPoolExecutor(max_workers=4)
    i = 0
    n = len(parsed_calls)
    while i < n:
        if parsed_calls[i][5]:
            j = i
            while j < n and parsed_calls[j][5]:
                j += 1
            segment = parsed_calls[i:j]
            if len(segment) >= 2:
                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
                    future_to_item = {}
                    for item in segment:
                        idx, _call, name, args, impl, _par = item
                        ctx = contextvars.copy_context()
                        fut = executor.submit(ctx.run, _exec_tool_worker, impl, args)
                        future_to_item[fut] = item
                    for fut in concurrent.futures.as_completed(future_to_item):
                        idx, _call, name, args, _impl, _par = future_to_item[fut]
                        try:
                            res, elapsed_ms = fut.result()
                        except Exception as exc:  # noqa: BLE001
                            res, elapsed_ms = {"error": str(exc)}, 0
                        raw_results[idx] = (res, elapsed_ms)
                        outcome = _finalize_tool_outcome(
                            name, args, res, elapsed_ms, req_labels, req_mutating,
                        )
                        outcomes[idx] = outcome
                        yield ("tool_done", outcome[0])
            else:
                idx, _call, name, args, impl, _par = segment[0]
                res, elapsed_ms = _exec_tool_worker(impl, args)
                raw_results[idx] = (res, elapsed_ms)
                outcome = _finalize_tool_outcome(
                    name, args, res, elapsed_ms, req_labels, req_mutating,
                )
                outcomes[idx] = outcome
                yield ("tool_done", outcome[0])
            i = j
        else:
            idx, _call, name, args, impl, _par = parsed_calls[i]
            if impl is None:
                res, elapsed_ms = {"error": f"未知工具 {name}"}, 0
            else:
                res, elapsed_ms = _exec_tool_worker(impl, args)
            raw_results[idx] = (res, elapsed_ms)
            outcome = _finalize_tool_outcome(
                name, args, res, elapsed_ms, req_labels, req_mutating,
            )
            outcomes[idx] = outcome
            yield ("tool_done", outcome[0])
            i += 1

    round_actions: list[dict] = []
    round_messages: list[dict] = []
    round_mutated = False
    round_nav_tid: str | None = None

    for idx, call, _name, _args, _impl, _par in parsed_calls:
        action, result, nav_tid, is_mutated = outcomes[idx]
        if is_mutated:
            round_mutated = True
        if nav_tid:
            round_nav_tid = nav_tid
        round_actions.append({
            "tool": action["tool"],
            "label": action["label"],
            "ok": action["ok"],
            "refs": action["refs"],
        })
        round_messages.append({
            "role": "tool",
            "tool_call_id": call.get("id", ""),
            "content": _summarize_tool_result(result, TOOL_RESULT_MAX_CHARS),
        })

    yield ("round_complete", (round_actions, round_messages, round_mutated, round_nav_tid))


def _chat_completion_stream(
    messages: list,
    api_key: str,
    *,
    tools: list[dict] | None = None,
) -> Iterator[tuple[str, Any]]:
    """Stream OpenAI-compatible /chat/completions, handling both SSE and JSON responses."""
    payload: dict = {
        "model": model_name(),
        "messages": messages,
        "temperature": 0.3,
        "tools": tools if tools is not None else TOOL_SCHEMAS,
        "tool_choice": "auto",
        "stream": True,
    }
    url = f"{base_url_value()}/chat/completions"
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    effective_key = api_key or ("local" if (provider_value() == "local" or is_local_url(url)) else "")
    if effective_key:
        headers["Authorization"] = f"Bearer {effective_key}"

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
    )
    is_local = provider_value() == "local" or is_local_url(url)
    max_attempts = 1 if is_local else 3
    last_err = None

    for attempt in range(max_attempts):
        try:
            with urllib.request.urlopen(req, timeout=LLM_TIMEOUT) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "text/event-stream" not in ctype:
                    data = json.loads(resp.read() or b"{}")
                    msg = ((data.get("choices") or [{}])[0].get("message") or {})
                    if not msg.get("tool_calls") and msg.get("content"):
                        yield ("delta", str(msg["content"]))
                    yield ("response", data)
                    return

                content_parts: list[str] = []
                tool_calls_map: dict[int, dict] = {}
                usage_info: dict = {}
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except ValueError:
                        continue
                    if isinstance(chunk.get("usage"), dict):
                        usage_info = chunk["usage"]
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    text_piece = delta.get("content")
                    if isinstance(text_piece, str) and text_piece:
                        content_parts.append(text_piece)
                        yield ("delta", text_piece)
                    for tc in delta.get("tool_calls") or []:
                        if not isinstance(tc, dict):
                            continue
                        t_idx = int(tc.get("index", 0))
                        entry = tool_calls_map.setdefault(t_idx, {
                            "id": "",
                            "type": "function",
                            "function": {"name": "", "arguments": ""},
                        })
                        if tc.get("id"):
                            entry["id"] = str(tc["id"])
                        fn_delta = tc.get("function") or {}
                        if fn_delta.get("name"):
                            entry["function"]["name"] += str(fn_delta["name"])
                        if fn_delta.get("arguments"):
                            entry["function"]["arguments"] += str(fn_delta["arguments"])

                assembled_calls = [tool_calls_map[k] for k in sorted(tool_calls_map.keys())] if tool_calls_map else None
                assembled_msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": "".join(content_parts) if content_parts else None,
                }
                if assembled_calls:
                    assembled_msg["tool_calls"] = assembled_calls
                yield ("response", {
                    "choices": [{"message": assembled_msg}],
                    "usage": usage_info,
                })
                return
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:500]
            if is_local and e.code in (400, 404, 422) and (
                "tool" in body.lower() or "function" in body.lower()
            ):
                raise _ToolsUnsupportedError(body)
            friendly, retryable = _friendly_http_error(e.code, body)
            if retryable and attempt < max_attempts - 1:
                last_err = AgentError(friendly)
                time.sleep(2 * (attempt + 1))
                continue
            raise AgentError(friendly)
        except Exception as e:
            if is_local:
                raise AgentError(
                    f"無法連線到地端 LLM（{base_url_value()}）：請確認 Ollama（`ollama serve`）或 LM Studio 已啟動。"
                )
            last_err = AgentError(f"LLM 連線失敗: {e}")
            if attempt < max_attempts - 1:
                time.sleep(2 * (attempt + 1))
    raise last_err or AgentError("LLM 呼叫失敗")


def _dispatch_chat_step_stream(
    messages: list[dict],
    api_key: str,
    *,
    force_json_protocol: bool = False,
    tools: list[dict] | None = None,
) -> Iterator[tuple[str, Any]]:
    prov = provider_value()
    if prov in ("claude_cli", "codex_cli") or force_json_protocol:
        data, used_json = _dispatch_chat_step(
            messages,
            api_key,
            force_json_protocol=force_json_protocol,
            tools=tools,
        )
        msg = ((data.get("choices") or [{}])[0].get("message") or {})
        if not msg.get("tool_calls") and msg.get("content"):
            yield ("delta", str(msg["content"]))
        yield ("response", (data, used_json))
        return

    try:
        resp_data = None
        for ev_kind, ev_val in _chat_completion_stream(messages, api_key, tools=tools):
            if ev_kind == "delta":
                yield ("delta", ev_val)
            elif ev_kind == "response":
                resp_data = ev_val
        yield ("response", (resp_data or {}, False))
    except _ToolsUnsupportedError:
        for ev_kind, ev_val in _dispatch_chat_step_stream(
            messages, api_key, force_json_protocol=True, tools=tools,
        ):
            yield (ev_kind, ev_val)


def _build_initial_messages(
    message: str | list[dict],
    history: list | None,
    context: dict | None,
) -> list[dict]:
    if isinstance(message, list):
        msgs = [dict(m) for m in message if isinstance(m, dict)]
        if not msgs or msgs[0].get("role") != "system":
            msgs.insert(0, {"role": "system", "content": build_system_prompt(context)})
        return msgs
    msgs = [{"role": "system", "content": build_system_prompt(context)}]
    msgs += _sanitize_history(history or [])
    msgs.append({"role": "user", "content": (message or "").strip()[:4000]})
    return msgs


def stream_chat(
    message: str | list[dict],
    history: list | None = None,
    tool_impls: dict | None = None,
    context: dict | None = None,
    *,
    extra_tools: list[dict] | None = None,
    extra_labels: dict[str, Callable] | None = None,
    include_mcp: bool = True,
) -> Iterator[dict]:
    """Streaming agent loop yielding structured SSE-ready events:

      - `{"event": "status", "data": {...}}`
      - `{"event": "tool_done", "data": {...}}`
      - `{"event": "delta", "data": {"text": ...}}`
      - `{"event": "done", "data": {reply, actions, mutated, navigate_trip_id, model, provider, usage}}`
      - `{"event": "error", "data": {"message": ...}}`
    """
    ready, not_ready_msg = provider_ready()
    if not ready:
        yield {"event": "error", "data": {"message": not_ready_msg}}
        return

    api_key = api_key_value()
    req_schemas, req_impls, req_labels, req_mutating = _prepare_request_tools(
        tool_impls,
        extra_tools=extra_tools,
        extra_labels=extra_labels,
        include_mcp=include_mcp,
    )
    messages = _build_initial_messages(message, history, context)

    actions: list[dict] = []
    mutated = False
    navigate_trip_id = None
    total_in = total_out = llm_calls = 0
    reply = ""
    use_json_proto = False

    try:
        for round_idx in range(MAX_TOOL_ROUNDS):
            yield {
                "event": "status",
                "data": {
                    "stage": "thinking",
                    "round": round_idx + 1,
                    "message": "思考中…" if round_idx == 0 else "整理工具結果中…",
                },
            }

            data: dict = {}
            emitted_delta_this_round = False

            for ev_kind, ev_val in _dispatch_chat_step_stream(
                messages, api_key, force_json_protocol=use_json_proto, tools=req_schemas,
            ):
                if ev_kind == "delta":
                    yield {"event": "delta", "data": {"text": ev_val}}
                    emitted_delta_this_round = True
                elif ev_kind == "response":
                    data, use_json_proto = ev_val

            llm_calls += 1
            usage_obj = data.get("usage") or {}
            total_in += usage_obj.get("prompt_tokens", 0)
            total_out += usage_obj.get("completion_tokens", 0)

            choice = (data.get("choices") or [{}])[0]
            msg = choice.get("message") or {}
            tool_calls = msg.get("tool_calls")

            if not tool_calls:
                reply = (msg.get("content") or "").strip()
                if reply and not emitted_delta_this_round:
                    yield {"event": "delta", "data": {"text": reply}}
                break

            tool_names = [str(((c.get("function") or {}).get("name")) or "") for c in tool_calls]
            yield {
                "event": "status",
                "data": {
                    "stage": "calling_tools",
                    "round": round_idx + 1,
                    "tools": tool_names,
                    "message": f"執行 {len(tool_names)} 項工具…",
                },
            }

            messages.append({
                "role": "assistant",
                "content": msg.get("content"),
                "tool_calls": tool_calls,
            })

            for ev_kind, ev_val in _execute_tool_calls_round(
                tool_calls, req_impls, req_labels, req_mutating,
            ):
                if ev_kind == "tool_done":
                    yield {"event": "tool_done", "data": ev_val}
                elif ev_kind == "round_complete":
                    r_actions, r_msgs, r_mutated, r_nav = ev_val
                    actions.extend(r_actions)
                    messages.extend(r_msgs)
                    if r_mutated:
                        mutated = True
                    if r_nav:
                        navigate_trip_id = r_nav
        else:
            reply = "這個問題需要的查詢太多輪了，我先停在這裡 —— 請把需求拆小一點再問我一次。"
            yield {"event": "delta", "data": {"text": reply}}
    except AgentError as exc:
        yield {"event": "error", "data": {"message": str(exc)}}
        return
    except Exception as exc:  # noqa: BLE001
        yield {"event": "error", "data": {"message": f"助理執行失敗：{exc}"}}
        return

    _log_cost(total_in, total_out, llm_calls)
    yield {
        "event": "done",
        "data": {
            "reply": reply or "（沒有產生回覆，請再試一次）",
            "actions": actions,
            "mutated": mutated,
            "navigate_trip_id": navigate_trip_id,
            "model": display_model_label(),
            "provider": provider_value(),
            "usage": {"input_tokens": total_in, "output_tokens": total_out, "llm_calls": llm_calls},
        },
    }


def run_chat(
    message: str,
    history: list,
    tool_impls: dict,
    context: dict | None = None,
    *,
    extra_tools: list[dict] | None = None,
    extra_labels: dict[str, Callable] | None = None,
    include_mcp: bool = True,
) -> dict:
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

    req_schemas, req_impls, req_labels, req_mutating = _prepare_request_tools(
        tool_impls,
        extra_tools=extra_tools,
        extra_labels=extra_labels,
        include_mcp=include_mcp,
    )
    messages = _build_initial_messages(message, history, context)

    actions: list[dict] = []
    mutated = False
    navigate_trip_id = None
    total_in = total_out = llm_calls = 0
    reply = ""
    use_json_proto = False

    for _round in range(MAX_TOOL_ROUNDS):
        data, use_json_proto = _dispatch_chat_step(
            messages, api_key, force_json_protocol=use_json_proto, tools=req_schemas,
        )
        llm_calls += 1
        usage_obj = data.get("usage") or {}
        total_in += usage_obj.get("prompt_tokens", 0)
        total_out += usage_obj.get("completion_tokens", 0)

        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        tool_calls = msg.get("tool_calls")

        if not tool_calls:
            reply = (msg.get("content") or "").strip()
            break

        # 把 assistant 的 tool_calls 訊息原樣放回去，再執行（原生唯讀工具會平行執行，並維持原序回傳）
        messages.append({
            "role": "assistant",
            "content": msg.get("content"),
            "tool_calls": tool_calls,
        })
        for ev_kind, ev_val in _execute_tool_calls_round(
            tool_calls, req_impls, req_labels, req_mutating,
        ):
            if ev_kind == "round_complete":
                r_actions, r_msgs, r_mutated, r_nav = ev_val
                actions.extend(r_actions)
                messages.extend(r_msgs)
                if r_mutated:
                    mutated = True
                if r_nav:
                    navigate_trip_id = r_nav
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
