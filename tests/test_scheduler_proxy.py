"""Unit tests for P0-P3 priority scheduling and strict sampling parameter passthrough."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from swapbay.config import config_from_dict
from swapbay.scheduler import PriorityLeaseScheduler, execute_proxied_chat
from swapbay.switcher import MutexLaneSwitcher


class TestSchedulerAndPassthrough(unittest.TestCase):
    def test_hook_shield_reroutes_classifier_to_protected_lane(self) -> None:
        cfg = config_from_dict(
            {
                "gateway": {"port": 4375, "hook_shield_enabled": True},
                "protected_lanes": [
                    {"id": "voice-fast", "label": "Voice", "engine": "lmstudio", "model_id": "fast-chat-model", "port": 1234},
                ],
                "mutex_lanes": [
                    {"id": "fast-mlx", "label": "Fast MLX", "engine": "omlx", "model_id": "fast-mlx", "port": 8000, "concurrent_safe": False},
                ],
            }
        )
        sw = MutexLaneSwitcher(cfg, persist=False)
        sched = PriorityLeaseScheduler(cfg, sw)
        ticket = sched.classify_and_prepare(
            {"user-agent": "test"},
            {
                "model": "fast-mlx",
                "messages": [{"role": "user", "content": "classify"}],
                "max_tokens": 16,
                "stream": False,
                "response_format": {"type": "json_schema", "json_schema": {"name": "hook_intent", "schema": {}}},
            },
        )
        self.assertEqual(ticket.priority, "hook")
        self.assertEqual(ticket.lane, "fast")
        self.assertEqual(ticket.effective_model, "fast-chat-model")
        self.assertTrue(ticket.rerouted_reason)

    def test_p1_preempts_p3_waiter(self) -> None:
        cfg = config_from_dict(
            {
                "gateway": {"port": 4375},
                "protected_lanes": [],
                "mutex_lanes": [
                    {"id": "fast-mlx", "label": "Fast MLX", "engine": "omlx", "model_id": "fast-mlx", "port": 8000, "concurrent_safe": False},
                ],
            }
        )
        sw = MutexLaneSwitcher(cfg, persist=False)
        sched = PriorityLeaseScheduler(cfg, sw)
        order: list[str] = []

        t_hold = sched.classify_and_prepare({"x-swapbay-priority": "interactive"}, {"model": "fast-mlx", "messages": []})
        ok, _ = sched.acquire_lease(t_hold)
        self.assertTrue(ok)

        def waiter(prio: str, label: str) -> None:
            tk = sched.classify_and_prepare({"x-swapbay-priority": prio}, {"model": "fast-mlx", "messages": []})
            acq, _ = sched.acquire_lease(tk)
            if acq:
                order.append(label)
                time.sleep(0.03)
                sched.release_lease(tk)

        th_batch = threading.Thread(target=waiter, args=("batch", "P3"))
        th_inter = threading.Thread(target=waiter, args=("interactive", "P1"))
        th_batch.start()
        time.sleep(0.05)
        th_inter.start()
        time.sleep(0.05)
        sched.release_lease(t_hold)
        th_batch.join(timeout=2)
        th_inter.join(timeout=2)
        self.assertEqual(order, ["P1", "P3"])

    def test_100pct_sampling_passthrough_and_sse_streaming(self) -> None:
        captured_payloads: list[dict] = []

        class StubBackend(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_GET(self):  # noqa: N802
                raw = json.dumps({"object": "list", "data": [{"id": "backend-real-model"}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or "0")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                captured_payloads.append(payload)
                if payload.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for piece in ("hi ", "there"):
                        evt = json.dumps({"choices": [{"delta": {"content": piece}}]})
                        self.wfile.write(f"data: {evt}\n\n".encode("utf-8"))
                        self.wfile.flush()
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                    return
                raw = json.dumps(
                    {
                        "id": "stub-1",
                        "model": payload["model"],
                        "choices": [{"message": {"role": "assistant", "content": "OK"}}],
                        "usage": {"completion_tokens": 1},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        stub = ThreadingHTTPServer(("127.0.0.1", 0), StubBackend)
        stub_port = stub.server_address[1]
        stub_thread = threading.Thread(target=stub.serve_forever, daemon=True)
        stub_thread.start()

        cfg = config_from_dict(
            {
                "gateway": {"port": 0},
                "protected_lanes": [],
                "mutex_lanes": [
                    {
                        "id": "fast-mlx",
                        "label": "Fast MLX",
                        "engine": "omlx",
                        "model_id": "fast-mlx",
                        "port": stub_port,
                        "concurrent_safe": True,
                    }
                ],
            }
        )
        sw = MutexLaneSwitcher(cfg, persist=False)
        sw.reconcile_on_startup()
        sched = PriorityLeaseScheduler(cfg, sw)

        class ProxyHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                execute_proxied_chat(self, cfg, sw, sched, dict(self.headers.items()), body)

        proxy = ThreadingHTTPServer(("127.0.0.1", 0), ProxyHandler)
        proxy_port = proxy.server_address[1]
        proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        proxy_thread.start()

        try:
            tools_def = [{"type": "function", "function": {"name": "ping", "parameters": {"type": "object"}}}]
            req_body = {
                "model": "fast-mlx",
                "messages": [{"role": "user", "content": "test"}],
                "temperature": 0.73,
                "top_p": 0.91,
                "top_k": 42,
                "min_p": 0.05,
                "presence_penalty": 0.25,
                "frequency_penalty": 0.15,
                "reasoning_effort": "high",
                "tools": tools_def,
                "tool_choice": "auto",
                "stream": False,
            }
            req = urllib.request.Request(
                f"http://127.0.0.1:{proxy_port}/v1/chat/completions",
                data=json.dumps(req_body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                resp.read()

            sent = captured_payloads[0]
            self.assertEqual(sent["model"], "backend-real-model")
            for key in ("temperature", "top_p", "top_k", "min_p", "presence_penalty", "frequency_penalty", "reasoning_effort", "tools", "tool_choice"):
                self.assertEqual(sent[key], req_body[key], f"Mismatch on {key}")

            # Verify SSE streaming passthrough
            req_stream = urllib.request.Request(
                f"http://127.0.0.1:{proxy_port}/v1/chat/completions",
                data=json.dumps({"model": "fast-mlx", "messages": [{"role": "user", "content": "s"}], "stream": True, "temperature": 0.33}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(req_stream, timeout=5) as resp:
                raw_sse = resp.read().decode("utf-8")
            self.assertIn("hi ", raw_sse)
            self.assertIn("[DONE]", raw_sse)
            self.assertEqual(captured_payloads[1]["temperature"], 0.33)
        finally:
            proxy.shutdown()
            proxy.server_close()
            stub.shutdown()
            stub.server_close()

    def test_standalone_ollama_protected_fallback(self) -> None:
        cfg = config_from_dict(
            {
                "gateway": {"port": 4375},
                "protected_lanes": [
                    {"id": "ollama-protected", "label": "Ollama", "engine": "ollama", "model_id": "qwen3:8b", "port": 11434},
                ],
                "mutex_lanes": [],
            }
        )
        sw = MutexLaneSwitcher(cfg, persist=False)
        sched = PriorityLeaseScheduler(cfg, sw)
        ticket = sched.classify_and_prepare({}, {"model": "unknown-alias", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(ticket.lane, "fast")
        self.assertEqual(ticket.backend_name, "ollama")
        self.assertEqual(ticket.backend_url, "http://127.0.0.1:11434")

    def test_unconfigured_returns_503_not_port_8000(self) -> None:
        cfg = config_from_dict({"gateway": {"port": 0}, "protected_lanes": [], "mutex_lanes": []})
        sw = MutexLaneSwitcher(cfg, persist=False)
        sched = PriorityLeaseScheduler(cfg, sw)

        class DummyHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_POST(self):  # noqa: N802
                execute_proxied_chat(self, cfg, sw, sched, dict(self.headers.items()), {"messages": []})

        srv = ThreadingHTTPServer(("127.0.0.1", 0), DummyHandler)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{srv.server_address[1]}/v1/chat/completions",
                data=b'{"messages":[]}',
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(req, timeout=3)
            with ctx.exception:
                self.assertEqual(ctx.exception.code, 503)
                body = json.loads(ctx.exception.read().decode("utf-8"))
                self.assertEqual(body["error"]["type"], "no_backend_configured")
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
