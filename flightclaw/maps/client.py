"""Composio 代理：把請求原樣轉給 Google，只注入憑證。

## 為什麼走代理而不是 Composio 的封裝 action

Composio 的封裝 action（`GOOGLE_MAPS_*`）只轉發每個端點參數的一個固定子集，
其餘**靜靜丟掉，不報錯也不警告**。`languageCode` 就是其中之一，而它的差別不小：
封裝 action 回 `Suhang Restaurant`，代理回 `蘇杭餐廳 大坪林店`。

`/tools/execute/proxy` 沒有這層白名單，計費也完全一樣。所以代理是預設路徑，
封裝 action 只在代理失敗時當退路（某些 Composio key 沒有 proxy_execute 權限）。

## 這個連線實際能做什麼（2026-08-24 實測）

auth config `ac_JK0AdrGp2g5_` 是 **OAUTH2** 模式，而 Google Maps Platform 的新舊
API 對憑證的要求不一樣：

    ✅ Places API (New)              searchText / searchNearby / details
    ✅ Routes API v2                 computeRoutes、computeRouteMatrix（DRIVE / WALK）
    ❌ Routes API v2 的 TRANSIT      回空 routes / ROUTE_NOT_FOUND
    ❌ 舊版 Distance Matrix API      REQUEST_DENIED：You must use an API key

大眾運輸與舊版 API 要的是 API key，不是 OAuth token。要拿到轉乘時間，得在 Composio
那邊另外建一個 **API_KEY 模式**的 google_maps auth config（toolkit 兩種都支援）。

在那之前，`routes.py` 對「走不到」的距離會用 DRIVE 當下限並標明 —— 而不是拿開車
時間假裝成搭車時間。京都的公車常常比開車慢，把 DRIVE 講成轉乘時間會讓人趕不上。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

# 走 env_config 而不是直接讀 os.environ：`.env` 是**被載入**的，不是 shell 匯出的。
# 直接讀 os.environ 的話，設定檔裡的 key 在這裡永遠是空的，而錯誤訊息會說
# 「還沒設定 COMPOSIO_API_KEY」—— 對著一個明明填好的檔案。
try:
    from ..scripts.env_config import env_str
except ImportError:  # loaded via sys.path, which is how every entry point runs
    from env_config import env_str

DEFAULT_BASE_URL = "https://backend.composio.dev/api/v3.1"
TOOLKIT = "google_maps"


class MapsUnconfigured(RuntimeError):
    """還沒設定。這是全新安裝的正常狀態，不是壞掉 —— 呼叫端要降級，不是 500。"""


class MapsError(RuntimeError):
    """呼叫失敗了。訊息要能讓人知道下一步做什麼。"""


def api_key() -> str:
    return env_str("COMPOSIO_API_KEY", "").strip()


def base_url() -> str:
    return (env_str("COMPOSIO_BASE_URL", DEFAULT_BASE_URL) or DEFAULT_BASE_URL).rstrip("/")


def configured() -> bool:
    return bool(api_key())


def _request(method: str, path: str, *, query: dict | None = None,
             body: dict | None = None, timeout: int = 60) -> dict:
    key = api_key()
    if not key:
        raise MapsUnconfigured(
            "還沒設定 COMPOSIO_API_KEY —— 在 flight_claw/.env 填上就會啟用地圖。")
    url = f"{base_url()}{path}"
    if query:
        url += "?" + urllib.parse.urlencode(query, doseq=True)
    raw = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=raw, method=method.upper(), headers={
        "Accept": "application/json",
        "Content-Type": "application/json",
        "x-api-key": key,
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8")
            payload = json.loads(text) if text else {}
            return payload if isinstance(payload, dict) else {"items": payload}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise MapsError(_error_message(exc.code, detail)) from exc
    except urllib.error.URLError as exc:
        raise MapsError(f"連不到 Composio：{exc.reason}") from exc


def _error_message(status: int, detail: str) -> str:
    try:
        payload = json.loads(detail)
        error = payload.get("error") if isinstance(payload, dict) else {}
        if isinstance(error, dict):
            parts = [str(error.get(k, "") or "").strip()
                     for k in ("message", "suggested_fix")]
            joined = " ".join(p for p in parts if p)
            if joined:
                return f"HTTP {status}: {joined}"
    except (ValueError, TypeError):
        pass
    return f"HTTP {status}: {' '.join(str(detail or '').split())[:400]}"


# ---------- 連線帳號 ----------

_ACCOUNT_CACHE: dict[str, str] = {}


def connected_account_id(refresh: bool = False) -> str:
    """哪一個 google_maps 連線帳號。環境變數釘死優先，否則取第一個 ACTIVE。

    釘死的用途是多帳號時不要每次抽籤 —— 一個回台北、一個回東京的搜尋偏好，
    輪流用會讓「附近」這個字的意思每次都不一樣。
    """
    pinned = env_str("COMPOSIO_GOOGLE_MAPS_CONNECTED_ACCOUNT_ID", "").strip()
    if pinned:
        return pinned
    if not refresh and _ACCOUNT_CACHE.get("id"):
        return _ACCOUNT_CACHE["id"]
    payload = _request("GET", "/connected_accounts", query={"limit": 100})
    for entry in (payload.get("items") or payload.get("data") or []):
        toolkit = (entry.get("toolkit") or {}).get("slug") or entry.get("toolkit_slug")
        if toolkit == TOOLKIT and str(entry.get("status", "")).upper() == "ACTIVE":
            _ACCOUNT_CACHE["id"] = entry.get("id") or ""
            return _ACCOUNT_CACHE["id"]
    raise MapsUnconfigured(
        "Composio 上沒有 ACTIVE 的 google_maps 連線 —— 到 Composio 後台把帳號接起來。")


def _decode(payload: dict) -> dict:
    """Composio 就算上游失敗也回 HTTP 200，真正的結果在信封裡。

    `computeRouteMatrix` 會回一個裸的 JSON 陣列 —— 當成「不是 dict」丟掉的話，
    一次付了錢而且成功的呼叫會解碼成空的，這是最難查的那種失敗。

    **沒有裁決的信封當失敗，不當成功。** 這裡原本寫的是
    `payload.get("successful", ..., True)` —— 預設成功。2026-08-28 那天，
    一趟大阪 17 天的行程送了 300 次 searchText，每一次都解碼成 `{}`：
    帳本上是 300 次 `ok=1`，畫面上是「排好 0 個地方」，而 `error` 欄位空白。
    一個沒有 successful／status_code／data 的東西根本不是 Composio 的回應格式，
    把它讀成「上游回了空結果」是猜 —— 猜錯的代價是使用者拿到一份空行程，
    還以為是自己選的目的地太冷門。
    """
    verdict = payload.get("successful", payload.get("success"))
    raw_status = payload.get("status_code", payload.get("statusCode"))
    try:
        upstream = int(raw_status) if raw_status is not None else None
    except (TypeError, ValueError):
        upstream = None
    if (verdict is None and upstream is None
            and "data" not in payload and "items" not in payload):
        raise MapsError(
            "Composio 回的東西看不出成功或失敗（沒有 successful／status_code／data）"
            f"——收到的鍵：{sorted(payload)[:8] or '（空的）'}。"
            "這通常是 API key 或連線帳號的問題，不是查無此地。")
    successful = True if verdict is None else verdict
    data = payload.get("data")
    if data is None:
        data = payload
    if successful is False or (upstream is not None and not 200 <= upstream < 300):
        detail = data if isinstance(data, dict) else {}
        message = str(detail.get("message") or detail.get("error")
                      or payload.get("error") or "").strip()
        raise MapsError(f"Google Maps 呼叫失敗（HTTP {upstream or '?'}）"
                        + (f"：{message}" if message else "。"))
    # 說成功、但信封裡塞著一個 error —— 一樣是失敗。Google 的錯誤回應長這樣，
    # 而 Places 的正常回應永遠不會有這個鍵。
    if isinstance(data, dict) and data.get("error"):
        inner = data["error"]
        message = (inner.get("message") if isinstance(inner, dict) else inner)
        raise MapsError("Google Maps 回了錯誤："
                        + (str(message).strip()[:200] or "（沒有訊息）"))
    if isinstance(data, dict):
        return data
    if isinstance(data, list):
        return {"items": data}
    return {}


def proxy(method: str, endpoint: str, *, body: dict | None = None,
          headers: dict | None = None, query: dict | None = None) -> dict:
    """一次計費呼叫。body 原樣轉給 Google，Composio 只注入憑證。"""
    parameters: list[dict] = []
    for key, value in (headers or {}).items():
        parameters.append({"name": str(key), "value": str(value), "type": "header"})
    for key, value in (query or {}).items():
        values = value if isinstance(value, list) else [value]
        for item in values:
            parameters.append({"name": str(key), "value": str(item), "type": "query"})
    envelope: dict = {
        "connected_account_id": connected_account_id(),
        "method": method.upper(),
        "endpoint": endpoint,
    }
    if parameters:
        envelope["parameters"] = parameters
    if body is not None:
        envelope["body"] = body
    return _decode(_request("POST", "/tools/execute/proxy", body=envelope))


def status() -> dict:
    """連線檢查。不花計費呼叫 —— 列帳號是管理端點，不是工具執行。"""
    if not configured():
        return {"configured": False, "connected": False,
                "note": "還沒設定 COMPOSIO_API_KEY。"}
    try:
        account = connected_account_id(refresh=True)
    except (MapsUnconfigured, MapsError) as exc:
        return {"configured": True, "connected": False, "note": str(exc)}
    return {
        "configured": True,
        "connected": True,
        "connected_account_id": account,
        # 實測過的能力邊界。寫在這裡是為了讓 UI 講得出「為什麼沒有轉乘時間」。
        "capabilities": {
            "places": True,
            "routes_drive": True,
            "routes_walk": True,
            "routes_transit": False,
        },
        "note": "大眾運輸時間需要 API_KEY 模式的 auth config；目前這個連線是 OAUTH2，"
                "只拿得到步行與開車。",
    }
