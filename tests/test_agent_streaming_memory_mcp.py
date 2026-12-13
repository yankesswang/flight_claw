"""Tests for M2E: 3-Layer Memory (P0-10), MCP Client Bridge (P0-5),
SSE Streaming (P0-8), and Parallel Read-Only Tool Calls + Result Condensation (P1-4).
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT / "flightclaw", ROOT / "flightclaw" / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent  # noqa: E402
import database  # noqa: E402
import mcp_client  # noqa: E402
import memory  # noqa: E402
import tool_registry  # noqa: E402
import usage  # noqa: E402
from trip_models import TripMemory, TripRetrospective  # noqa: E402

from _dbfixture import TempDatabase  # noqa: E402


class _MockStreamingOpenAIServer:
    """Local HTTP OpenAI-compatible server supporting both text/event-stream and JSON."""

    def __init__(self, handler_fn):
        self.handler_fn = handler_fn
        self.requests: list[dict] = []
        self._server = None
        self._thread = None

    def start(self) -> str:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8")
                payload = json.loads(raw)
                parent.requests.append(payload)
                kind, status, body = parent.handler_fn(payload, len(parent.requests))
                if kind == "sse":
                    self.send_response(status)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    for chunk in body:
                        line = (
                            f"data: {chunk}\n\n"
                            if isinstance(chunk, str)
                            else f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
                        )
                        self.wfile.write(line.encode("utf-8"))
                        self.wfile.flush()
                else:
                    out = json.dumps(body, ensure_ascii=False).encode("utf-8")
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)

            def log_message(self, format, *args):  # noqa: A002
                pass

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        port = self._server.server_port
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return f"http://127.0.0.1:{port}/v1"

    def stop(self):
        if self._server:
            self._server.shutdown()
            self._server.server_close()


class _FakeMcpTool:
    def __init__(self, name: str, description: str, input_schema: dict):
        self.name = name
        self.description = description
        self.inputSchema = input_schema


class _FakeMcpToolsResp:
    def __init__(self, tools: list[_FakeMcpTool]):
        self.tools = tools


class _FakeMcpContent:
    def __init__(self, text: str):
        self.text = text


class _FakeMcpCallResult:
    def __init__(self, text: str, structured: dict | None = None, is_error: bool = False):
        self.content = [_FakeMcpContent(text)]
        self.structuredContent = structured
        self.isError = is_error


class MemoryLayerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-memory-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def tearDown(self):
        with database.get_session() as session:
            session.query(database.UserMemory).delete()
            session.query(TripMemory).delete()
            session.query(TripRetrospective).delete()
            session.commit()

    def test_empty_memory_injects_gracefully_without_error(self):
        self.assertEqual(memory.format_memory_context(trip_id="trip-none"), "")
        prompt = agent.build_system_prompt({"trip_id": "trip-none", "trip_name": "東京"})
        self.assertIn("FlightClaw", prompt)
        self.assertNotIn("user_memory", prompt)

    def test_three_layer_memory_crud_and_prompt_injection(self):
        # Layer 1: user_memory
        res1 = memory.manage_memory("set", scope="user", key="diet_avoid", value="不吃牛肉", category="diet")
        self.assertTrue(res1["ok"])
        # Layer 2: trip_memory
        res2 = memory.manage_memory("set", scope="trip", trip_id="trip_kyoto_1", key="excluded_areas", value=["嵐山"])
        self.assertTrue(res2["ok"])
        # Layer 3: trip_retrospectives
        now = datetime.now(timezone.utc)
        with database.get_session() as session:
            session.add(TripRetrospective(
                trip_id="trip_osaka_old",
                rating=5,
                pace_feedback="節奏剛剛好，早出晚歸剛好",
                notes="難波交通超方便",
                stats_json=json.dumps({"total_twd": 42500}),
                created_at=now,
                updated_at=now,
            ))
            session.commit()

        prompt = agent.build_system_prompt({"trip_id": "trip_kyoto_1", "trip_name": "京都賞楓"})
        self.assertIn("diet_avoid", prompt)
        self.assertIn("不吃牛肉", prompt)
        self.assertIn("excluded_areas", prompt)
        self.assertIn("嵐山", prompt)
        self.assertIn("trip_osaka_old", prompt)
        self.assertIn("NT$42,500", prompt)

        # List & delete
        listed = memory.manage_memory("list", scope="trip", trip_id="trip_kyoto_1")
        self.assertEqual(listed["count"], 1)
        deleted = memory.manage_memory("delete", scope="user", key="diet_avoid")
        self.assertTrue(deleted["deleted"])
        self.assertIsNone(memory.get_user_memory("diet_avoid"))

    def test_memory_tool_specs_does_not_mutate_global_registry(self):
        before = {t["function"]["name"] for t in agent.TOOL_SCHEMAS}
        self.assertEqual([s["schema"]["function"]["name"] for s in memory.TOOL_SPECS], ["manage_memory"])
        self.assertTrue(memory.TOOL_SPECS[0]["mutating"])
        after = {t["function"]["name"] for t in tool_registry.TOOL_SCHEMAS}
        self.assertEqual(before, after)


class McpClientBridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-mcp-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def tearDown(self):
        with database.get_session() as session:
            session.query(database.McpServer).delete()
            session.commit()
        os.environ.pop("FLIGHTCLAW_MCP_CONFIG", None)

    def test_sanitize_tool_name_and_mask_env(self):
        raw_name = mcp_client.sanitize_tool_name(
            "my.external/server!@#name_very_long",
            "search spaces/and:symbols+" + "x" * 60,
        )
        self.assertRegex(raw_name, r"^[a-zA-Z0-9_-]{1,64}$")
        self.assertTrue(raw_name.startswith("mcp_"))

        masked = mcp_client.mask_server_env('{"API_KEY":"secret-123","TOKEN":"abc"}')
        self.assertEqual(masked, {"API_KEY": "***", "TOKEN": "***"})

        srv = mcp_client.upsert_server(
            "tavily",
            "stdio",
            "npx",
            args=["-y", "@tavily/mcp"],
            env={"TAVILY_API_KEY": "tvly-top-secret"},
        )
        self.assertEqual(srv["env"], {"TAVILY_API_KEY": "***"})
        self.assertNotIn("tvly-top-secret", srv["env_json"] or "")

        all_masked = mcp_client.list_servers_masked()
        self.assertEqual(len(all_masked), 1)
        self.assertEqual(all_masked[0]["env"], {"TAVILY_API_KEY": "***"})

    def test_test_mode_skips_external_spawns_unless_test_transport_or_local(self):
        mcp_client.upsert_server("ext_stdio", "stdio", "/nonexistent/binary", enabled=True)
        mcp_client.upsert_server("ext_http", "streamable_http", "https://remote.example.com/mcp", enabled=True)
        mcp_client.upsert_server("local_http", "streamable_http", "http://127.0.0.1:8765/mcp", enabled=True)

        # In FLIGHTCLAW_TEST_MODE=1 with no test_transport, only loopback HTTP is allowed
        loaded = mcp_client.load_configured_servers()
        self.assertEqual([s["name"] for s in loaded], ["local_http"])

        # Also loads optional mcp_servers.json (DB overrides JSON by name)
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({
                "mcpServers": {
                    "json_local": {"url": "http://localhost:9123/mcp"},
                    "json_ext": {"command": "node", "args": ["srv.js"]},
                }
            }, tf)
            cfg_path = tf.name
        try:
            os.environ["FLIGHTCLAW_MCP_CONFIG"] = cfg_path
            loaded_with_json = mcp_client.load_configured_servers()
            names = {s["name"] for s in loaded_with_json}
            self.assertIn("json_local", names)
            self.assertNotIn("json_ext", names)
        finally:
            os.unlink(cfg_path)

    def test_per_server_error_isolation_and_per_request_agent_merge(self):
        mcp_client.upsert_server("broken_srv", "stdio", "broken_cmd", enabled=True)
        mcp_client.upsert_server("airbnb", "stdio", "fake_airbnb", enabled=True)

        call_log: list[tuple[str, dict]] = []

        class FakeSession:
            def __init__(self, srv):
                self.srv = srv

            async def initialize(self):
                if self.srv["name"] == "broken_srv":
                    raise TimeoutError("simulated server timeout")

            async def list_tools(self):
                return _FakeMcpToolsResp([
                    _FakeMcpTool(
                        "find_listings.v2",
                        "Search Airbnb listings",
                        {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
                    )
                ])

            async def call_tool(self, remote_name, arguments):
                call_log.append((remote_name, dict(arguments or {})))
                return _FakeMcpCallResult(
                    json.dumps({"listings": [{"name": "Kyoto Machiya", "price_twd": 4200}]})
                )

        # Verify server error isolation directly
        errors: dict[str, str] = {}
        schemas, impls, labels = mcp_client.load_request_tools(
            test_transport=lambda srv: FakeSession(srv),
            errors_out=errors,
        )
        self.assertIn("broken_srv", errors)
        self.assertEqual(len(schemas), 1)
        tool_name = schemas[0]["function"]["name"]
        self.assertEqual(tool_name, "mcp_airbnb_find_listings_v2")
        self.assertRegex(tool_name, r"^[a-zA-Z0-9_-]{1,64}$")

        # Now verify per-request merge inside agent.run_chat without mutating global TOOL_SCHEMAS
        orig_load = mcp_client.load_request_tools
        global_before = [t["function"]["name"] for t in agent.TOOL_SCHEMAS]

        def scripted_llm(payload, call_no):
            tool_names = [t["function"]["name"] for t in (payload.get("tools") or [])]
            assert tool_name in tool_names, "Per-request MCP tool must be passed to LLM"
            if call_no == 1:
                return "json", 200, {
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{
                                "id": "call_mcp_1",
                                "type": "function",
                                "function": {
                                    "name": tool_name,
                                    "arguments": json.dumps({"city": "Kyoto"}),
                                },
                            }],
                        }
                    }],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 20},
                }
            return "json", 200, {
                "choices": [{"message": {"role": "assistant", "content": "找到 Kyoto Machiya，每晚 NT$4,200。"}}],
                "usage": {"prompt_tokens": 60, "completion_tokens": 20},
            }

        stub = _MockStreamingOpenAIServer(scripted_llm)
        base_url = stub.start()
        try:
            mcp_client.load_request_tools = lambda **kw: orig_load(
                test_transport=lambda srv: FakeSession(srv), **kw
            )
            database.set_setting("chat_base_url", base_url)
            database.set_setting("chat_api_key", "sk-mcp-test")
            res = agent.run_chat("幫我用 Airbnb 找京都住宿", [], {})
            self.assertIn("Kyoto Machiya", res["reply"])
            self.assertEqual(call_log, [("find_listings.v2", {"city": "Kyoto"})])
            self.assertEqual(res["actions"][0]["tool"], tool_name)
            self.assertTrue(res["actions"][0]["ok"])
        finally:
            mcp_client.load_request_tools = orig_load
            stub.stop()
            database.set_setting("chat_base_url", None)
            database.set_setting("chat_api_key", None)

        global_after = [t["function"]["name"] for t in agent.TOOL_SCHEMAS]
        self.assertEqual(global_before, global_after)
        self.assertNotIn(tool_name, global_after)


class StreamingAndParallelAgentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = TempDatabase("flightclaw-stream-parallel-")
        cls.db.start()

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()

    def tearDown(self):
        database.set_setting("chat_base_url", None)
        database.set_setting("chat_api_key", None)
        database.set_setting("chat_provider", None)
        with database.get_session() as session:
            session.query(usage.ApiUsage).delete()
            session.commit()

    def test_summarize_tool_result_preserves_valid_json_counts_and_refs(self):
        big = {
            "ok": True,
            "warning": "部分航班為紅眼時段",
            "advice": "BUY_NOW",
            "_refs": [{"title": "JR East", "url": "https://www.jreast.co.jp/"}],
            "flights": [
                {
                    "airline": f"航空 {i}",
                    "price_twd": 5000 + i * 100,
                    "description": "詳細說明文字 " * 80,
                }
                for i in range(40)
            ],
        }
        condensed_str = agent._summarize_tool_result(big, max_chars=2000)
        self.assertLessEqual(len(condensed_str), 2000)
        parsed = json.loads(condensed_str)  # must be valid JSON!
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["warning"], "部分航班為紅眼時段")
        self.assertEqual(parsed["advice"], "BUY_NOW")
        self.assertEqual(parsed["_counts"]["flights"], 40)
        self.assertGreaterEqual(len(parsed["flights"]), 1)
        self.assertEqual(parsed["_refs"][0]["url"], "https://www.jreast.co.jp/")

    def test_parallel_readonly_execution_context_order_and_sequential_mutating_mcp(self):
        exec_log: list[tuple[str, int, str]] = []
        lock = threading.Lock()
        barrier = threading.Barrier(2, timeout=2.0)

        def read_alpha(q: str = ""):
            # Two read-only tools MUST run concurrently to pass this Barrier(2) without timing out!
            barrier.wait()
            with database.get_session() as session:
                session.query(database.AppSetting).count()
            with lock:
                exec_log.append(("read_alpha", threading.get_ident(), usage.current_actor()))
            return {"tool": "read_alpha", "q": q, "_refs": [{"label": "Ref A", "url": "https://a.example"}]}

        def read_beta(q: str = ""):
            barrier.wait()
            with database.get_session() as session:
                session.query(database.AppSetting).count()
            with lock:
                exec_log.append(("read_beta", threading.get_ident(), usage.current_actor()))
            return {"tool": "read_beta", "q": q}

        mutating_active = {"flag": False}

        def mut_write(val: str = ""):
            # Must NOT overlap with read_alpha / read_beta or mcp_tool
            assert not mutating_active["flag"]
            mutating_active["flag"] = True
            time.sleep(0.02)
            with lock:
                exec_log.append(("mut_write", threading.get_ident(), usage.current_actor()))
            mutating_active["flag"] = False
            return {"tool": "mut_write", "saved": val}

        def mcp_remote(q: str = ""):
            assert not mutating_active["flag"]
            with lock:
                exec_log.append(("mcp_ext_lookup", threading.get_ident(), usage.current_actor()))
            return {"tool": "mcp_ext_lookup", "q": q}

        extra_tools = [
            {
                "schema": {
                    "type": "function",
                    "function": {"name": "read_alpha", "description": "R1", "parameters": {"type": "object", "properties": {"q": {"type": "string"}}}},
                },
                "impl": read_alpha,
                "label": lambda a: f"R1 {a.get('q', '')}",
                "mutating": False,
            },
            {
                "schema": {
                    "type": "function",
                    "function": {"name": "read_beta", "description": "R2", "parameters": {"type": "object", "properties": {"q": {"type": "string"}}}},
                },
                "impl": read_beta,
                "label": lambda a: f"R2 {a.get('q', '')}",
                "mutating": False,
            },
            {
                "schema": {
                    "type": "function",
                    "function": {"name": "mut_write", "description": "W1", "parameters": {"type": "object", "properties": {"val": {"type": "string"}}}},
                },
                "impl": mut_write,
                "label": lambda a: "W1",
                "mutating": True,
            },
            {
                "schema": {
                    "type": "function",
                    "function": {"name": "mcp_ext_lookup", "description": "MCP", "parameters": {"type": "object", "properties": {"q": {"type": "string"}}}},
                },
                "impl": mcp_remote,
                "label": lambda a: "MCP",
                "mutating": False,
            },
        ]

        seen_tool_msgs: list[dict] = []

        def llm_handler(payload, call_no):
            if call_no == 1:
                return "json", 200, {
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {"id": "c1", "type": "function", "function": {"name": "read_alpha", "arguments": '{"q":"1"}'}},
                                {"id": "c2", "type": "function", "function": {"name": "read_beta", "arguments": '{"q":"2"}'}},
                                {"id": "c3", "type": "function", "function": {"name": "mut_write", "arguments": '{"val":"ok"}'}},
                                {"id": "c4", "type": "function", "function": {"name": "mcp_ext_lookup", "arguments": '{"q":"3"}'}},
                            ],
                        }
                    }],
                    "usage": {"prompt_tokens": 30, "completion_tokens": 20},
                }
            seen_tool_msgs.extend([m for m in payload["messages"] if m.get("role") == "tool"])
            return "json", 200, {
                "choices": [{"message": {"role": "assistant", "content": "全部完成。"}}],
                "usage": {"prompt_tokens": 40, "completion_tokens": 10},
            }

        stub = _MockStreamingOpenAIServer(llm_handler)
        base_url = stub.start()
        try:
            database.set_setting("chat_base_url", base_url)
            database.set_setting("chat_api_key", "sk-parallel")
            with usage.attribute("chat", "sess-parallel"):
                res = agent.run_chat("測試平行工具", [], {}, extra_tools=extra_tools, include_mcp=False)
        finally:
            stub.stop()

        self.assertEqual(res["reply"], "全部完成。")
        self.assertTrue(res["mutated"])
        # Exact original order preserved in actions & role="tool" messages
        self.assertEqual([a["tool"] for a in res["actions"]], ["read_alpha", "read_beta", "mut_write", "mcp_ext_lookup"])
        self.assertEqual([m["tool_call_id"] for m in seen_tool_msgs], ["c1", "c2", "c3", "c4"])

        # Two read-only tools ran on two distinct worker threads and inherited usage.current_actor() == "chat"
        ro_threads = {tid for name, tid, _ in exec_log if name in ("read_alpha", "read_beta")}
        self.assertEqual(len(ro_threads), 2)
        for _name, _tid, actor in exec_log:
            self.assertEqual(actor, "chat")

        # Mutating & mcp_* ran strictly after both read-only tools completed
        names_order = [n for n, _tid, _actor in exec_log]
        self.assertEqual(set(names_order[:2]), {"read_alpha", "read_beta"})
        self.assertEqual(names_order[2:], ["mut_write", "mcp_ext_lookup"])

    def test_stream_chat_sse_events_and_error_handling(self):
        def sse_handler(payload, call_no):
            if call_no == 1:
                return "sse", 200, [
                    {
                        "choices": [{
                            "delta": {
                                "tool_calls": [{
                                    "index": 0,
                                    "id": "call_s1",
                                    "type": "function",
                                    "function": {"name": "ping_tool", "arguments": '{"msg":'},
                                }]
                            }
                        }]
                    },
                    {
                        "choices": [{
                            "delta": {
                                "tool_calls": [{
                                    "index": 0,
                                    "function": {"arguments": '"hello"}'},
                                }]
                            }
                        }]
                    },
                    "[DONE]",
                ]
            return "sse", 200, [
                {"choices": [{"delta": {"content": "台北飛東京"}}]},
                {"choices": [{"delta": {"content": "約 **NT$5,200**。"}}], "usage": {"prompt_tokens": 55, "completion_tokens": 18}},
                "[DONE]",
            ]

        extra = [{
            "schema": {
                "type": "function",
                "function": {"name": "ping_tool", "description": "Ping", "parameters": {"type": "object", "properties": {"msg": {"type": "string"}}}},
            },
            "impl": lambda msg="": {"pong": msg, "_refs": [{"title": "官方公告", "url": "https://www.jreast.co.jp/", "source": "jreast.co.jp", "published_at": "2026-12-01"}]},
            "label": lambda a: f"Ping {a.get('msg', '')}",
            "mutating": False,
        }]

        stub = _MockStreamingOpenAIServer(sse_handler)
        base_url = stub.start()
        try:
            database.set_setting("chat_base_url", base_url)
            database.set_setting("chat_api_key", "sk-stream")
            events = list(agent.stream_chat(
                [{"role": "user", "content": "查東京機票"}],
                tool_impls={},
                extra_tools=extra,
                include_mcp=False,
            ))
        finally:
            stub.stop()

        ev_names = [e["event"] for e in events]
        self.assertIn("status", ev_names)
        self.assertIn("tool_done", ev_names)
        self.assertIn("delta", ev_names)
        self.assertEqual(ev_names[-1], "done")

        deltas = "".join(e["data"]["text"] for e in events if e["event"] == "delta")
        self.assertEqual(deltas, "台北飛東京約 **NT$5,200**。")

        tool_done = [e["data"] for e in events if e["event"] == "tool_done"]
        self.assertEqual(len(tool_done), 1)
        self.assertEqual(tool_done[0]["tool"], "ping_tool")
        self.assertTrue(tool_done[0]["ok"])
        self.assertEqual(tool_done[0]["refs"][0]["source"], "jreast.co.jp")

        done_data = events[-1]["data"]
        self.assertEqual(done_data["reply"], "台北飛東京約 **NT$5,200**。")
        self.assertFalse(done_data["mutated"])
        self.assertEqual(done_data["usage"]["input_tokens"], 55)

        # Provider unready emits error event cleanly
        database.set_setting("chat_base_url", None)
        database.set_setting("chat_api_key", None)
        err_events = list(agent.stream_chat("hi", [], {}, include_mcp=False))
        self.assertEqual(len(err_events), 1)
        self.assertEqual(err_events[0]["event"], "error")
        self.assertTrue(err_events[0]["data"]["message"])


if __name__ == "__main__":
    unittest.main()
