"""Zero-dependency HTTP server for SwapBay UI, control APIs, SSE stream, and OpenAI `/v1` proxy."""

from __future__ import annotations

import json
import mimetypes
import os
import shutil
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import __version__
from .config import SwapBayConfig, config_from_dict, get_config_path, load_config, save_config, scan_host, scan_local_weights
from .connectors import apply_connector, get_connectors_status, rollback_connector, test_connector
from .demo import DemoConnectorStore, DemoRuntime, build_demo_history, build_demo_scan, build_demo_weights
from .scheduler import PriorityLeaseScheduler, aggregate_openai_models, execute_proxied_chat
from .switcher import MutexLaneSwitcher
from .utils import TTLCache, clean_env, compact_home, expand_path, now_iso, port_open, resolve_lsof_bin

ROOT_DIR = Path(__file__).resolve().parent.parent


def _resolve_web_dir() -> Path:
    candidates = (
        Path(__file__).resolve().parent / "web",
        ROOT_DIR / "web",
        Path(sys.prefix) / "share" / "swapbay" / "web",
    )
    for cand in candidates:
        if (cand / "index.html").is_file():
            return cand
    return ROOT_DIR / "web"


WEB_DIR = _resolve_web_dir()

MIME_EXTRA = {
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
    ".html": "text/html; charset=utf-8",
}


class SwapBayApp:
    """Self-contained runtime container (safe for ephemeral tests and concurrent servers)."""

    def __init__(self, cfg: SwapBayConfig, *, switch_delay_s: float = 1.5, reconcile: bool = True) -> None:
        self.cfg = cfg
        self.cache = TTLCache()
        self.demo_runtime = DemoRuntime(switch_delay_s=switch_delay_s) if cfg.demo else None
        self.demo_store = DemoConnectorStore() if cfg.demo else None
        self.switcher = MutexLaneSwitcher(
            cfg,
            start_fn=self.demo_runtime.start if self.demo_runtime else None,
            stop_fn=self.demo_runtime.stop if self.demo_runtime else None,
            probe_fn=self.demo_runtime.probe if self.demo_runtime else None,
            free_mem_fn=self.demo_runtime.free_mem_gb if self.demo_runtime else None,
            weights_fn=(lambda _f: build_demo_weights()) if cfg.demo else None,
            cache=self.cache,
            persist=not cfg.demo,
            memory_settle_max_s=0.1 if cfg.demo else 2.0,
            poll_interval_s=0.05 if cfg.demo else 0.25,
        )
        self.scheduler = PriorityLeaseScheduler(
            cfg,
            self.switcher,
            initial_history=build_demo_history() if cfg.demo else None,
        )
        self.started_at = now_iso()
        if reconcile and not cfg.demo:
            self.switcher.reconcile_on_startup()

    def get_scan(self, *, force: bool = False) -> dict[str, Any]:
        if self.cfg.demo:
            return build_demo_scan(self.cfg)
        return self.cache.get_or_compute(
            "host:scan",
            30.0,
            lambda: scan_host(port=self.cfg.port, weight_dirs=self.cfg.weight_dirs),
            force=force,
        )

    def get_weights(self, *, force: bool = False) -> dict[str, Any]:
        if self.cfg.demo:
            return build_demo_weights()
        return self.cache.get_or_compute(
            "host:weights",
            20.0,
            lambda: scan_local_weights(
                weight_dirs=self.cfg.weight_dirs,
                include_ollama_api=True,
                protected_ids=self.cfg.protected_model_ids,
            ),
            force=force,
        )

    def get_doctor(self) -> dict[str, Any]:
        checks: list[dict[str, Any]] = []
        py_ok = sys.version_info >= (3, 10)
        checks.append(
            {
                "id": "python",
                "label": "Python 3.10+",
                "ok": py_ok,
                "detail": f"Python {sys.version.split()[0]} (zero third-party runtime deps)",
            }
        )
        lsof_bin = resolve_lsof_bin()
        lsof_ok = Path(lsof_bin).exists()
        checks.append(
            {
                "id": "lsof",
                "label": "lsof Process Lookup",
                "ok": lsof_ok,
                "detail": lsof_bin if lsof_ok else "lsof not found (orphan cleanup degraded)",
            }
        )
        cfg_path = expand_path(self.cfg.config_path) if (self.cfg.config_path and not self.cfg.config_path.startswith("demo://")) else get_config_path()
        cfg_exists = cfg_path.is_file()
        checks.append(
            {
                "id": "config",
                "label": "Config File",
                "ok": cfg_exists or self.cfg.demo,
                "detail": (
                    "Demo sandbox (in-memory)"
                    if self.cfg.demo
                    else (f"Loaded {compact_home(cfg_path)}" if cfg_exists else f"Not yet created at {compact_home(cfg_path)} — run `swapbay scan --write`")
                ),
            }
        )
        checks.append(
            {
                "id": "protected_ports",
                "label": "Protected Port Hard-Locks",
                "ok": True,
                "detail": "Never stopped: " + ", ".join(f":{p}" for p in sorted(self.cfg.forbidden_stop_ports)),
            }
        )
        scan = self.get_scan(force=False)
        installed_engines = [e["label"] for e in scan.get("engines") or [] if e.get("installed")]
        checks.append(
            {
                "id": "engines",
                "label": "Installed Engines",
                "ok": bool(installed_engines),
                "detail": ", ".join(installed_engines) if installed_engines else "None detected yet",
            }
        )
        if not self.cfg.demo:
            if not self.cfg.mutex_lanes and self.cfg.protected_lanes:
                checks.append(
                    {
                        "id": "standalone_mode",
                        "label": "Gateway Routing Mode",
                        "ok": True,
                        "detail": (
                            "Standalone protected mode (Ollama/LM Studio pass-through). "
                            "Add oMLX, Rapid-MLX, Strata, or llama-server for mutex heavy-bay switching."
                        ),
                    }
                )
            path_env = clean_env()["PATH"]
            for lane in self.cfg.mutex_lanes:
                if not lane.start_cmd:
                    checks.append(
                        {
                            "id": f"lane-{lane.id}",
                            "label": f"Mutex · {lane.label} (:{lane.port})",
                            "ok": True,
                            "detail": "External/adopted lane (no managed start_cmd)",
                        }
                    )
                    continue
                cmd0 = os.path.expanduser(lane.start_cmd[0])
                exe_ok = (Path(cmd0).is_file() and os.access(cmd0, os.X_OK)) if os.sep in cmd0 else bool(shutil.which(cmd0, path=path_env))
                issues: list[str] = []
                if not exe_ok:
                    issues.append(f"executable not found: {compact_home(cmd0)}")
                if lane.engine == "rapid-mlx" and "--model" in lane.start_cmd:
                    issues.append("invalid --model flag (pass model path positionally after `serve`)")
                if lane.engine == "omlx" and "--model-dir" in lane.start_cmd:
                    idx = lane.start_cmd.index("--model-dir")
                    if idx + 1 < len(lane.start_cmd):
                        mdir = expand_path(lane.start_cmd[idx + 1])
                        if (mdir / "config.json").is_file():
                            issues.append("--model-dir points to a single model folder; use its parent directory")
                checks.append(
                    {
                        "id": f"lane-{lane.id}",
                        "label": f"Mutex · {lane.label} (:{lane.port})",
                        "ok": not issues,
                        "detail": "; ".join(issues) if issues else f"{lane.engine} command OK ({compact_home(cmd0)})",
                    }
                )
            for p in self.cfg.protected_lanes:
                up = port_open(p.port)
                checks.append(
                    {
                        "id": f"prot-{p.id}",
                        "label": f"Protected · {p.label} (:{p.port})",
                        "ok": up,
                        "detail": "Online" if up else "Offline (start it in its native app)",
                    }
                )
        return {
            "ts": now_iso(),
            "demo": self.cfg.demo,
            "version": __version__,
            "all_ok": all(c["ok"] for c in checks),
            "checks": checks,
        }


def make_handler(app: SwapBayApp) -> type[BaseHTTPRequestHandler]:
    class SwapBayHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            if not app.cfg.demo:
                sys.stderr.write(f"[swapbay] {self.address_string()} {format % args}\n")

        def _send_json(self, code: int, payload: Any) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            self.wfile.flush()

        def _read_json_body(self) -> tuple[bool, dict[str, Any]]:
            raw_len = self.headers.get("Content-Length") or "0"
            length = int(raw_len) if raw_len.isdigit() else 0
            if length > 32 * 1024 * 1024:
                return False, {}
            data = self.rfile.read(length) if length > 0 else b"{}"
            try:
                parsed = json.loads(data.decode("utf-8"))
                return isinstance(parsed, dict), (parsed if isinstance(parsed, dict) else {})
            except Exception:
                return False, {}

        def _serve_static(self, rel_path: str) -> None:
            clean = rel_path.lstrip("/") or "index.html"
            target = (WEB_DIR / clean).resolve()
            try:
                target.relative_to(WEB_DIR.resolve())
            except ValueError:
                self._send_json(403, {"ok": False, "error": "Forbidden path."})
                return
            if target.is_dir():
                target = target / "index.html"
            if not target.is_file():
                self._send_json(404, {"ok": False, "error": "Not found."})
                return
            ext = target.suffix.lower()
            ctype = MIME_EXTRA.get(ext) or mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store" if ext in (".html", ".js", ".css") else "public, max-age=3600")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            self.wfile.flush()

        def _serve_sse_lanes(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            seq = -1
            try:
                for _ in range(120):
                    seq, snap = app.switcher.wait_for_event(seq, timeout_s=15.0)
                    payload = json.dumps(snap, ensure_ascii=False)
                    self.wfile.write(f"event: lanes\ndata: {payload}\n\n".encode("utf-8"))
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-SwapBay-Priority, X-SwapBay-Client, X-SwapBay-Request-Id")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)
            force = (qs.get("refresh") or [""])[0] in ("1", "true")

            if path == "/api/health":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "service": "swapbay",
                        "version": __version__,
                        "demo": app.cfg.demo,
                        "port": app.cfg.port,
                        "gateway_url": app.cfg.gateway_url,
                        "config_path": app.cfg.config_path,
                        "active_lane": app.switcher.get_active_lane_id(),
                        "lane_status": app.switcher.get_status(),
                        "started_at": app.started_at,
                    },
                )
                return
            if path == "/api/scan":
                self._send_json(200, app.get_scan(force=force))
                return
            if path == "/api/lanes":
                self._send_json(200, app.switcher.snapshot())
                return
            if path == "/api/lanes/events":
                self._serve_sse_lanes()
                return
            if path == "/api/lanes/local-weights":
                self._send_json(200, app.get_weights(force=force))
                return
            if path == "/api/scheduler":
                self._send_json(200, app.scheduler.snapshot())
                return
            if path == "/api/connectors":
                self._send_json(200, get_connectors_status(app.cfg, demo_store=app.demo_store))
                return
            if path == "/api/doctor":
                self._send_json(200, app.get_doctor())
                return
            if path == "/v1/models":
                code, data = aggregate_openai_models(app.cfg, app.switcher)
                self._send_json(code, data)
                return
            if path.startswith("/api/") or path.startswith("/v1/"):
                self._send_json(404, {"ok": False, "error": f"Unknown endpoint: {path}"})
                return
            self._serve_static(path)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            ok_json, body = self._read_json_body()
            if not ok_json:
                self._send_json(400, {"ok": False, "error": "Invalid JSON body."})
                return

            if path == "/api/lanes/switch":
                code, res = app.switcher.request_switch(
                    str(body.get("lane") or ""),
                    force=bool(body.get("force", False)),
                    wait=bool(body.get("wait", False)),
                    reason=str(body.get("reason") or "manual switch"),
                )
                self._send_json(code, res)
                return

            if path == "/api/lanes/assign-model":
                ctx_raw = body.get("context_length")
                code, res = app.switcher.assign_model(
                    str(body.get("lane") or ""),
                    model_path=str(body.get("model_path") or ""),
                    context_length=int(ctx_raw) if ctx_raw is not None and str(ctx_raw).strip() else None,
                    reset=bool(body.get("reset", False)),
                    weights_scan=app.get_weights(force=False),
                )
                self._send_json(code, res)
                return

            if path == "/api/scan/write":
                if app.cfg.demo:
                    self._send_json(
                        200,
                        {"ok": True, "demo": True, "message": "Demo mode: config write simulated (no file touched)."},
                    )
                    return
                scan = app.get_scan(force=True)
                new_cfg = config_from_dict(scan["recommended_config"], demo=False)
                out_path = save_config(new_cfg)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "config_path": compact_home(out_path),
                        "message": f"Wrote config to {compact_home(out_path)}. Restart SwapBay to activate new lanes.",
                    },
                )
                return

            if path == "/api/scheduler/config":
                updated = app.scheduler.update_config(body)
                self._send_json(200, {"ok": True, "config": updated})
                return

            if path == "/api/scheduler/cancel":
                ok_c, msg_c = app.scheduler.cancel_queued(str(body.get("request_id") or ""))
                self._send_json(200 if ok_c else 404, {"ok": ok_c, "message": msg_c})
                return

            if path == "/api/connectors/apply":
                code, res = apply_connector(
                    str(body.get("target") or ""),
                    app.cfg,
                    dry_run=bool(body.get("dry_run", False)),
                    demo_store=app.demo_store,
                )
                self._send_json(code, res)
                return

            if path == "/api/connectors/test":
                code, res = test_connector(
                    str(body.get("target") or ""),
                    app.cfg,
                    gateway_url=f"http://{self.server.server_address[0]}:{self.server.server_address[1]}/v1",
                )
                self._send_json(code, res)
                return

            if path == "/api/connectors/rollback":
                code, res = rollback_connector(
                    str(body.get("target") or ""),
                    app.cfg,
                    backup_path=str(body.get("backup_path") or ""),
                    demo_store=app.demo_store,
                )
                self._send_json(code, res)
                return

            if path == "/v1/chat/completions":
                execute_proxied_chat(
                    self,
                    app.cfg,
                    app.switcher,
                    app.scheduler,
                    dict(self.headers.items()),
                    body,
                )
                return

            self._send_json(404, {"ok": False, "error": f"Unknown endpoint: {path}"})

    return SwapBayHandler


def create_server(
    cfg: SwapBayConfig | None = None,
    *,
    host: str | None = None,
    port: int | None = None,
    switch_delay_s: float = 1.5,
    reconcile: bool = True,
) -> tuple[ThreadingHTTPServer, SwapBayApp]:
    resolved = cfg or load_config(host_override=host, port_override=port)
    bind_host = host or resolved.host
    bind_port = resolved.port if port is None else int(port)
    app = SwapBayApp(resolved, switch_delay_s=switch_delay_s, reconcile=reconcile)

    class _ReusableServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    server = _ReusableServer((bind_host, bind_port), make_handler(app))
    # Sync actual ephemeral port (when port=0 is used in tests)
    app.cfg.port = int(server.server_address[1])
    app.cfg.host = str(server.server_address[0])
    return server, app


def run_server(
    host: str | None = None,
    port: int | None = None,
    *,
    config_path: str | Path | None = None,
    demo: bool | None = None,
) -> int:
    cfg = load_config(path=config_path, host_override=host, port_override=port, demo=demo)
    server, app = create_server(cfg, host=cfg.host, port=cfg.port, reconcile=not cfg.demo)
    mode_tag = "DEMO SANDBOX" if app.cfg.demo else "LIVE"
    print(f"SwapBay v{__version__} [{mode_tag}] listening on http://{app.cfg.host}:{app.cfg.port}")
    print(f"  OpenAI gateway : {app.cfg.gateway_url}")
    print(f"  Config         : {app.cfg.config_path}")
    print(f"  Protected ports: {', '.join(f':{p}' for p in sorted(app.cfg.forbidden_stop_ports))}")
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nSwapBay stopped.")
    finally:
        server.server_close()
    return 0
