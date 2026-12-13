"""Built-in MCP Client Bridge for FlightClaw (P0-5).

Reads configured external MCP servers from:
  1. SQLite `mcp_servers` table (`database.McpServer`)
  2. Optional `mcp_servers.json` (`FLIGHTCLAW_MCP_CONFIG` or `<DATA_DIR>/mcp_servers.json`)

Features:
  - Supports `stdio` (`mcp.client.stdio`) and `streamable_http` (`mcp.client.streamable_http`).
  - Masks secret values in `env_json` (`mask_server_env()`).
  - Sanitizes tool names to `^[a-zA-Z0-9_-]{1,64}$` (`mcp_<server>_<tool>`).
  - Isolates per-server connection / timeout errors so one dead server never breaks chat.
  - Honors `FLIGHTCLAW_TEST_MODE=1` (skips external spawns/connections unless `test_transport`
    is injected or `streamable_http` points at loopback `127.0.0.1` / `localhost`).
  - Returns per-request schemas/impls/labels without mutating global `TOOL_SCHEMAS`.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import hashlib
import json
import os
import re
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy.exc import SQLAlchemyError

try:
    from . import database
    from .database import McpServer, get_session
    from .scripts.env_config import env_str
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import database
    from database import McpServer, get_session
    try:
        from scripts.env_config import env_str
    except ImportError:
        from env_config import env_str


_TOOL_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_INVALID_CHARS_RE = re.compile(r"[^a-zA-Z0-9_-]+")
DEFAULT_DISCOVER_TIMEOUT = 8.0
DEFAULT_CALL_TIMEOUT = 20.0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _is_test_mode() -> bool:
    return (os.environ.get("FLIGHTCLAW_TEST_MODE") or env_str("FLIGHTCLAW_TEST_MODE", "")).strip() == "1"


def _is_local_target(target: str) -> bool:
    try:
        host = (urllib.parse.urlparse(target).hostname or "").lower()
    except Exception:
        return False
    return host in ("127.0.0.1", "localhost", "::1")


def _server_allowed_in_current_mode(srv: dict, *, test_transport: Any = None) -> bool:
    if test_transport is not None:
        return True
    if not _is_test_mode():
        return True
    transport = (srv.get("transport") or "").strip().lower()
    target = (srv.get("target") or "").strip()
    if transport == "streamable_http" and _is_local_target(target):
        return True
    return False


# ---------- Sanitization & Masking ----------


def _slug_part(raw: str) -> str:
    cleaned = _INVALID_CHARS_RE.sub("_", str(raw or "").strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned or "x"


def sanitize_tool_name(server_name: str, tool_name: str) -> str:
    """Return a deterministic OpenAI-compatible name matching `^[a-zA-Z0-9_-]{1,64}$`."""
    srv = _slug_part(server_name)
    tl = _slug_part(tool_name)
    candidate = f"mcp_{srv}_{tl}"
    if len(candidate) <= 64 and _TOOL_NAME_RE.match(candidate):
        return candidate
    digest = hashlib.sha1(f"{server_name}:{tool_name}".encode("utf-8")).hexdigest()[:6]
    # Keep prefix + truncated body + _<6-char-hash> <= 64
    prefix = f"mcp_{srv[:20]}_"
    avail = max(1, 64 - len(prefix) - 7)
    truncated = f"{prefix}{tl[:avail]}_{digest}"
    truncated = re.sub(r"_+", "_", truncated)[:64]
    if not _TOOL_NAME_RE.match(truncated):
        truncated = f"mcp_{digest}"
    return truncated


def _parse_json_dict(raw: Any) -> dict[str, str]:
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items() if k is not None and v is not None}
    if isinstance(raw, str) and raw.strip():
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return {str(k): str(v) for k, v in obj.items() if k is not None and v is not None}
        except (ValueError, TypeError):
            pass
    return {}


def _parse_json_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x) for x in raw if x is not None]
    if isinstance(raw, str) and raw.strip():
        try:
            obj = json.loads(raw)
            if isinstance(obj, list):
                return [str(x) for x in obj if x is not None]
        except (ValueError, TypeError):
            pass
    return []


def mask_server_env(env_or_json: dict | str | None) -> dict[str, str]:
    """Mask all secret values in `env_json` / env dict for safe API/UI exposure."""
    parsed = _parse_json_dict(env_or_json)
    return {k: "***" for k in parsed}


def mask_server_record(server: dict) -> dict:
    """Return a copy of a server config with all env secret values masked."""
    masked_env = mask_server_env(server.get("env") if "env" in server else server.get("env_json"))
    out = dict(server)
    out["env"] = masked_env
    out["env_json"] = json.dumps(masked_env, ensure_ascii=False) if masked_env else None
    out["env_keys"] = sorted(masked_env.keys())
    return out


# ---------- Config Loading (DB + mcp_servers.json) ----------


def _mcp_config_path() -> str:
    explicit = env_str("FLIGHTCLAW_MCP_CONFIG", "").strip()
    if explicit:
        return explicit
    return os.path.join(database.DATA_DIR, "mcp_servers.json")


def _load_json_servers() -> dict[str, dict]:
    path = _mcp_config_path()
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError, TypeError):
        return {}

    out: dict[str, dict] = {}
    if isinstance(payload, dict) and isinstance(payload.get("mcpServers"), dict):
        items = payload["mcpServers"].items()
        for name, spec in items:
            if not isinstance(spec, dict):
                continue
            transport = (spec.get("transport") or ("streamable_http" if spec.get("url") else "stdio")).strip().lower()
            target = (spec.get("target") or spec.get("url") or spec.get("command") or "").strip()
            if not target:
                continue
            out[str(name)] = {
                "name": str(name),
                "transport": transport,
                "target": target,
                "args": _parse_json_list(spec.get("args")),
                "env": _parse_json_dict(spec.get("env")),
                "enabled": bool(spec.get("enabled", True)),
                "source": "json",
            }
    elif isinstance(payload, dict) and isinstance(payload.get("servers"), list):
        for spec in payload["servers"]:
            if not isinstance(spec, dict) or not spec.get("name") or not spec.get("target"):
                continue
            out[str(spec["name"])] = {
                "name": str(spec["name"]),
                "transport": str(spec.get("transport") or "stdio").strip().lower(),
                "target": str(spec["target"]).strip(),
                "args": _parse_json_list(spec.get("args")),
                "env": _parse_json_dict(spec.get("env")),
                "enabled": bool(spec.get("enabled", True)),
                "source": "json",
            }
    elif isinstance(payload, list):
        for spec in payload:
            if not isinstance(spec, dict) or not spec.get("name") or not spec.get("target"):
                continue
            out[str(spec["name"])] = {
                "name": str(spec["name"]),
                "transport": str(spec.get("transport") or "stdio").strip().lower(),
                "target": str(spec["target"]).strip(),
                "args": _parse_json_list(spec.get("args")),
                "env": _parse_json_dict(spec.get("env")),
                "enabled": bool(spec.get("enabled", True)),
                "source": "json",
            }
    return out


def _load_db_servers() -> dict[str, dict]:
    out: dict[str, dict] = {}
    try:
        with get_session() as session:
            rows = session.query(McpServer).order_by(McpServer.name.asc()).all()
            for row in rows:
                out[row.name] = {
                    "name": row.name,
                    "transport": (row.transport or "stdio").strip().lower(),
                    "target": (row.target or "").strip(),
                    "args": _parse_json_list(row.args_json),
                    "env": _parse_json_dict(row.env_json),
                    "enabled": bool(row.enabled),
                    "updated_at": row.updated_at.isoformat() if row.updated_at else None,
                    "source": "db",
                }
    except (SQLAlchemyError, Exception):
        return {}
    return out


def load_configured_servers(
    include_disabled: bool = False,
    *,
    test_transport: Any = None,
) -> list[dict]:
    """Load configured MCP servers from SQLite + optional mcp_servers.json.

    Under `FLIGHTCLAW_TEST_MODE=1`, skips external spawns/URLs unless `test_transport`
    is injected or the server is `streamable_http` pointing to `127.0.0.1` / `localhost`.
    """
    merged = _load_json_servers()
    merged.update(_load_db_servers())
    result: list[dict] = []
    for name in sorted(merged.keys()):
        srv = merged[name]
        if not include_disabled and not srv.get("enabled", True):
            continue
        if not _server_allowed_in_current_mode(srv, test_transport=test_transport):
            continue
        result.append(srv)
    return result


def list_servers_masked(include_disabled: bool = True) -> list[dict]:
    """Return all configured servers with env secrets masked (safe for REST API / UI)."""
    merged = _load_json_servers()
    merged.update(_load_db_servers())
    out = []
    for name in sorted(merged.keys()):
        srv = merged[name]
        if not include_disabled and not srv.get("enabled", True):
            continue
        out.append(mask_server_record(srv))
    return out


def upsert_server(
    name: str,
    transport: str,
    target: str,
    *,
    args: list[str] | None = None,
    env: dict[str, str] | None = None,
    enabled: bool = True,
) -> dict:
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("MCP server name 不可為空")
    trans = (transport or "stdio").strip().lower()
    if trans not in ("stdio", "streamable_http"):
        raise ValueError(f"不支援的 transport：{transport}（僅支援 stdio / streamable_http）")
    clean_target = (target or "").strip()
    if not clean_target:
        raise ValueError("target 不可為空")

    now = _utcnow()
    with get_session() as session:
        row = session.get(McpServer, clean_name)
        existing_env = _parse_json_dict(row.env_json) if row else {}
        if env is None:
            merged_env = existing_env
        else:
            merged_env = {}
            for k, v in env.items():
                if v == "***" and k in existing_env:
                    merged_env[k] = existing_env[k]
                elif v is not None:
                    merged_env[str(k)] = str(v)

        args_json = json.dumps(list(args or []), ensure_ascii=False)
        env_json = json.dumps(merged_env, ensure_ascii=False) if merged_env else None
        if row is None:
            row = McpServer(
                name=clean_name,
                transport=trans,
                target=clean_target,
                args_json=args_json,
                env_json=env_json,
                enabled=1 if enabled else 0,
                updated_at=now,
            )
            session.add(row)
        else:
            row.transport = trans
            row.target = clean_target
            row.args_json = args_json
            row.env_json = env_json
            row.enabled = 1 if enabled else 0
            row.updated_at = now
        session.commit()
        return mask_server_record({
            "name": row.name,
            "transport": row.transport,
            "target": row.target,
            "args": _parse_json_list(row.args_json),
            "env": _parse_json_dict(row.env_json),
            "enabled": bool(row.enabled),
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            "source": "db",
        })


def delete_server(name: str) -> bool:
    clean_name = (name or "").strip()
    if not clean_name:
        return False
    with get_session() as session:
        row = session.get(McpServer, clean_name)
        if row is None:
            return False
        session.delete(row)
        session.commit()
        return True


# ---------- Async MCP Session Transport ----------


def _run_coro(coro, timeout: float):
    """Run an async coroutine from sync code safely, even inside an active loop."""
    async def _bounded():
        return await asyncio.wait_for(coro, timeout=timeout)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_bounded())

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, _bounded()).result(timeout=timeout + 2.0)


@contextlib.asynccontextmanager
async def _open_mcp_session(
    server: dict,
    *,
    timeout: float,
    test_transport: Any = None,
):
    """Open an initialized MCP ClientSession (or injected test session/transport)."""
    if not _server_allowed_in_current_mode(server, test_transport=test_transport):
        raise RuntimeError("MCP server blocked in FLIGHTCLAW_TEST_MODE=1")

    if test_transport is not None:
        # Support:
        # 1. Callable(server) -> async context manager or session-like object
        # 2. Async context manager yielding (read, write, ...) or session-like object
        ctx_or_obj = test_transport(server) if callable(test_transport) else test_transport
        if hasattr(ctx_or_obj, "__aenter__"):
            async with ctx_or_obj as entered:
                if isinstance(entered, tuple) and len(entered) >= 2:
                    read_stream, write_stream = entered[0], entered[1]
                    async with ClientSession(
                        read_stream,
                        write_stream,
                        read_timeout_seconds=timedelta(seconds=timeout),
                    ) as session:
                        await session.initialize()
                        yield session
                else:
                    if hasattr(entered, "initialize"):
                        await entered.initialize()
                    yield entered
            return
        if hasattr(ctx_or_obj, "initialize"):
            await ctx_or_obj.initialize()
        yield ctx_or_obj
        return

    transport = (server.get("transport") or "stdio").strip().lower()
    target = (server.get("target") or "").strip()
    args = server.get("args") or []
    env = server.get("env") or {}

    if transport == "stdio":
        merged_env = os.environ.copy()
        merged_env.update({str(k): str(v) for k, v in env.items()})
        params = StdioServerParameters(
            command=target,
            args=list(args),
            env=merged_env,
        )
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(
                read_stream,
                write_stream,
                read_timeout_seconds=timedelta(seconds=timeout),
            ) as session:
                await session.initialize()
                yield session
        return

    if transport == "streamable_http":
        headers = {str(k): str(v) for k, v in env.items()} if env else None
        async with httpx.AsyncClient(headers=headers, timeout=timeout) as http_client:
            async with streamable_http_client(url=target, http_client=http_client) as (
                read_stream,
                write_stream,
                _get_session_id,
            ):
                async with ClientSession(
                    read_stream,
                    write_stream,
                    read_timeout_seconds=timedelta(seconds=timeout),
                ) as session:
                    await session.initialize()
                    yield session
        return

    raise ValueError(f"不支援的 MCP transport：{transport}")


def _normalize_parameters_schema(raw_schema: Any) -> dict:
    if isinstance(raw_schema, dict):
        schema = dict(raw_schema)
        if schema.get("type") is None:
            schema["type"] = "object"
        if schema.get("type") == "object" and "properties" not in schema:
            schema["properties"] = {}
        return schema
    return {"type": "object", "properties": {}}


def _extract_tool_output(result: Any) -> dict:
    if isinstance(result, dict):
        return result
    is_error = bool(getattr(result, "isError", False))
    structured = getattr(result, "structuredContent", None)
    contents = getattr(result, "content", None) or []
    texts: list[str] = []
    for item in contents:
        text = getattr(item, "text", None)
        if text is not None:
            texts.append(str(text))
        elif isinstance(item, dict) and item.get("text") is not None:
            texts.append(str(item["text"]))
        else:
            texts.append(str(item))
    joined = "\n".join(texts).strip()
    if is_error:
        return {"error": joined or "MCP tool returned an error"}
    if isinstance(structured, dict):
        out = dict(structured)
        if joined and "text" not in out:
            out["text"] = joined
        return out
    if joined:
        try:
            parsed = json.loads(joined)
            if isinstance(parsed, dict):
                return parsed
            return {"result": parsed}
        except (ValueError, TypeError):
            return {"text": joined}
    return {"ok": True}


# ---------- Public Discovery & Invocation ----------


async def _discover_tools_async(
    server: dict,
    *,
    timeout: float,
    test_transport: Any = None,
) -> list[dict]:
    async with _open_mcp_session(server, timeout=timeout, test_transport=test_transport) as session:
        resp = await session.list_tools()
        tools = getattr(resp, "tools", None) if resp is not None else []
        if tools is None and isinstance(resp, list):
            tools = resp
        discovered = []
        for tool in tools or []:
            if isinstance(tool, dict):
                t_name = str(tool.get("name") or "")
                t_desc = str(tool.get("description") or "")
                t_schema = tool.get("inputSchema") or tool.get("parameters")
            else:
                t_name = str(getattr(tool, "name", "") or "")
                t_desc = str(getattr(tool, "description", "") or "")
                t_schema = getattr(tool, "inputSchema", None)
            if not t_name:
                continue
            safe_name = sanitize_tool_name(server["name"], t_name)
            discovered.append({
                "server": server["name"],
                "remote_name": t_name,
                "name": safe_name,
                "schema": {
                    "type": "function",
                    "function": {
                        "name": safe_name,
                        "description": f"[MCP:{server['name']}] {t_desc}".strip(),
                        "parameters": _normalize_parameters_schema(t_schema),
                    },
                },
            })
        return discovered


def discover_tools(
    server: dict,
    *,
    timeout: float = DEFAULT_DISCOVER_TIMEOUT,
    test_transport: Any = None,
) -> list[dict]:
    """Discover tools from a single MCP server synchronously."""
    return _run_coro(
        _discover_tools_async(server, timeout=timeout, test_transport=test_transport),
        timeout=timeout,
    )


async def _call_tool_async(
    server: dict,
    remote_name: str,
    arguments: dict | None,
    *,
    timeout: float,
    test_transport: Any = None,
) -> dict:
    async with _open_mcp_session(server, timeout=timeout, test_transport=test_transport) as session:
        result = await session.call_tool(remote_name, arguments or {})
        return _extract_tool_output(result)


def call_tool(
    server: dict,
    remote_name: str,
    arguments: dict | None = None,
    *,
    timeout: float = DEFAULT_CALL_TIMEOUT,
    test_transport: Any = None,
) -> dict:
    """Invoke a remote MCP tool on `server`, returning a JSON-serializable dict."""
    try:
        return _run_coro(
            _call_tool_async(
                server,
                remote_name,
                arguments,
                timeout=timeout,
                test_transport=test_transport,
            ),
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001
        return {"error": f"MCP [{server.get('name')}/{remote_name}] 呼叫失敗：{exc}"}


def load_request_tools(
    *,
    timeout: float = DEFAULT_DISCOVER_TIMEOUT,
    call_timeout: float = DEFAULT_CALL_TIMEOUT,
    test_transport: Any = None,
    existing_names: set[str] | None = None,
    errors_out: dict[str, str] | None = None,
) -> tuple[list[dict], dict[str, Callable], dict[str, Callable[[dict], str]]]:
    """Discover enabled MCP tools per-request, isolating per-server errors.

    Returns `(schemas, impls, labels)` ready for per-request merging in `agent.py`.
    Never mutates global `TOOL_SCHEMAS`.
    """
    servers = load_configured_servers(include_disabled=False, test_transport=test_transport)
    if not servers:
        return [], {}, {}

    used_names = set(existing_names or ())
    schemas: list[dict] = []
    impls: dict[str, Callable] = {}
    labels: dict[str, Callable[[dict], str]] = {}

    for srv in servers:
        srv_name = srv["name"]
        try:
            tools = discover_tools(srv, timeout=timeout, test_transport=test_transport)
        except Exception as exc:  # noqa: BLE001 - isolate failing servers
            if errors_out is not None:
                errors_out[srv_name] = str(exc)
            continue

        for entry in tools:
            safe_name = entry["name"]
            if safe_name in used_names:
                # Deterministic disambiguation if two servers collide
                suffix = hashlib.sha1(f"{srv_name}:{entry['remote_name']}".encode("utf-8")).hexdigest()[:4]
                safe_name = sanitize_tool_name(srv_name, f"{entry['remote_name']}_{suffix}")
                if safe_name in used_names:
                    continue
                entry["schema"]["function"]["name"] = safe_name

            used_names.add(safe_name)
            schemas.append(entry["schema"])
            remote_name = entry["remote_name"]
            srv_snapshot = dict(srv)

            def _make_impl(s_cfg: dict, r_name: str):
                def _impl(**kwargs):
                    return call_tool(
                        s_cfg,
                        r_name,
                        kwargs,
                        timeout=call_timeout,
                        test_transport=test_transport,
                    )
                return _impl

            impls[safe_name] = _make_impl(srv_snapshot, remote_name)
            labels[safe_name] = (lambda _s=srv_name, _r=remote_name: lambda _a: f"🔌 {_s}:{_r}")()

    return schemas, impls, labels


def test_server_connection(
    name: str,
    *,
    timeout: float = DEFAULT_DISCOVER_TIMEOUT,
    test_transport: Any = None,
) -> dict:
    """Test connecting to a single configured MCP server by name."""
    merged = _load_json_servers()
    merged.update(_load_db_servers())
    srv = merged.get((name or "").strip())
    if not srv:
        return {"ok": False, "server": name, "error": f"找不到 MCP server：{name}"}
    try:
        tools = discover_tools(srv, timeout=timeout, test_transport=test_transport)
        return {
            "ok": True,
            "server": srv["name"],
            "transport": srv["transport"],
            "tool_count": len(tools),
            "tools": [
                {"name": t["name"], "remote_name": t["remote_name"]}
                for t in tools
            ],
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "server": srv["name"],
            "transport": srv["transport"],
            "error": str(exc),
        }
