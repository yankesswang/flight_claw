"""Shared multimodal VLM JSON completion contract for FlightClaw.

Used by stay interior quality scoring (P0-3) and receipt/confirmation intake
(P0-9) so Wave 2 modules share one tested VLM boundary without editing `agent.py`.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

try:
    from . import agent, usage
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import agent
    import usage


class VisionUnsupportedError(agent.AgentError):
    """Raised when the active LLM provider cannot run multimodal vision or is blocked in test mode."""


def _is_test_mode() -> bool:
    return (os.environ.get("FLIGHTCLAW_TEST_MODE") or "").strip() == "1"


def _normalize_images(images_b64: list[dict] | None) -> list[dict]:
    clean: list[dict] = []
    for item in images_b64 or []:
        if not isinstance(item, dict):
            continue
        raw = str(item.get("data") or "").strip()
        if not raw:
            continue
        if raw.startswith("data:"):
            data_url = raw
        else:
            mime = str(item.get("mime") or "image/jpeg").strip() or "image/jpeg"
            data_url = f"data:{mime};base64,{raw}"
        clean.append({"type": "image_url", "image_url": {"url": data_url}})
    return clean


def _post_chat_completions(url: str, payload: dict, api_key: str, is_local: bool) -> dict:
    headers = {"Content-Type": "application/json"}
    effective_key = api_key or ("local" if is_local else "")
    if effective_key:
        headers["Authorization"] = f"Bearer {effective_key}"

    req = urllib.request.Request(
        f"{url.rstrip('/')}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
    )
    last_err: Exception | None = None
    max_attempts = 1 if is_local else 3
    for attempt in range(max_attempts):
        try:
            with urllib.request.urlopen(req, timeout=agent.LLM_TIMEOUT) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            body = exc.read().decode(errors="replace")[:500]
            if is_local and exc.code in (400, 404, 422) and "response_format" in payload:
                raise _JsonModeUnsupportedError(body)
            friendly, retryable = agent._friendly_http_error(exc.code, body)
            if retryable and attempt < max_attempts - 1:
                last_err = agent.AgentError(friendly)
                time.sleep(2 * (attempt + 1))
                continue
            raise agent.AgentError(friendly)
        except Exception as exc:
            if is_local:
                raise agent.AgentError(
                    f"無法連線到地端 LLM（{url}）：請確認 Ollama 或 LM Studio 已啟動。"
                )
            last_err = agent.AgentError(f"Vision LLM 連線失敗: {exc}")
            if attempt < max_attempts - 1:
                time.sleep(2 * (attempt + 1))
    raise last_err or agent.AgentError("Vision LLM 呼叫失敗")


class _JsonModeUnsupportedError(Exception):
    pass


def complete_vision_json(
    system: str,
    user_text: str,
    images_b64: list[dict] | None = None,
    *,
    operation: str = "vision.json",
) -> dict:
    """Run a multimodal (or text-only fallback) JSON completion and record token usage.

    Each entry in `images_b64` is `{"mime": "image/jpeg"|"image/png"|"image/webp", "data": "<base64>"}`.
    """
    prov = agent.provider_value()
    image_parts = _normalize_images(images_b64)

    if not image_parts:
        if prov in ("openai", "local") and _is_test_mode():
            base_url = agent.base_url_value()
            if not agent.is_local_url(base_url):
                raise VisionUnsupportedError("blocked external LLM call in test mode")
        return agent.complete_json(system, user_text, operation=operation)

    if prov in ("claude_cli", "codex_cli"):
        raise VisionUnsupportedError(
            f"目前後端「{prov}」不支援圖片多模態解析，請切換為 OpenAI 相容端點或地端 VLM，或改以文字輸入。"
        )

    ready, err = agent.provider_ready()
    if not ready:
        raise agent.AgentError(err)

    base_url = agent.base_url_value()
    is_local = prov == "local" or agent.is_local_url(base_url)
    if _is_test_mode() and not agent.is_local_url(base_url):
        raise VisionUnsupportedError("blocked external vision call in test mode")

    model = agent.model_name()
    api_key = agent.api_key_value()
    content: list[dict] = [{"type": "text", "text": user_text or ""}]
    content.extend(image_parts)

    payload: dict = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": content},
        ],
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
    }

    try:
        try:
            data = _post_chat_completions(base_url, payload, api_key, is_local)
        except _JsonModeUnsupportedError:
            fallback_payload = dict(payload)
            fallback_payload.pop("response_format", None)
            fallback_payload["messages"] = [
                {"role": "system", "content": system + "\n\n請只輸出單一合法 JSON 物件。"},
                {"role": "user", "content": content},
            ]
            data = _post_chat_completions(base_url, fallback_payload, api_key, is_local)
    except Exception as exc:
        usage.record("openai", operation, units=1, model=model, ok=False, error=str(exc))
        raise

    u = data.get("usage") or {}
    in_tok = int(u.get("prompt_tokens") or 0)
    out_tok = int(u.get("completion_tokens") or 0)
    usage.record(
        "openai",
        operation,
        units=1,
        model=model,
        input_tokens=in_tok,
        output_tokens=out_tok,
        ok=True,
    )

    raw_text = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
    parsed = agent._extract_json_object(raw_text)
    if not isinstance(parsed, dict):
        raise agent.AgentError(f"模型沒有回出可以讀的 JSON：{raw_text[:200]}")
    return parsed
