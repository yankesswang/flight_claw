"""End-to-end verification of the FlightClaw Omni-Agent Chatbot pipeline.

Exercises the full stack:
  POST /api/chat -> context injection -> _chat_completion (real HTTP to local stub)
  -> function-calling loop -> _AGENT_TOOL_IMPLS -> SQLite DB -> REST readback.
"""

from __future__ import annotations

import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from fastapi.testclient import TestClient

from tests._dbfixture import TempDatabase


class _MockOpenAIServer:
    """Minimal OpenAI-compatible /v1/chat/completions HTTP server for E2E testing."""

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
                status, body = parent.handler_fn(payload, len(parent.requests))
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


class ChatbotPipelineE2ETests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(prefix="flightclaw-chat-e2e-")
        self.db.start()
        import api
        import agent
        import database

        self.api = api
        self.agent = agent
        self.database = database
        self.client = TestClient(api.app)
        self._orig_fx_rates = None
        import fx_track
        self._fx_track = fx_track
        self._orig_fx_rates = fx_track.fx.rates
        fx_track.fx.rates = lambda: {"JPY": 0.21, "TWD": 1.0, "USD": 32.0}

    def tearDown(self):
        if self._orig_fx_rates is not None:
            self._fx_track.fx.rates = self._orig_fx_rates
        self.db.stop()

    def test_all_tool_schemas_implementations_and_labels_align(self):
        schema_names = {t["function"]["name"] for t in self.agent.TOOL_SCHEMAS}
        impl_names = set(self.api._AGENT_TOOL_IMPLS.keys())
        label_names = set(self.agent._ACTION_LABELS.keys())
        self.assertEqual(schema_names, impl_names)
        self.assertEqual(schema_names, label_names)
        self.assertEqual(len(schema_names), 56)
        wave2_expected = {
            "anchor_flex_scan", "search_travel_web", "revert_itinerary_version",
            "optimise_itinerary_day", "regenerate_itinerary_day", "add_custom_itinerary_item",
            "manage_trip_expense", "manage_trip_stay", "manage_trip_reservation",
            "manage_memory", "manage_shopping", "compare_transit_passes",
            "extract_places_from_source", "parse_travel_intake", "get_flight_status",
            "get_guardian_suggestions", "create_trip_share", "generate_trip_retrospective",
            "research_travel_spots",
        }
        self.assertTrue(wave2_expected.issubset(schema_names))

    def test_custom_base_url_allows_non_sk_key(self):
        res = self.client.put("/api/chat/settings", json={
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
            "api_key": "AIzaSyCustomCompatibleKey",
            "model": "gemini-2.5-flash",
        })
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertTrue(data["api_key_set"])
        self.assertEqual(data["model"], "gemini-2.5-flash")

    def test_quota_exhausted_fails_fast_with_friendly_message(self):
        def quota_handler(payload, count):
            return 429, {
                "error": {
                    "message": "You have no credits remaining.",
                    "type": "insufficient_quota",
                    "code": "credit_balance_exhausted",
                }
            }

        stub = _MockOpenAIServer(quota_handler)
        base_url = stub.start()
        try:
            self.database.set_setting("chat_base_url", base_url)
            self.database.set_setting("chat_api_key", "sk-test-quota")
            t0 = time.monotonic()
            res = self.client.post("/api/chat", json={"message": "這週有什麼便宜機票？"})
            elapsed = time.monotonic() - t0
            self.assertEqual(res.status_code, 502)
            self.assertLess(elapsed, 2.0, "Quota exhausted should fail fast without sleeping")
            self.assertEqual(len(stub.requests), 1, "Should not retry credit_balance_exhausted")
            self.assertIn("額度已用完", res.json()["detail"])
        finally:
            stub.stop()

    def test_full_voice_to_trip_lifecycle_end_to_end(self):
        """Simulates a user doing the entire journey via chat:
        1. Check deals & FX conversion
        2. Create a booked Osaka trip
        3. With active trip context, add stay + reservation + JPY expense + checklist item + check it off
        4. Query trip overview & budget
        Also verifies hallucinated extra kwargs are safely filtered.
        """
        created_trip_id = {"val": None}

        def llm_script(payload, call_no):
            msgs = payload["messages"]
            last = msgs[-1]
            # Turn 1: deals + convert_currency
            if call_no == 1:
                return 200, {
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_deals",
                                    "type": "function",
                                    "function": {
                                        "name": "get_deal_opportunities",
                                        "arguments": json.dumps({
                                            "country": "日本",
                                            "hallucinated_param": "ignore_me",
                                        }),
                                    },
                                },
                                {
                                    "id": "call_fx",
                                    "type": "function",
                                    "function": {
                                        "name": "convert_currency",
                                        "arguments": json.dumps({"amount": 100000, "base": "JPY", "quote": "TWD"}),
                                    },
                                },
                            ],
                        }
                    }],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 40},
                }
            if call_no == 2:
                return 200, {
                    "choices": [{"message": {"role": "assistant", "content": "十萬日幣約 **NT$21,000**。"}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 20},
                }

            # Turn 2: create_trip
            if call_no == 3:
                return 200, {
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{
                                "id": "call_create",
                                "type": "function",
                                "function": {
                                    "name": "create_trip",
                                    "arguments": json.dumps({
                                        "destination": "KIX",
                                        "depart_date": "2027-05-10",
                                        "return_date": "2027-05-14",
                                        "name": "大阪五日美食",
                                        "adults": 2,
                                        "rooms": 1,
                                        "status": "booked",
                                        "booked_flight_twd": 16800,
                                        "airline": "樂桃航空",
                                        "pnr": "ABC123",
                                    }),
                                },
                            }],
                        }
                    }],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 45},
                }
            if call_no == 4:
                tool_res = json.loads(last["content"])
                created_trip_id["val"] = tool_res["trip_id"]
                return 200, {
                    "choices": [{"message": {"role": "assistant", "content": f"已建立「大阪五日美食」旅程（ID: {tool_res['trip_id']}）。"}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 25},
                }

            # Turn 3: context-aware multi-mutation (stay + reservation + JPY expense + checklist add)
            if call_no == 5:
                sys_prompt = msgs[0]["content"]
                assert created_trip_id["val"] in sys_prompt, "Active trip_id must be injected into system prompt"
                tid = created_trip_id["val"]
                return 200, {
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_stay",
                                    "type": "function",
                                    "function": {
                                        "name": "add_trip_stay",
                                        "arguments": json.dumps({
                                            "trip_id": tid,
                                            "name": "難波十字飯店",
                                            "checkin_date": "2027-05-10",
                                            "checkout_date": "2027-05-14",
                                            "price_twd": 14000,
                                            "free_cancel_until": "2027-05-05",
                                            "platform": "Booking.com",
                                        }),
                                    },
                                },
                                {
                                    "id": "call_res",
                                    "type": "function",
                                    "function": {
                                        "name": "add_trip_reservation",
                                        "arguments": json.dumps({
                                            "trip_id": tid,
                                            "title": "敘敘苑燒肉晚餐",
                                            "kind": "restaurant",
                                            "start_at": "2027-05-11T18:30",
                                        }),
                                    },
                                },
                                {
                                    "id": "call_exp",
                                    "type": "function",
                                    "function": {
                                        "name": "add_trip_expense",
                                        "arguments": json.dumps({
                                            "trip_id": tid,
                                            "title": "一蘭拉麵",
                                            "amount": 2400,
                                            "currency": "JPY",
                                            "category": "food",
                                        }),
                                    },
                                },
                                {
                                    "id": "call_chk",
                                    "type": "function",
                                    "function": {
                                        "name": "manage_trip_checklist",
                                        "arguments": json.dumps({
                                            "trip_id": tid,
                                            "action": "add",
                                            "label": "買日本 eSIM",
                                        }),
                                    },
                                },
                            ],
                        }
                    }],
                    "usage": {"prompt_tokens": 160, "completion_tokens": 90},
                }
            if call_no == 6:
                return 200, {
                    "choices": [{"message": {"role": "assistant", "content": "已登記飯店、燒肉訂位、拉麵記帳與 eSIM 待辦。"}}],
                    "usage": {"prompt_tokens": 180, "completion_tokens": 25},
                }

            # Turn 4: check off eSIM + read overview + budget
            if call_no == 7:
                tid = created_trip_id["val"]
                return 200, {
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_chk_done",
                                    "type": "function",
                                    "function": {
                                        "name": "manage_trip_checklist",
                                        "arguments": json.dumps({
                                            "trip_id": tid,
                                            "action": "check",
                                            "label": "eSIM",
                                        }),
                                    },
                                },
                                {
                                    "id": "call_ov",
                                    "type": "function",
                                    "function": {
                                        "name": "get_trip_overview",
                                        "arguments": json.dumps({"trip_id": tid}),
                                    },
                                },
                                {
                                    "id": "call_bg",
                                    "type": "function",
                                    "function": {
                                        "name": "get_trip_budget",
                                        "arguments": json.dumps({"trip_id": tid}),
                                    },
                                },
                            ],
                        }
                    }],
                    "usage": {"prompt_tokens": 140, "completion_tokens": 60},
                }
            return 200, {
                "choices": [{"message": {"role": "assistant", "content": "已勾選 eSIM，4 晚住宿齊全。"}}],
                "usage": {"prompt_tokens": 180, "completion_tokens": 25},
            }

        stub = _MockOpenAIServer(llm_script)
        base_url = stub.start()
        try:
            self.database.set_setting("chat_base_url", base_url)
            self.database.set_setting("chat_api_key", "sk-test-e2e")

            # Turn 1: Deals + FX (with hallucinated kwarg stripped safely)
            r1 = self.client.post("/api/chat", json={"message": "十萬日幣多少台幣？日本有什麼便宜？"})
            self.assertEqual(r1.status_code, 200, r1.text)
            d1 = r1.json()
            self.assertFalse(d1["mutated"])
            self.assertTrue(all(a["ok"] for a in d1["actions"]), d1["actions"])

            # Turn 2: Create trip
            r2 = self.client.post("/api/chat", json={"message": "幫我建大阪五日美食旅程"})
            self.assertEqual(r2.status_code, 200, r2.text)
            d2 = r2.json()
            self.assertTrue(d2["mutated"])
            tid = d2["navigate_trip_id"]
            self.assertTrue(tid)

            # Turn 3: Context-aware stay + reservation + JPY expense + checklist
            ctx = {"trip_id": tid, "trip_name": "大阪五日美食", "view": "overview", "tab": "trips"}
            r3 = self.client.post("/api/chat", json={"message": "幫我登記飯店、餐廳、拉麵跟 eSIM", "context": ctx})
            self.assertEqual(r3.status_code, 200, r3.text)
            d3 = r3.json()
            self.assertTrue(d3["mutated"])
            self.assertTrue(all(a["ok"] for a in d3["actions"]), d3["actions"])

            # Turn 4: Check off checklist by keyword + overview + budget
            r4 = self.client.post("/api/chat", json={"message": "eSIM 買好了幫我打勾，看現況", "context": ctx})
            self.assertEqual(r4.status_code, 200, r4.text)
            d4 = r4.json()
            self.assertTrue(d4["mutated"])
            self.assertTrue(all(a["ok"] for a in d4["actions"]), d4["actions"])

            # Verify persisted state in REST API
            trip_res = self.client.get(f"/api/trips/{tid}")
            self.assertEqual(trip_res.status_code, 200)
            td = trip_res.json()
            self.assertEqual(td["trip"]["status"], "booked")
            self.assertEqual(td["trip"]["pnr"], "ABC123")
            self.assertEqual(td["stay_coverage"]["covered"], 4)
            self.assertEqual(len(td["stays"]), 1)
            self.assertEqual(len(td["reservations"]), 1)
            self.assertGreater(td["ledger"]["total_twd"], 0)
            esim_items = [c for c in td["checklist"] if "eSIM" in c["label"]]
            self.assertEqual(len(esim_items), 1)
            self.assertTrue(esim_items[0]["done"])

            # Verify history persisted
            hist_res = self.client.get("/api/chat/history?limit=20")
            self.assertEqual(hist_res.status_code, 200)
            self.assertEqual(len(hist_res.json()), 8)
        finally:
            stub.stop()

    def test_local_llm_no_api_key_and_json_tool_fallback(self):
        """Local Ollama/LM Studio requires no API key and falls back to JSON tool protocol
        when the local model returns 400 for native OpenAI `tools`."""
        def local_handler(payload, count):
            if "tools" in payload:
                return 400, {"error": {"message": "registry.ollama.ai/library/gemma3 does not support tools"}}
            if count == 2:
                return 200, {
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": '```json\n{"tool_calls": [{"name": "convert_currency", "arguments": {"amount": 50000, "base": "JPY", "quote": "TWD"}}]}\n```',
                        }
                    }],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 25},
                }
            return 200, {
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": '{"reply": "五萬日幣約 **NT$10,500**。"}',
                    }
                }],
                "usage": {"prompt_tokens": 60, "completion_tokens": 20},
            }

        stub = _MockOpenAIServer(local_handler)
        base_url = stub.start()
        try:
            res_set = self.client.put("/api/chat/settings", json={
                "provider": "local",
                "base_url": base_url,
                "model": "gemma3:12b",
                "api_key": "",
            })
            self.assertEqual(res_set.status_code, 200, res_set.text)
            cfg = res_set.json()
            self.assertEqual(cfg["provider"], "local")
            self.assertTrue(cfg["ready"])

            res = self.client.post("/api/chat", json={"message": "五萬日幣多少台幣？"})
            self.assertEqual(res.status_code, 200, res.text)
            data = res.json()
            self.assertEqual(data["provider"], "local")
            self.assertIn("NT$10,500", data["reply"])
            self.assertTrue(any(a["tool"] == "convert_currency" and a["ok"] for a in data["actions"]))
        finally:
            stub.stop()

    def test_cli_provider_settings_and_complete_json(self):
        """Switching to claude_cli / codex_cli works cleanly and complete_json dispatches to it."""
        orig_claude = self.agent._claude_cli_text
        orig_find = self.agent.find_cli
        try:
            self.agent.find_cli = lambda name: f"/usr/local/bin/{name}"
            self.agent._claude_cli_text = lambda sys_p, usr_p: (
                '```json\n{"districts": ["東山", "嵐山"], "excursions": ["奈良"]}\n```',
                {"prompt_tokens": 10, "completion_tokens": 12},
            )
            res = self.client.put("/api/chat/settings", json={"provider": "claude_cli", "model": ""})
            self.assertEqual(res.status_code, 200, res.text)
            cfg = res.json()
            self.assertEqual(cfg["provider"], "claude_cli")
            self.assertTrue(cfg["ready"])
            self.assertEqual(cfg["display_model"], "claude -p")

            out = self.agent.complete_json("sys", "usr", operation="test.json")
            self.assertEqual(out["districts"], ["東山", "嵐山"])
        finally:
            self.agent._claude_cli_text = orig_claude
            self.agent.find_cli = orig_find

    def test_chat_stream_sse_and_pre_stream_validation(self):
        # 1. Pre-stream 400 on empty message
        r_empty = self.client.post("/api/chat/stream", json={"message": "   "})
        self.assertEqual(r_empty.status_code, 400)

        # 2. Pre-stream 429 when hourly quota exhausted
        import os
        prev_limit = os.environ.get("FLIGHTCLAW_CHAT_HOURLY_LIMIT")
        os.environ["FLIGHTCLAW_CHAT_HOURLY_LIMIT"] = "0"
        try:
            r_limit = self.client.post("/api/chat/stream", json={"message": "hello"})
            self.assertEqual(r_limit.status_code, 429)
        finally:
            if prev_limit is None:
                os.environ.pop("FLIGHTCLAW_CHAT_HOURLY_LIMIT", None)
            else:
                os.environ["FLIGHTCLAW_CHAT_HOURLY_LIMIT"] = prev_limit

        # 3. Provider unready emits `error` event and persists NO ChatMessage rows
        self.database.set_setting("chat_provider", "openai")
        self.database.set_setting("chat_base_url", "https://api.openai.com/v1")
        self.database.set_setting("chat_api_key", "")
        with self.client.stream("POST", "/api/chat/stream", json={"message": "hi"}) as resp:
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.headers.get("cache-control"), "no-cache")
            self.assertEqual(resp.headers.get("x-accel-buffering"), "no")
            err_body = "".join(resp.iter_text())
        self.assertIn("event: error", err_body)
        self.assertEqual(self.client.get("/api/chat/history").json(), [])

        # 4. Full SSE stream with tool call + delta + done persists ChatMessage rows
        def sse_script(payload, call_no):
            if call_no == 1:
                return 200, {
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{
                                "id": "call_fx_sse",
                                "type": "function",
                                "function": {
                                    "name": "convert_currency",
                                    "arguments": json.dumps({"amount": 10000, "base": "JPY", "quote": "TWD"}),
                                },
                            }],
                        }
                    }],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 10},
                }
            return 200, {
                "choices": [{"message": {"role": "assistant", "content": "一萬日幣約 NT$2,100。"}}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 12},
            }

        stub = _MockOpenAIServer(sse_script)
        base_url = stub.start()
        try:
            self.database.set_setting("chat_base_url", base_url)
            self.database.set_setting("chat_api_key", "sk-sse-test")
            with self.client.stream("POST", "/api/chat/stream", json={"message": "一萬日幣多少台幣"}) as resp:
                self.assertEqual(resp.status_code, 200)
                self.assertIn("text/event-stream", resp.headers.get("content-type", ""))
                self.assertEqual(resp.headers.get("cache-control"), "no-cache")
                self.assertEqual(resp.headers.get("x-accel-buffering"), "no")
                raw = "".join(resp.iter_text())
        finally:
            stub.stop()

        events = []
        for frame in raw.strip().split("\n\n"):
            ev_name = None
            data_line = None
            for line in frame.splitlines():
                if line.startswith("event:"):
                    ev_name = line[6:].strip()
                elif line.startswith("data:"):
                    data_line = line[5:].strip()
            if ev_name and data_line:
                events.append((ev_name, json.loads(data_line)))

        ev_names = [name for name, _ in events]
        self.assertIn("status", ev_names)
        self.assertIn("tool_done", ev_names)
        self.assertIn("delta", ev_names)
        self.assertEqual(ev_names[-1], "done")
        done_payload = events[-1][1]
        self.assertIn("NT$2,100", done_payload["reply"])
        self.assertEqual(done_payload["actions"][0]["tool"], "convert_currency")
        self.assertTrue(done_payload["session_id"])

        history = self.client.get("/api/chat/history").json()
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0]["content"], "一萬日幣多少台幣")
        self.assertIn("NT$2,100", history[1]["content"])

    def test_memory_and_mcp_servers_rest_endpoints(self):
        # 1. 3-Layer Memory REST CRUD
        r_u = self.client.put("/api/memory", json={
            "scope": "user", "key": "diet_avoid", "value": "不吃牛肉", "category": "diet",
        })
        self.assertEqual(r_u.status_code, 200, r_u.text)
        r_t = self.client.put("/api/memory", json={
            "scope": "trip", "trip_id": "trip-hub-1", "key": "excluded_areas", "value": ["新宿"],
        })
        self.assertEqual(r_t.status_code, 200, r_t.text)

        bundle = self.client.get("/api/memory?trip_id=trip-hub-1").json()
        self.assertEqual(bundle["user"][0]["key"], "diet_avoid")
        self.assertEqual(bundle["trip"][0]["value"], ["新宿"])

        del_u = self.client.delete("/api/memory/user/diet_avoid").json()
        self.assertTrue(del_u["deleted"])
        del_t = self.client.delete("/api/memory/trip/excluded_areas?trip_id=trip-hub-1").json()
        self.assertTrue(del_t["deleted"])

        # 2. MCP Servers REST CRUD + env masking
        put_mcp = self.client.put("/api/mcp-servers/tavily", json={
            "transport": "streamable_http",
            "target": "http://127.0.0.1:9999/mcp",
            "env": {"TAVILY_API_KEY": "tvly-super-secret"},
            "enabled": True,
        })
        self.assertEqual(put_mcp.status_code, 200, put_mcp.text)
        self.assertEqual(put_mcp.json()["server"]["env"], {"TAVILY_API_KEY": "***"})

        listed = self.client.get("/api/mcp-servers").json()
        self.assertEqual(len(listed["servers"]), 1)
        srv = listed["servers"][0]
        self.assertEqual(srv["env"], {"TAVILY_API_KEY": "***"})
        self.assertNotIn("tvly-super-secret", json.dumps(listed))

        # Test connection returns structured failure without crashing when server offline
        test_res = self.client.post("/api/mcp-servers/tavily/test")
        self.assertEqual(test_res.status_code, 200)
        self.assertFalse(test_res.json()["ok"])

        del_mcp = self.client.delete("/api/mcp-servers/tavily")
        self.assertEqual(del_mcp.status_code, 200)
        self.assertEqual(self.client.get("/api/mcp-servers").json()["servers"], [])


if __name__ == "__main__":
    unittest.main()
