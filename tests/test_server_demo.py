"""End-to-end HTTP tests against the SwapBay demo server on an ephemeral port."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
import unittest

from swapbay.demo import build_demo_config
from swapbay.server import create_server


class TestDemoServer(unittest.TestCase):
    def setUp(self) -> None:
        cfg = build_demo_config()
        cfg.port = 0
        self.server, self.app = create_server(cfg, host="127.0.0.1", port=0, switch_delay_s=0.1, reconcile=False)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def _req(self, path: str, *, method: str = "GET", payload: dict | None = None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(f"{self.base}{path}", data=data, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=5) as resp:
                return resp.status, resp.headers.get("Content-Type") or "", resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.headers.get("Content-Type") or "", exc.read().decode("utf-8")

    def test_static_and_api_health(self) -> None:
        code, ctype, html = self._req("/")
        self.assertEqual(code, 200)
        self.assertIn("text/html", ctype)
        self.assertIn("SwapBay", html)

        for path in ("/styles.css", "/i18n.js", "/switchboard.js", "/app.js"):
            sc, _, _ = self._req(path)
            self.assertEqual(sc, 200, path)

        # Path traversal guard
        trav_code, _, _ = self._req("/../README.md")
        self.assertIn(trav_code, (403, 404))

        for ep in ("/api/health", "/api/scan", "/api/lanes", "/api/lanes/local-weights", "/api/scheduler", "/api/connectors", "/api/doctor", "/v1/models"):
            ec, _, body = self._req(ep)
            self.assertEqual(ec, 200, ep)
            self.assertIsInstance(json.loads(body), dict)

    def test_switch_and_assign_model_guards(self) -> None:
        c_sw, _, body = self._req("/api/lanes/switch", method="POST", payload={"lane": "heavy-gguf", "force": True, "wait": True})
        self.assertEqual(c_sw, 200)
        self.assertEqual(json.loads(body)["state"]["active_lane"], "heavy-gguf")

        # Protected weight blocked
        c_prot, _, _ = self._req("/api/lanes/assign-model", method="POST", payload={"lane": "fast-mlx", "model_path": "~/Models/mlx/realtime-voice-26b-4bit"})
        self.assertEqual(c_prot, 403)

        # Format mismatch blocked
        c_fmt, _, _ = self._req("/api/lanes/assign-model", method="POST", payload={"lane": "fast-mlx", "model_path": "~/Models/gguf/qwen-heavy-256k-iq3_s.gguf"})
        self.assertEqual(c_fmt, 400)

        # Valid mount succeeds
        c_ok, _, _ = self._req("/api/lanes/assign-model", method="POST", payload={"lane": "fast-mlx", "model_path": "~/Models/mlx/llama-32b-instruct-4bit"})
        self.assertEqual(c_ok, 200)

    def test_chat_completions_json_and_stream(self) -> None:
        c_json, _, raw = self._req(
            "/v1/chat/completions",
            method="POST",
            payload={
                "model": "fast-mlx",
                "messages": [{"role": "user", "content": "hello swapbay"}],
                "temperature": 0.42,
                "reasoning_effort": "medium",
                "stream": False,
            },
        )
        self.assertEqual(c_json, 200)
        parsed = json.loads(raw)
        self.assertEqual(parsed["swapbay_meta"]["passthrough"]["temperature"], 0.42)
        self.assertEqual(parsed["swapbay_meta"]["passthrough"]["reasoning_effort"], "medium")

        c_sse, ctype, raw_sse = self._req(
            "/v1/chat/completions",
            method="POST",
            payload={"model": "fast-mlx", "messages": [{"role": "user", "content": "stream"}], "stream": True},
        )
        self.assertEqual(c_sse, 200)
        self.assertIn("text/event-stream", ctype)
        self.assertIn("data: [DONE]", raw_sse)


if __name__ == "__main__":
    unittest.main()
