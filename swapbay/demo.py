"""Pure in-memory sandbox mode (`SWAPBAY_DEMO=1`) with zero host side effects."""

from __future__ import annotations

import copy
import threading
import time
from typing import Any

from .config import MutexLaneConfig, ProtectedLaneConfig, SwapBayConfig
from .utils import now_iso

DEMO_TOTAL_MEM_GB = 128.0
DEMO_CHIP = "Apple Silicon (Demo 128 GB)"

DEMO_WEIGHTS: list[dict[str, Any]] = [
    {
        "id": "mlx/qwen-35b-a3b-6bit",
        "display_name": "qwen-35b-a3b-6bit",
        "source": "local",
        "path": "~/Models/mlx/qwen-35b-a3b-6bit",
        "format": "mlx",
        "size_bytes": int(26.8 * (1024 ** 3)),
        "size_gb": 26.8,
        "protected": False,
        "protected_reason": "",
    },
    {
        "id": "mlx/llama-32b-instruct-4bit",
        "display_name": "llama-32b-instruct-4bit",
        "source": "local",
        "path": "~/Models/mlx/llama-32b-instruct-4bit",
        "format": "mlx",
        "size_bytes": int(19.4 * (1024 ** 3)),
        "size_gb": 19.4,
        "protected": False,
        "protected_reason": "",
    },
    {
        "id": "gguf/qwen-heavy-256k-iq3_s",
        "display_name": "qwen-heavy-256k-iq3_s.gguf",
        "source": "local",
        "path": "~/Models/gguf/qwen-heavy-256k-iq3_s.gguf",
        "format": "gguf",
        "size_bytes": int(56.2 * (1024 ** 3)),
        "size_gb": 56.2,
        "protected": False,
        "protected_reason": "",
    },
    {
        "id": "mlx/realtime-voice-26b-4bit",
        "display_name": "realtime-voice-26b-4bit",
        "source": "local",
        "path": "~/Models/mlx/realtime-voice-26b-4bit",
        "format": "mlx",
        "size_bytes": int(14.2 * (1024 ** 3)),
        "size_gb": 14.2,
        "protected": True,
        "protected_reason": "Protected realtime voice model — hard-blocked from heavy mutex slots",
    },
]


def build_demo_config() -> SwapBayConfig:
    return SwapBayConfig(
        host="127.0.0.1",
        port=4375,
        cooldown_s=60.0,
        max_queue_wait_s=900,
        default_lane="fast-mlx",
        hook_shield_enabled=True,
        memory_gb=DEMO_TOTAL_MEM_GB,
        weight_dirs=["~/Models/mlx", "~/Models/gguf"],
        protected_lanes=[
            ProtectedLaneConfig(
                id="embeddings",
                label="Embeddings",
                engine="ollama",
                model_id="bge-m3:latest",
                port=11434,
                role="realtime",
                mem_estimate_gb=1.6,
                context_label="8K",
                note="Always-on vector search bay. Hard-locked against switching.",
            ),
            ProtectedLaneConfig(
                id="voice-fast",
                label="Voice",
                engine="lmstudio",
                model_id="realtime-voice-26b-4bit",
                port=1234,
                role="realtime",
                mem_estimate_gb=14.0,
                context_label="16K",
                note="Always-on realtime voice bay. Hard-locked against unloading.",
            ),
        ],
        mutex_lanes=[
            MutexLaneConfig(
                id="fast-mlx",
                label="Fast MLX",
                subtitle="Qwen 35B-A3B · oMLX + DFlash2 · 1M",
                engine="omlx",
                model_id="fast-mlx",
                aliases=["fast-mlx", "qwen-fast"],
                port=8000,
                start_cmd=[],
                stop_cmd=[],
                stop_timeout_s=25.0,
                start_timeout_s=30.0,
                context_length=1048576,
                context_label="1M",
                max_tokens=16384,
                concurrent_safe=True,
                mem_estimate_gb=44.0,
                mem_tight=False,
                model_path="~/Models/mlx/qwen-35b-a3b-6bit",
                format="mlx",
                recommended=True,
                bench_summary="Continuous batching · ~190 tok/s code · 4 GB SSD KV cache",
            ),
            MutexLaneConfig(
                id="fallback-mlx",
                label="Fallback MLX",
                subtitle="Qwen 35B-A3B · Rapid-MLX · 1M",
                engine="rapid-mlx",
                model_id="fallback-mlx",
                aliases=["fallback-mlx", "qwen-fallback"],
                port=8080,
                start_cmd=[],
                stop_cmd=[],
                stop_timeout_s=12.0,
                start_timeout_s=30.0,
                context_length=1048576,
                context_label="1M",
                max_tokens=16384,
                concurrent_safe=False,
                mem_estimate_gb=45.0,
                mem_tight=False,
                model_path="~/Models/mlx/qwen-35b-a3b-6bit",
                format="mlx",
                recommended=False,
                bench_summary="Zero disk KV cache · clean fallback bay",
            ),
            MutexLaneConfig(
                id="heavy-gguf",
                label="Heavy 256K",
                subtitle="Heavy GGUF · Strata + DFlash2 · 256K",
                engine="strata",
                model_id="heavy-gguf",
                aliases=["heavy-gguf", "qwen-heavy"],
                port=8089,
                start_cmd=[],
                stop_cmd=[],
                stop_timeout_s=15.0,
                start_timeout_s=30.0,
                context_length=262144,
                context_label="256K",
                max_tokens=16384,
                concurrent_safe=False,
                mem_estimate_gb=56.0,
                mem_tight=True,
                model_path="~/Models/gguf/qwen-heavy-256k-iq3_s.gguf",
                format="gguf",
                recommended=False,
                bench_summary="56 GB weights · heavy reasoning · switch back when done",
            ),
        ],
        config_path="demo://in-memory",
        demo=True,
    )


def build_demo_weights() -> dict[str, Any]:
    return {
        "ts": now_iso(),
        "demo": True,
        "count": len(DEMO_WEIGHTS),
        "weights": copy.deepcopy(DEMO_WEIGHTS),
        "roots": ["~/Models/mlx", "~/Models/gguf"],
    }


def build_demo_scan(cfg: SwapBayConfig) -> dict[str, Any]:
    return {
        "ts": now_iso(),
        "demo": True,
        "hardware": {
            "chip": DEMO_CHIP,
            "apple_silicon": True,
            "total_memory_gb": DEMO_TOTAL_MEM_GB,
            "free_memory_gb": 54.0,
            "free_memory_pct": 42.2,
            "memory_tier": "96gb+",
            "disk_total_gb": 2000.0,
            "disk_free_gb": 940.0,
        },
        "engines": [
            {
                "id": "omlx",
                "label": "oMLX",
                "installed": True,
                "binary_path": "~/bin/omlx",
                "app_path": "/Applications/oMLX.app",
                "default_port": 8000,
                "format": "mlx",
                "concurrent_safe": True,
                "stop_timeout_s": 25.0,
                "running": True,
                "served_models": ["qwen-35b-a3b-6bit"],
            },
            {
                "id": "rapid-mlx",
                "label": "Rapid-MLX",
                "installed": True,
                "binary_path": "~/bin/rapid-mlx",
                "app_path": "",
                "default_port": 8080,
                "format": "mlx",
                "concurrent_safe": False,
                "stop_timeout_s": 12.0,
                "running": False,
                "served_models": [],
            },
            {
                "id": "strata",
                "label": "Strata",
                "installed": True,
                "binary_path": "~/bin/strata",
                "app_path": "",
                "default_port": 8089,
                "format": "gguf",
                "concurrent_safe": False,
                "stop_timeout_s": 15.0,
                "running": False,
                "served_models": [],
            },
            {
                "id": "lmstudio",
                "label": "LM Studio",
                "installed": True,
                "binary_path": "~/.lmstudio/bin/lms",
                "app_path": "/Applications/LM Studio.app",
                "default_port": 1234,
                "format": "any",
                "concurrent_safe": False,
                "stop_timeout_s": 12.0,
                "running": True,
                "served_models": ["realtime-voice-26b-4bit"],
            },
            {
                "id": "ollama",
                "label": "Ollama",
                "installed": True,
                "binary_path": "/opt/homebrew/bin/ollama",
                "app_path": "",
                "default_port": 11434,
                "format": "gguf",
                "concurrent_safe": True,
                "stop_timeout_s": 12.0,
                "running": True,
                "served_models": ["bge-m3:latest"],
            },
        ],
        "weights_summary": {
            "count": len(DEMO_WEIGHTS),
            "mlx_count": sum(1 for w in DEMO_WEIGHTS if w["format"] == "mlx"),
            "gguf_count": sum(1 for w in DEMO_WEIGHTS if w["format"] == "gguf"),
            "protected_count": sum(1 for w in DEMO_WEIGHTS if w["protected"]),
            "roots": ["~/Models/mlx", "~/Models/gguf"],
        },
        "weights": copy.deepcopy(DEMO_WEIGHTS),
        "harnesses": [
            {
                "id": "pi",
                "label": "Pi",
                "installed": True,
                "binary_path": "~/bin/pi",
                "config_path": "~/.pi/agent/models.json",
                "config_exists": True,
                "points_to_swapbay": True,
            },
            {
                "id": "opencode",
                "label": "OpenCode",
                "installed": True,
                "binary_path": "~/bin/opencode",
                "config_path": "~/.config/opencode/opencode.json",
                "config_exists": True,
                "points_to_swapbay": False,
            },
            {
                "id": "magpie",
                "label": "Magpie",
                "installed": True,
                "binary_path": "~/bin/magpie",
                "config_path": "~/.config/magpie/config.json",
                "config_exists": True,
                "points_to_swapbay": False,
            },
        ],
        "recommended_config": cfg.to_dict(),
    }


class DemoRuntime:
    """In-memory lifecycle hooks simulating 1.5s graceful engine switches and mock chat replies."""

    def __init__(self, switch_delay_s: float = 1.5) -> None:
        self._lock = threading.Lock()
        self._online: set[str] = {"fast-mlx"}
        self._switch_delay_s = max(0.05, float(switch_delay_s))

    def start(self, lane_id: str, override: dict[str, Any] | None = None) -> tuple[bool, Any, str]:
        time.sleep(self._switch_delay_s * 0.55)
        with self._lock:
            self._online.add(lane_id)
        return True, None, ""

    def stop(self, lane_id: str, proc: Any) -> tuple[bool, str]:
        time.sleep(self._switch_delay_s * 0.45)
        with self._lock:
            self._online.discard(lane_id)
        return True, f"Demo: stopped {lane_id}"

    def probe(self, lane_id: str) -> tuple[bool, list[str]]:
        with self._lock:
            if lane_id in self._online:
                return True, [f"{lane_id}-demo"]
        return False, []

    def free_mem_gb(self) -> float:
        with self._lock:
            if "heavy-gguf" in self._online:
                return 34.2
            if "fast-mlx" in self._online or "fallback-mlx" in self._online:
                return 54.0
        return 98.5


class DemoConnectorStore:
    """In-memory state simulating apply/test/rollback without touching real config files."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._status: dict[str, str] = {
            "pi": "connected",
            "opencode": "available",
            "magpie": "available",
        }
        self._backups: dict[str, list[dict[str, Any]]] = {
            "pi": [],
            "opencode": [],
            "magpie": [],
        }

    def get_status(self, target: str) -> str:
        with self._lock:
            return self._status.get(target, "available")

    def get_backups(self, target: str) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._backups.get(target, []))

    def apply(self, target: str) -> dict[str, Any]:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        with self._lock:
            prev = self._status.get(target, "available")
            bak_name = f"{target}.json.bak-{stamp}"
            self._backups.setdefault(target, []).insert(
                0,
                {
                    "name": bak_name,
                    "path": f"demo://backups/{bak_name}",
                    "mtime": time.time(),
                    "size": 1024,
                    "prev_status": prev,
                },
            )
            self._status[target] = "connected"
        return {"backup_name": bak_name, "prev_status": prev}

    def rollback(self, target: str) -> tuple[bool, str]:
        with self._lock:
            baks = self._backups.get(target) or []
            if not baks:
                return False, "No demo backup available to roll back."
            chosen = baks.pop(0)
            self._status[target] = chosen.get("prev_status", "available")
            return True, chosen["name"]


def build_demo_history() -> list[dict[str, Any]]:
    ts = now_iso()
    return [
        {
            "request_id": "demo-req-104",
            "lane": "heavy",
            "priority": "interactive",
            "priority_label": "P1 · Interactive",
            "priority_rank": 1,
            "client": "opencode-demo",
            "requested_model": "fast-mlx",
            "effective_model": "fast-mlx",
            "backend_name": "omlx",
            "project": "sample-api",
            "msg_count": 6,
            "max_tokens": 2048,
            "stream": True,
            "created_at": ts,
            "state": "done",
            "queue_position": 0,
            "queue_wait_s": 0.0,
            "running_s": 0.0,
            "ttft_s": 0.34,
            "elapsed_s": 2.41,
            "tokens_out": 412,
            "tps": 198.4,
            "rerouted_reason": "",
            "error": "",
            "target_lane": "fast-mlx",
        },
        {
            "request_id": "demo-req-103",
            "lane": "fast",
            "priority": "hook",
            "priority_label": "P2 · Hook Shield",
            "priority_rank": 2,
            "client": "router-hook",
            "requested_model": "fast-mlx",
            "effective_model": "realtime-voice-26b-4bit",
            "backend_name": "lmstudio",
            "project": "triage",
            "msg_count": 2,
            "max_tokens": 32,
            "stream": False,
            "created_at": ts,
            "state": "done",
            "queue_position": 0,
            "queue_wait_s": 0.0,
            "running_s": 0.0,
            "ttft_s": 0.12,
            "elapsed_s": 0.28,
            "tokens_out": 14,
            "tps": 87.5,
            "rerouted_reason": "Hook shield rerouted tiny classifier to protected lane",
            "error": "",
            "target_lane": "",
        },
        {
            "request_id": "demo-req-102",
            "lane": "heavy",
            "priority": "batch",
            "priority_label": "P3 · Batch",
            "priority_rank": 3,
            "client": "audit-worker",
            "requested_model": "fast-mlx",
            "effective_model": "fast-mlx",
            "backend_name": "omlx",
            "project": "code-review",
            "msg_count": 20,
            "max_tokens": 4096,
            "stream": True,
            "created_at": ts,
            "state": "done",
            "queue_position": 0,
            "queue_wait_s": 1.15,
            "running_s": 0.0,
            "ttft_s": 0.89,
            "elapsed_s": 9.62,
            "tokens_out": 1240,
            "tps": 142.1,
            "rerouted_reason": "",
            "error": "",
            "target_lane": "fast-mlx",
        },
    ]
