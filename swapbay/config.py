"""Configuration schema, environment overrides, and Apple Silicon auto-scanner."""

from __future__ import annotations

import copy
import dataclasses
import os
import re
import shutil
from pathlib import Path
from typing import Any, Callable

from .utils import (
    compact_home,
    entry_size_bytes,
    expand_path,
    format_gib,
    http_json,
    now_iso,
    port_open,
    read_json_file,
    run_cmd,
    write_json_atomic,
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 4375
DEFAULT_COOLDOWN_S = 60.0
DEFAULT_MAX_QUEUE_WAIT_S = 900
DEFAULT_STOP_TIMEOUT_S = 15.0
OMLX_DEFAULT_STOP_TIMEOUT_S = 25.0

BASE_FORBIDDEN_STOP_PORTS = frozenset({11434})

PROTECTED_KEYWORDS = (
    "bge-",
    "bge_",
    "nomic-embed",
    "mxbai-embed",
    "gte-large",
    "e5-",
    "embed",
    "rerank",
    "whisper",
    "kokoro",
    "parakeet",
    "piper",
    "tts",
    "stt",
)

SUPPORTED_ENGINES: dict[str, dict[str, Any]] = {
    "omlx": {
        "id": "omlx",
        "label": "oMLX",
        "default_port": 8000,
        "format": "mlx",
        "concurrent_safe": True,
        "stop_timeout_s": 25.0,
        "binaries": ("omlx",),
        "candidate_paths": (
            "~/.omlx/bin/omlx",
            "~/.local/bin/omlx",
            "/opt/homebrew/bin/omlx",
            "/usr/local/bin/omlx",
        ),
        "app_paths": ("/Applications/oMLX.app",),
    },
    "rapid-mlx": {
        "id": "rapid-mlx",
        "label": "Rapid-MLX",
        "default_port": 8080,
        "format": "mlx",
        "concurrent_safe": False,
        "stop_timeout_s": 12.0,
        "binaries": ("rapid-mlx",),
        "candidate_paths": (
            "~/.local/bin/rapid-mlx",
            "/opt/homebrew/bin/rapid-mlx",
            "/usr/local/bin/rapid-mlx",
        ),
        "app_paths": ("/Applications/Rapid-MLX.app",),
    },
    "strata": {
        "id": "strata",
        "label": "Strata",
        "default_port": 8089,
        "format": "gguf",
        "concurrent_safe": False,
        "stop_timeout_s": 15.0,
        "binaries": ("strata",),
        "candidate_paths": (
            "~/.local/bin/strata",
            "/opt/homebrew/bin/strata",
            "/usr/local/bin/strata",
        ),
        "app_paths": ("/Applications/Strata.app",),
    },
    "llama-server": {
        "id": "llama-server",
        "label": "llama-server",
        "default_port": 8081,
        "format": "gguf",
        "concurrent_safe": False,
        "stop_timeout_s": 12.0,
        "binaries": ("llama-server",),
        "candidate_paths": (
            "~/.local/bin/llama-server",
            "/opt/homebrew/bin/llama-server",
            "/usr/local/bin/llama-server",
        ),
        "app_paths": (),
    },
    "lmstudio": {
        "id": "lmstudio",
        "label": "LM Studio",
        "default_port": 1234,
        "format": "any",
        "concurrent_safe": False,
        "stop_timeout_s": 12.0,
        "binaries": ("lms",),
        "candidate_paths": (
            "~/.lmstudio/bin/lms",
            "/opt/homebrew/bin/lms",
            "/usr/local/bin/lms",
        ),
        "app_paths": ("/Applications/LM Studio.app",),
    },
    "ollama": {
        "id": "ollama",
        "label": "Ollama",
        "default_port": 11434,
        "format": "gguf",
        "concurrent_safe": True,
        "stop_timeout_s": 12.0,
        "binaries": ("ollama",),
        "candidate_paths": (
            "/opt/homebrew/bin/ollama",
            "/usr/local/bin/ollama",
            "~/.local/bin/ollama",
        ),
        "app_paths": ("/Applications/Ollama.app",),
    },
}

HARNESS_SPECS: tuple[dict[str, Any], ...] = (
    {
        "id": "pi",
        "label": "Pi",
        "binary": "pi",
        "candidate_paths": ("~/.hermes/node/bin/pi", "~/.local/bin/pi", "/opt/homebrew/bin/pi"),
        "config_path": "~/.pi/agent/models.json",
    },
    {
        "id": "opencode",
        "label": "OpenCode",
        "binary": "opencode",
        "candidate_paths": ("~/.opencode/bin/opencode", "~/.local/bin/opencode", "/opt/homebrew/bin/opencode"),
        "config_path": "~/.config/opencode/opencode.json",
    },
    {
        "id": "magpie",
        "label": "Magpie",
        "binary": "magpie",
        "candidate_paths": ("~/.local/bin/magpie", "/opt/homebrew/bin/magpie", "/usr/local/bin/magpie"),
        "config_path": "~/.config/magpie/config.json",
    },
    {
        "id": "codex",
        "label": "Codex",
        "binary": "codex",
        "candidate_paths": ("~/.hermes/node/bin/codex", "~/.local/bin/codex", "/opt/homebrew/bin/codex"),
        "config_path": "~/.codex/config.toml",
    },
    {
        "id": "claude",
        "label": "Claude Code",
        "binary": "claude",
        "candidate_paths": ("~/.local/bin/claude", "/opt/homebrew/bin/claude", "/usr/local/bin/claude"),
        "config_path": "~/.claude/settings.json",
    },
)


def is_demo_mode(explicit: bool | None = None) -> bool:
    if explicit is not None:
        return bool(explicit)
    return os.environ.get("SWAPBAY_DEMO", "").strip().lower() in ("1", "true", "yes", "on")


def get_config_path(explicit: str | Path | None = None) -> Path:
    if explicit:
        return expand_path(explicit)
    env_val = os.environ.get("SWAPBAY_CONFIG", "").strip()
    if env_val:
        return expand_path(env_val)
    return Path.home() / ".config" / "swapbay" / "config.json"


def get_state_dir(config_path: Path | None = None) -> Path:
    env_val = os.environ.get("SWAPBAY_STATE_DIR", "").strip()
    if env_val:
        return expand_path(env_val)
    base = config_path or get_config_path()
    return base.parent / "state"


def get_env_host(default: str = DEFAULT_HOST) -> str:
    return os.environ.get("SWAPBAY_HOST", "").strip() or default


def get_env_port(default: int = DEFAULT_PORT) -> int:
    raw = os.environ.get("SWAPBAY_PORT", "").strip()
    if raw.isdigit():
        p = int(raw)
        if 0 <= p <= 65535:
            return p
    return default


@dataclasses.dataclass
class ProtectedLaneConfig:
    id: str
    label: str
    engine: str
    model_id: str
    port: int
    role: str = "realtime"
    mem_estimate_gb: float = 0.0
    context_label: str = ""
    note: str = "Always-on protected lane. SwapBay never stops or unloads this port."

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self) | {"url": self.url}


@dataclasses.dataclass
class MutexLaneConfig:
    id: str
    label: str
    subtitle: str
    engine: str
    model_id: str
    aliases: list[str]
    port: int
    start_cmd: list[str]
    stop_cmd: list[str]
    stop_timeout_s: float
    context_length: int
    context_label: str
    max_tokens: int
    concurrent_safe: bool
    mem_estimate_gb: float
    mem_tight: bool
    model_path: str
    format: str = "mlx"
    recommended: bool = False
    start_timeout_s: float = 120.0
    bench_summary: str = ""

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "subtitle": self.subtitle,
            "engine": self.engine,
            "model_id": self.model_id,
            "aliases": list(self.aliases),
            "port": self.port,
            "url": self.url,
            "start_cmd": list(self.start_cmd),
            "stop_cmd": list(self.stop_cmd),
            "stop_timeout_s": self.stop_timeout_s,
            "start_timeout_s": self.start_timeout_s,
            "context_length": self.context_length,
            "context_label": self.context_label,
            "max_tokens": self.max_tokens,
            "concurrent_safe": self.concurrent_safe,
            "mem_estimate_gb": self.mem_estimate_gb,
            "mem_tight": self.mem_tight,
            "model_path": self.model_path,
            "format": self.format,
            "recommended": self.recommended,
            "bench_summary": self.bench_summary,
        }


@dataclasses.dataclass
class SwapBayConfig:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    cooldown_s: float = DEFAULT_COOLDOWN_S
    max_queue_wait_s: int = DEFAULT_MAX_QUEUE_WAIT_S
    default_lane: str = ""
    hook_shield_enabled: bool = True
    memory_gb: float = 0.0
    weight_dirs: list[str] = dataclasses.field(
        default_factory=lambda: ["~/.lmstudio/models", "~/.cache/huggingface/hub", "~/Models"]
    )
    protected_lanes: list[ProtectedLaneConfig] = dataclasses.field(default_factory=list)
    mutex_lanes: list[MutexLaneConfig] = dataclasses.field(default_factory=list)
    config_path: str = ""
    demo: bool = False

    @property
    def gateway_url(self) -> str:
        return f"http://{self.host}:{self.port}/v1"

    @property
    def forbidden_stop_ports(self) -> frozenset[int]:
        ports = set(BASE_FORBIDDEN_STOP_PORTS)
        ports.add(self.port)
        for p in self.protected_lanes:
            ports.add(int(p.port))
        return frozenset(ports)

    @property
    def protected_model_ids(self) -> frozenset[str]:
        ids: set[str] = set()
        for p in self.protected_lanes:
            if p.model_id:
                ids.add(p.model_id)
                ids.add(p.model_id.lower())
        return frozenset(ids)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "gateway": {
                "host": self.host,
                "port": self.port,
                "cooldown_s": self.cooldown_s,
                "max_queue_wait_s": self.max_queue_wait_s,
                "default_lane": self.default_lane or (self.mutex_lanes[0].id if self.mutex_lanes else ""),
                "hook_shield_enabled": self.hook_shield_enabled,
            },
            "hardware": {
                "memory_gb": self.memory_gb,
            },
            "weight_dirs": list(self.weight_dirs),
            "protected_lanes": [p.to_dict() for p in self.protected_lanes],
            "mutex_lanes": [m.to_dict() for m in self.mutex_lanes],
        }


def _parse_protected_lane(raw: dict[str, Any]) -> ProtectedLaneConfig:
    return ProtectedLaneConfig(
        id=str(raw.get("id") or "protected"),
        label=str(raw.get("label") or raw.get("id") or "Protected Lane"),
        engine=str(raw.get("engine") or "lmstudio"),
        model_id=str(raw.get("model_id") or ""),
        port=int(raw.get("port") or 1234),
        role=str(raw.get("role") or "realtime"),
        mem_estimate_gb=float(raw.get("mem_estimate_gb") or 0.0),
        context_label=str(raw.get("context_label") or ""),
        note=str(raw.get("note") or "Always-on protected lane. SwapBay never stops or unloads this port."),
    )


def _format_ctx_label(ctx: int) -> str:
    if ctx >= 1048576 and ctx % 1048576 == 0:
        return f"{ctx // 1048576}M"
    if ctx >= 1024 and ctx % 1024 == 0:
        return f"{ctx // 1024}K"
    return str(ctx)


def _parse_mutex_lane(raw: dict[str, Any]) -> MutexLaneConfig:
    engine = str(raw.get("engine") or "omlx")
    ctx_len = int(raw.get("context_length") or 131072)
    default_stop = OMLX_DEFAULT_STOP_TIMEOUT_S if engine == "omlx" else DEFAULT_STOP_TIMEOUT_S
    model_id = str(raw.get("model_id") or raw.get("id") or "local-model")
    raw_aliases = raw.get("aliases")
    aliases = [str(a) for a in raw_aliases if a] if isinstance(raw_aliases, list) else [model_id]
    if model_id not in aliases:
        aliases.insert(0, model_id)
    start_cmd = raw.get("start_cmd")
    stop_cmd = raw.get("stop_cmd")
    return MutexLaneConfig(
        id=str(raw.get("id") or model_id),
        label=str(raw.get("label") or raw.get("id") or model_id),
        subtitle=str(raw.get("subtitle") or f"{engine} · {_format_ctx_label(ctx_len)}"),
        engine=engine,
        model_id=model_id,
        aliases=aliases,
        port=int(raw.get("port") or 8000),
        start_cmd=[str(x) for x in start_cmd] if isinstance(start_cmd, list) else [],
        stop_cmd=[str(x) for x in stop_cmd] if isinstance(stop_cmd, list) else [],
        stop_timeout_s=float(raw.get("stop_timeout_s") if raw.get("stop_timeout_s") is not None else default_stop),
        start_timeout_s=float(raw.get("start_timeout_s") if raw.get("start_timeout_s") is not None else 120.0),
        context_length=ctx_len,
        context_label=str(raw.get("context_label") or _format_ctx_label(ctx_len)),
        max_tokens=int(raw.get("max_tokens") or 16384),
        concurrent_safe=bool(raw.get("concurrent_safe", engine == "omlx")),
        mem_estimate_gb=float(raw.get("mem_estimate_gb") or 0.0),
        mem_tight=bool(raw.get("mem_tight", False)),
        model_path=str(raw.get("model_path") or ""),
        format=str(raw.get("format") or ("gguf" if engine in ("strata", "ollama") else "mlx")).lower(),
        recommended=bool(raw.get("recommended", False)),
        bench_summary=str(raw.get("bench_summary") or ""),
    )


def config_from_dict(raw: dict[str, Any], *, config_path: str = "", demo: bool = False) -> SwapBayConfig:
    gw = raw.get("gateway") if isinstance(raw.get("gateway"), dict) else {}
    hw = raw.get("hardware") if isinstance(raw.get("hardware"), dict) else {}
    prot = [_parse_protected_lane(x) for x in (raw.get("protected_lanes") or []) if isinstance(x, dict)]
    mutex = [_parse_mutex_lane(x) for x in (raw.get("mutex_lanes") or []) if isinstance(x, dict)]
    default_lane = str(gw.get("default_lane") or (mutex[0].id if mutex else ""))
    if mutex and default_lane not in {m.id for m in mutex}:
        default_lane = mutex[0].id
    weight_dirs = raw.get("weight_dirs")
    return SwapBayConfig(
        host=str(gw.get("host") or DEFAULT_HOST),
        port=int(gw.get("port") or DEFAULT_PORT),
        cooldown_s=float(gw.get("cooldown_s") if gw.get("cooldown_s") is not None else DEFAULT_COOLDOWN_S),
        max_queue_wait_s=int(gw.get("max_queue_wait_s") or DEFAULT_MAX_QUEUE_WAIT_S),
        default_lane=default_lane,
        hook_shield_enabled=bool(gw.get("hook_shield_enabled", True)),
        memory_gb=float(hw.get("memory_gb") or 0.0),
        weight_dirs=[str(p) for p in weight_dirs] if isinstance(weight_dirs, list) else ["~/.lmstudio/models", "~/.cache/huggingface/hub", "~/Models"],
        protected_lanes=prot,
        mutex_lanes=mutex,
        config_path=config_path,
        demo=demo,
    )


def default_empty_config(config_path: Path | None = None) -> SwapBayConfig:
    cfg = SwapBayConfig(
        host=get_env_host(),
        port=get_env_port(),
        config_path=compact_home(config_path or get_config_path()),
        demo=False,
    )
    return cfg


def load_config(
    path: str | Path | None = None,
    *,
    host_override: str | None = None,
    port_override: int | None = None,
    demo: bool | None = None,
) -> SwapBayConfig:
    demo_on = is_demo_mode(demo)
    if demo_on:
        from .demo import build_demo_config

        cfg = build_demo_config()
    else:
        cfg_path = get_config_path(path)
        raw = read_json_file(cfg_path, None)
        if isinstance(raw, dict):
            cfg = config_from_dict(raw, config_path=compact_home(cfg_path), demo=False)
        else:
            cfg = default_empty_config(cfg_path)

    if host_override:
        cfg.host = host_override
    elif os.environ.get("SWAPBAY_HOST", "").strip():
        cfg.host = os.environ["SWAPBAY_HOST"].strip()

    if port_override is not None:
        cfg.port = int(port_override)
    elif os.environ.get("SWAPBAY_PORT", "").strip().isdigit():
        cfg.port = int(os.environ["SWAPBAY_PORT"].strip())
    return cfg


def save_config(cfg: SwapBayConfig, path: str | Path | None = None) -> Path:
    cfg_path = get_config_path(path)
    write_json_atomic(cfg_path, cfg.to_dict(), mode=0o600)
    return cfg_path


def is_protected_weight_name(name_or_path: str, extra_protected_ids: frozenset[str] = frozenset()) -> bool:
    """Detect embedding/voice/realtime weights or user-configured protected model IDs."""
    low = (name_or_path or "").lower()
    if any(kw in low for kw in PROTECTED_KEYWORDS):
        return True
    base = Path(name_or_path).name.lower()
    for pid in extra_protected_ids:
        pl = pid.lower()
        if pl and (pl in low or pl in base):
            return True
    return False


def _detect_hardware(
    cmd_runner: Callable[..., tuple[bool, str, str]] = run_cmd,
) -> dict[str, Any]:
    chip = "Unknown"
    mem_gb = 0.0
    free_gb: float | None = None
    disk_total_gb = 0.0
    disk_free_gb = 0.0

    ok_brand, out_brand, _ = cmd_runner(["sysctl", "-n", "machdep.cpu.brand_string"], timeout=3)
    if ok_brand and out_brand.strip():
        chip = out_brand.strip()

    ok_mem, out_mem, _ = cmd_runner(["sysctl", "-n", "hw.memsize"], timeout=3)
    if ok_mem and out_mem.strip().isdigit():
        mem_gb = round(int(out_mem.strip()) / (1024 ** 3), 1)

    ok_vm, out_vm, _ = cmd_runner(["vm_stat"], timeout=3)
    if ok_vm and out_vm:
        free_gb = parse_vm_stat_free_gb(out_vm)

    try:
        usage = shutil.disk_usage(Path.home())
        disk_total_gb = format_gib(usage.total) or 0.0
        disk_free_gb = format_gib(usage.free) or 0.0
    except OSError:
        pass

    tier = "96gb+" if mem_gb >= 96 else "48-64gb" if mem_gb > 36 else "36gb-"
    return {
        "chip": chip,
        "apple_silicon": "apple" in chip.lower() or "m1" in chip.lower() or "m2" in chip.lower() or "m3" in chip.lower() or "m4" in chip.lower() or "m5" in chip.lower(),
        "total_memory_gb": mem_gb,
        "free_memory_gb": free_gb,
        "free_memory_pct": round(free_gb / mem_gb * 100, 1) if (free_gb is not None and mem_gb > 0) else None,
        "memory_tier": tier,
        "disk_total_gb": disk_total_gb,
        "disk_free_gb": disk_free_gb,
    }


def parse_vm_stat_free_gb(vm_stat_output: str) -> float | None:
    """Estimate reclaimable unified memory (free + inactive + speculative + purgeable) from `vm_stat`."""
    m_ps = re.search(r"page size of (\d+) bytes", vm_stat_output)
    page_size = int(m_ps.group(1)) if m_ps else 16384
    free_pages = 0
    for key in ("Pages free:", "Pages inactive:", "Pages speculative:", "Pages purgeable:"):
        m = re.search(rf"{re.escape(key)}\s+(\d+)\.", vm_stat_output)
        if m:
            free_pages += int(m.group(1))
    if free_pages <= 0:
        return None
    return round((free_pages * page_size) / (1024 ** 3), 1)


def _find_binary(names: tuple[str, ...], candidates: tuple[str, ...], path_env: str | None = None) -> str:
    for name in names:
        hit = shutil.which(name, path=path_env)
        if hit:
            return hit
    for cand in candidates:
        p = expand_path(cand)
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return ""


def _detect_engines(
    *,
    probe_ports: bool = True,
    http_fn: Callable[..., tuple[bool, Any, str]] = http_json,
    port_fn: Callable[[int], bool] = port_open,
) -> list[dict[str, Any]]:
    engines: list[dict[str, Any]] = []
    for eid, spec in SUPPORTED_ENGINES.items():
        bin_path = _find_binary(spec["binaries"], spec["candidate_paths"])
        app_path = next((a for a in spec["app_paths"] if Path(a).exists()), "")
        installed = bool(bin_path or app_path)
        port = int(spec["default_port"])
        running = False
        served_models: list[str] = []
        if probe_ports and port_fn(port):
            running = True
            ok, data, _ = http_fn(f"http://127.0.0.1:{port}/v1/models", timeout=0.8)
            if ok and isinstance(data, dict):
                served_models = [
                    str(m.get("id")) for m in (data.get("data") or []) if isinstance(m, dict) and m.get("id")
                ]
        engines.append(
            {
                "id": eid,
                "label": spec["label"],
                "installed": installed,
                "binary_path": compact_home(bin_path) if bin_path else "",
                "app_path": app_path,
                "default_port": port,
                "format": spec["format"],
                "concurrent_safe": spec["concurrent_safe"],
                "stop_timeout_s": spec["stop_timeout_s"],
                "running": running,
                "served_models": served_models,
            }
        )
    return engines


def _classify_model_dir(repo: Path) -> str:
    try:
        files = [p.name for p in repo.iterdir() if p.is_file() or p.is_symlink()]
    except OSError:
        return ""
    if "config.json" in files and any(n.endswith(".safetensors") for n in files):
        return "mlx"
    if any(n.endswith(".gguf") for n in files):
        return "gguf"
    return ""


def scan_local_weights(
    *,
    weight_dirs: list[str | Path] | None = None,
    include_ollama_api: bool = True,
    protected_ids: frozenset[str] = frozenset(),
    http_fn: Callable[..., tuple[bool, Any, str]] = http_json,
) -> dict[str, Any]:
    """Read-only scan of local MLX/GGUF weight directories and optional Ollama `/api/tags`."""
    roots = [
        expand_path(d)
        for d in (
            weight_dirs
            if weight_dirs is not None
            else ("~/.lmstudio/models", "~/.cache/huggingface/hub", "~/Models")
        )
    ]
    weights: list[dict[str, Any]] = []
    seen_real: set[str] = set()

    def _add_weight(
        *,
        wid: str,
        display_name: str,
        source: str,
        path: Path,
        fmt: str,
        size_b: int,
    ) -> None:
        real = os.path.realpath(path)
        if real in seen_real:
            return
        seen_real.add(real)
        prot = is_protected_weight_name(f"{wid} {display_name} {path}", protected_ids)
        weights.append(
            {
                "id": wid,
                "display_name": display_name,
                "source": source,
                "path": compact_home(path),
                "format": fmt,
                "size_bytes": size_b,
                "size_gb": format_gib(size_b) or 0.0,
                "protected": prot,
                "protected_reason": "Protected realtime/embedding model — blocked from heavy mutex slots" if prot else "",
            }
        )

    for root in roots:
        if not root.is_dir():
            continue
        root_str = str(root)
        is_hf = ("huggingface" in root_str and root.name == "hub") or (
            root.name == "hub" and any(p.is_dir() and p.name.startswith("models--") for p in root.iterdir())
        )
        source = "lmstudio" if ".lmstudio" in root_str else "huggingface" if is_hf else "local"

        if is_hf:
            for entry in sorted(root.iterdir()):
                if not entry.is_dir() or not entry.name.startswith("models--"):
                    continue
                snaps = entry / "snapshots"
                if not snaps.is_dir():
                    continue
                snap_dirs = sorted([s for s in snaps.iterdir() if s.is_dir()], key=lambda p: p.stat().st_mtime, reverse=True)
                if not snap_dirs:
                    continue
                target = snap_dirs[0]
                fmt = _classify_model_dir(target)
                if not fmt:
                    continue
                pretty = entry.name[len("models--"):].replace("--", "/", 1)
                _add_weight(
                    wid=pretty,
                    display_name=pretty.split("/")[-1],
                    source=source,
                    path=target,
                    fmt=fmt,
                    size_b=entry_size_bytes(entry / "blobs") or entry_size_bytes(target),
                )
            continue

        # Standard 2-level (<publisher>/<model>) or 1-level (<model> or *.gguf) layouts
        for entry in sorted(root.iterdir()):
            if entry.name.startswith("."):
                continue
            if entry.is_file() and entry.name.endswith(".gguf"):
                _add_weight(
                    wid=entry.stem,
                    display_name=entry.name,
                    source=source,
                    path=entry,
                    fmt="gguf",
                    size_b=entry_size_bytes(entry),
                )
                continue
            if not entry.is_dir():
                continue
            direct_fmt = _classify_model_dir(entry)
            if direct_fmt:
                _add_weight(
                    wid=entry.name,
                    display_name=entry.name,
                    source=source,
                    path=entry,
                    fmt=direct_fmt,
                    size_b=entry_size_bytes(entry),
                )
                continue
            for sub in sorted(entry.iterdir()):
                if sub.name.startswith("."):
                    continue
                if sub.is_file() and sub.name.endswith(".gguf"):
                    _add_weight(
                        wid=f"{entry.name}/{sub.stem}",
                        display_name=sub.name,
                        source=source,
                        path=sub,
                        fmt="gguf",
                        size_b=entry_size_bytes(sub),
                    )
                elif sub.is_dir():
                    fmt = _classify_model_dir(sub)
                    if fmt:
                        _add_weight(
                            wid=f"{entry.name}/{sub.name}",
                            display_name=sub.name,
                            source=source,
                            path=sub,
                            fmt=fmt,
                            size_b=entry_size_bytes(sub),
                        )

    if include_ollama_api:
        ok, data, _ = http_fn("http://127.0.0.1:11434/api/tags", timeout=0.8)
        if ok and isinstance(data, dict):
            for m in data.get("models") or []:
                if not isinstance(m, dict) or not m.get("name"):
                    continue
                name = str(m["name"])
                size_b = int(m.get("size") or 0)
                prot = is_protected_weight_name(name, protected_ids)
                weights.append(
                    {
                        "id": f"ollama:{name}",
                        "display_name": name,
                        "source": "ollama",
                        "path": f"ollama://{name}",
                        "format": "gguf",
                        "size_bytes": size_b,
                        "size_gb": format_gib(size_b) or 0.0,
                        "protected": prot,
                        "protected_reason": "Protected embedding/realtime model" if prot else "",
                    }
                )

    weights.sort(key=lambda w: (1 if w["protected"] else 0, w["format"], -(w["size_gb"] or 0.0)))
    return {
        "ts": now_iso(),
        "count": len(weights),
        "weights": weights,
        "roots": [compact_home(r) for r in roots],
    }


_STRATA_QUANT_PATTERNS: tuple[str, ...] = (
    "ud-q4_k_xl",
    "ud-q3_k_xl",
    "ud-q2_k_xl",
    "iq3_xxs",
    "iq3_xs",
    "iq3_s",
    "iq2_xxs",
    "iq2_xs",
    "iq2_s",
    "iq4_xs",
    "iq4_nl",
    "q4_k_m",
    "q4_k_s",
    "q5_k_m",
    "q6_k",
    "q8_0",
    "q2_0",
)
_STRATA_FAMILY_TOKENS: tuple[str, ...] = (
    "qwen",
    "swift",
    "coder",
    "deepseek",
    "llama",
    "gemma",
    "mistral",
    "glm",
)


def resolve_omlx_model_dir(model_path: str | Path) -> str:
    """Return the parent directory expected by `omlx serve --model-dir`.

    `omlx serve --model-dir` scans subdirectories for `config.json` + `*.safetensors`,
    so pointing it at a single model directory fails to discover the model.
    """
    raw = str(model_path or "").strip()
    if not raw:
        return "~/Models/mlx"
    expanded = expand_path(raw)
    if (expanded / "config.json").is_file() or not expanded.is_dir():
        parent = expanded.parent
        return compact_home(parent) if raw.startswith("~") else str(parent)
    return compact_home(expanded) if raw.startswith("~") else str(expanded)


def resolve_gguf_entry_file(model_path: str | Path) -> str:
    """Resolve a GGUF file or shard directory to the primary `.gguf` entry file."""
    raw = str(model_path or "").strip()
    if not raw:
        return ""
    expanded = expand_path(raw)
    if expanded.is_dir():
        shards = sorted(p for p in expanded.iterdir() if p.is_file() and p.name.endswith(".gguf"))
        if shards:
            chosen = shards[0]
            return compact_home(chosen) if raw.startswith("~") else str(chosen)
    return raw


def infer_strata_hints(model_path: str | Path) -> tuple[str, str]:
    """Best-effort generic extraction of Strata `--model` (quant) and `--family` flags."""
    raw = str(model_path or "")
    p = Path(raw)
    entry = Path(resolve_gguf_entry_file(raw)) if raw else p
    hay = f"{p.parent.name}/{p.name}/{entry.name}".lower()
    quant = ""
    for tok in _STRATA_QUANT_PATTERNS:
        if re.search(rf"(?<![a-z0-9]){re.escape(tok)}(?![a-z0-9])", hay):
            quant = tok
            break
    family = ""
    for fam in _STRATA_FAMILY_TOKENS:
        if re.search(rf"(?<![a-z0-9]){re.escape(fam)}(?![a-z])", hay):
            family = fam
            break
    return quant, family


def build_strata_launch_cmd(
    bin_cmd: str,
    model_path: str,
    context_label: str,
    port: int,
) -> list[str]:
    """Build a safe, non-interactive `strata launch` command with explicit hints."""
    cmd = [bin_cmd, "launch"]
    quant, family = infer_strata_hints(model_path)
    if quant:
        cmd.extend(["--model", quant])
    if family:
        cmd.extend(["--family", family])
    cmd.extend(
        [
            "--model-path",
            model_path,
            "--context",
            context_label.lower(),
            "--vision",
            "off",
            "--tune",
            "skip",
            "--access",
            "local",
            "--port",
            str(port),
            "--no-tui",
            "--yes",
        ]
    )
    return cmd


def _check_harness_points_to_port(hid: str, cfg_path: Path, port: int) -> bool:
    needle = f":{port}"
    if hid == "pi" and cfg_path.is_file():
        raw = read_json_file(cfg_path, {})
        provs = (raw or {}).get("providers") if isinstance(raw, dict) else {}
        if isinstance(provs, dict):
            return any(
                isinstance(p, dict) and needle in str(p.get("baseUrl") or "")
                for p in provs.values()
            )
    if hid == "opencode":
        for cand in (cfg_path, cfg_path.with_name("opencode.jsonc")):
            if not cand.is_file():
                continue
            try:
                txt = cand.read_text(encoding="utf-8", errors="ignore")
                if needle in txt and "swapbay" in txt.lower():
                    return True
            except OSError:
                continue
        return False
    if cfg_path.is_file():
        try:
            txt = cfg_path.read_text(encoding="utf-8", errors="ignore")
            return needle in txt and "swapbay" in txt.lower()
        except OSError:
            return False
    return False


def _detect_harnesses(port: int) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for spec in HARNESS_SPECS:
        bin_path = _find_binary((spec["binary"],), spec["candidate_paths"])
        cfg_path = expand_path(spec["config_path"])
        cfg_exists = cfg_path.is_file() or (
            spec["id"] == "opencode" and cfg_path.with_name("opencode.jsonc").is_file()
        )
        pointed = _check_harness_points_to_port(spec["id"], cfg_path, port)
        items.append(
            {
                "id": spec["id"],
                "label": spec["label"],
                "installed": bool(bin_path or cfg_exists),
                "binary_path": compact_home(bin_path) if bin_path else "",
                "config_path": spec["config_path"],
                "config_exists": cfg_exists,
                "points_to_swapbay": pointed,
            }
        )
    return items


def recommend_config(
    hardware: dict[str, Any],
    engines: list[dict[str, Any]],
    weights: list[dict[str, Any]],
    *,
    port: int = DEFAULT_PORT,
) -> dict[str, Any]:
    """Generate a portable, RAM-tiered `~/.config/swapbay/config.json` template from scan findings."""
    mem_gb = float(hardware.get("total_memory_gb") or 0.0)
    eng_map = {e["id"]: e for e in engines}
    mlx_weights = [w for w in weights if w["format"] == "mlx" and not w["protected"] and not w["path"].startswith("ollama://")]
    gguf_weights = [w for w in weights if w["format"] == "gguf" and not w["protected"] and not w["path"].startswith("ollama://")]
    prot_weights = [w for w in weights if w["protected"]]

    protected_lanes: list[dict[str, Any]] = []
    lms = eng_map.get("lmstudio")
    if lms and (lms["installed"] or lms["running"]):
        lms_model = lms["served_models"][0] if lms["served_models"] else (prot_weights[0]["id"] if prot_weights else "realtime-model")
        protected_lanes.append(
            {
                "id": "realtime-lms",
                "label": "LM Studio (Protected)",
                "engine": "lmstudio",
                "model_id": lms_model,
                "port": 1234,
                "role": "realtime",
                "mem_estimate_gb": 14.0 if mem_gb >= 64 else 8.0,
                "context_label": "16K",
                "note": "Always-on realtime / voice lane. Hard-locked against unloading.",
            }
        )
    ol = eng_map.get("ollama")
    if ol and (ol["installed"] or ol["running"]):
        ol_models = [w["display_name"] for w in weights if w["source"] == "ollama"]
        emb = next(
            (m for m in ol_models if is_protected_weight_name(m)),
            None,
        )
        chosen_ol = emb or (ol["served_models"][0] if ol["served_models"] else (ol_models[0] if ol_models else "bge-m3:latest"))
        is_emb = is_protected_weight_name(chosen_ol)
        protected_lanes.append(
            {
                "id": "embeddings" if is_emb else "ollama-protected",
                "label": "Ollama (Embeddings)" if is_emb else "Ollama (Protected)",
                "engine": "ollama",
                "model_id": chosen_ol,
                "port": 11434,
                "role": "realtime",
                "mem_estimate_gb": 1.6 if is_emb else (8.0 if mem_gb >= 64 else 4.0),
                "context_label": "8K",
                "note": (
                    "Always-on local embeddings lane. Hard-locked against switching."
                    if is_emb
                    else "Always-on Ollama lane (hard-locked by default so SwapBay never kills it)."
                ),
            }
        )

    # Pick RAM-appropriate context ceilings and memory headroom
    if mem_gb <= 36:
        primary_ctx, heavy_ctx = 65536, 32768
        mem_cap_hint = "36 GB tier: keep one compact model active at a time."
    elif mem_gb <= 64:
        primary_ctx, heavy_ctx = 262144, 131072
        mem_cap_hint = "64 GB tier: safe for 32B-class MLX alongside small embeddings."
    else:
        primary_ctx, heavy_ctx = 1048576, 262144
        mem_cap_hint = "96 GB+ tier: generous headroom for long-context MLX or heavy GGUF."

    mutex_lanes: list[dict[str, Any]] = []
    primary_mlx = mlx_weights[0] if mlx_weights else None
    heavy_gguf = gguf_weights[0] if gguf_weights else None

    omlx = eng_map.get("omlx")
    if omlx and (omlx["installed"] or omlx["running"]):
        est = round(max(12.0, (primary_mlx["size_gb"] * 1.45) if primary_mlx else 28.0), 1)
        mpath = primary_mlx["path"] if primary_mlx else "~/Models/mlx/default-model"
        mname = primary_mlx["display_name"] if primary_mlx else "mlx-primary"
        model_dir = resolve_omlx_model_dir(mpath)
        bin_cmd = omlx["binary_path"] or "omlx"
        mutex_lanes.append(
            {
                "id": "fast-mlx",
                "label": "Fast MLX",
                "subtitle": f"{mname} · oMLX · {_format_ctx_label(primary_ctx)}",
                "engine": "omlx",
                "model_id": "fast-mlx",
                "aliases": ["fast-mlx", "default-mlx"],
                "port": 8000,
                "start_cmd": [bin_cmd, "serve", "--model-dir", model_dir, "--host", "127.0.0.1", "--port", "8000", "--headless"],
                "stop_cmd": [],
                "stop_timeout_s": 25.0,
                "context_length": primary_ctx,
                "context_label": _format_ctx_label(primary_ctx),
                "max_tokens": 16384,
                "concurrent_safe": True,
                "mem_estimate_gb": est,
                "mem_tight": bool(mem_gb > 0 and est > mem_gb * 0.65),
                "model_path": mpath,
                "format": "mlx",
                "recommended": True,
                "bench_summary": mem_cap_hint,
            }
        )

    rapid = eng_map.get("rapid-mlx")
    if rapid and (rapid["installed"] or rapid["running"]):
        est = round(max(12.0, (primary_mlx["size_gb"] * 1.45) if primary_mlx else 28.0), 1)
        mpath = primary_mlx["path"] if primary_mlx else "~/Models/mlx/default-model"
        mname = primary_mlx["display_name"] if primary_mlx else "mlx-fallback"
        bin_cmd = rapid["binary_path"] or "rapid-mlx"
        mutex_lanes.append(
            {
                "id": "fallback-mlx",
                "label": "Fallback MLX",
                "subtitle": f"{mname} · Rapid-MLX · {_format_ctx_label(primary_ctx)}",
                "engine": "rapid-mlx",
                "model_id": "fallback-mlx",
                "aliases": ["fallback-mlx"],
                "port": 8080,
                "start_cmd": [
                    bin_cmd,
                    "serve",
                    mpath,
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "8080",
                    "--no-preflight",
                    "--disable-disk-caches",
                ],
                "stop_cmd": [],
                "stop_timeout_s": 12.0,
                "context_length": primary_ctx,
                "context_label": _format_ctx_label(primary_ctx),
                "max_tokens": 16384,
                "concurrent_safe": False,
                "mem_estimate_gb": est,
                "mem_tight": bool(mem_gb > 0 and est > mem_gb * 0.65),
                "model_path": mpath,
                "format": "mlx",
                "recommended": len(mutex_lanes) == 0,
                "bench_summary": "Zero disk KV cache fallback lane",
            }
        )

    strata = eng_map.get("strata")
    if strata and (strata["installed"] or strata["running"]):
        est = round(max(16.0, (heavy_gguf["size_gb"] * 1.25) if heavy_gguf else 56.0), 1)
        mpath = heavy_gguf["path"] if heavy_gguf else "~/Models/gguf/heavy-model.gguf"
        mname = heavy_gguf["display_name"] if heavy_gguf else "heavy-gguf"
        bin_cmd = strata["binary_path"] or "strata"
        ctx_label = _format_ctx_label(heavy_ctx)
        mutex_lanes.append(
            {
                "id": "heavy-gguf",
                "label": "Heavy GGUF",
                "subtitle": f"{mname} · Strata · {ctx_label}",
                "engine": "strata",
                "model_id": "heavy-gguf",
                "aliases": ["heavy-gguf"],
                "port": 8089,
                "start_cmd": build_strata_launch_cmd(bin_cmd, mpath, ctx_label, 8089),
                "stop_cmd": [bin_cmd, "launch", "--stop"],
                "stop_timeout_s": 15.0,
                "context_length": heavy_ctx,
                "context_label": ctx_label,
                "max_tokens": 16384,
                "concurrent_safe": False,
                "mem_estimate_gb": est,
                "mem_tight": bool(mem_gb <= 0 or est > mem_gb * 0.48),
                "model_path": mpath,
                "format": "gguf",
                "recommended": len(mutex_lanes) == 0,
                "bench_summary": "Large-model heavy lane (switch back when done if RAM is tight)",
            }
        )

    llama = eng_map.get("llama-server")
    if llama and (llama["installed"] or llama["running"]):
        est = round(max(10.0, (heavy_gguf["size_gb"] * 1.2) if heavy_gguf else 24.0), 1)
        mpath = heavy_gguf["path"] if heavy_gguf else "~/Models/gguf/model.gguf"
        mname = heavy_gguf["display_name"] if heavy_gguf else "llama-gguf"
        entry_file = resolve_gguf_entry_file(mpath)
        bin_cmd = llama["binary_path"] or "llama-server"
        mutex_lanes.append(
            {
                "id": "llama-gguf",
                "label": "Llama.cpp GGUF",
                "subtitle": f"{mname} · llama-server · {_format_ctx_label(heavy_ctx)}",
                "engine": "llama-server",
                "model_id": "llama-gguf",
                "aliases": ["llama-gguf", "llama-server"],
                "port": 8081,
                "start_cmd": [
                    bin_cmd,
                    "-m",
                    entry_file,
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "8081",
                    "-c",
                    str(heavy_ctx),
                ],
                "stop_cmd": [],
                "stop_timeout_s": 12.0,
                "context_length": heavy_ctx,
                "context_label": _format_ctx_label(heavy_ctx),
                "max_tokens": 16384,
                "concurrent_safe": False,
                "mem_estimate_gb": est,
                "mem_tight": bool(mem_gb > 0 and est > mem_gb * 0.6),
                "model_path": mpath,
                "format": "gguf",
                "recommended": len(mutex_lanes) == 0,
                "bench_summary": "llama.cpp OpenAI-compatible GGUF lane",
            }
        )

    return {
        "version": 1,
        "gateway": {
            "host": DEFAULT_HOST,
            "port": port,
            "cooldown_s": DEFAULT_COOLDOWN_S,
            "max_queue_wait_s": DEFAULT_MAX_QUEUE_WAIT_S,
            "default_lane": mutex_lanes[0]["id"] if mutex_lanes else "",
            "hook_shield_enabled": True,
        },
        "hardware": {
            "chip": hardware.get("chip", "Unknown"),
            "memory_gb": mem_gb,
            "memory_tier": hardware.get("memory_tier", ""),
        },
        "weight_dirs": ["~/.lmstudio/models", "~/.cache/huggingface/hub", "~/Models"],
        "protected_lanes": protected_lanes,
        "mutex_lanes": mutex_lanes,
    }


def scan_host(
    *,
    port: int = DEFAULT_PORT,
    weight_dirs: list[str | Path] | None = None,
    probe_ports: bool = True,
    cmd_runner: Callable[..., tuple[bool, str, str]] = run_cmd,
    http_fn: Callable[..., tuple[bool, Any, str]] = http_json,
    port_fn: Callable[[int], bool] = port_open,
) -> dict[str, Any]:
    """Read-only host auto-discovery. Never modifies any file or running process."""
    hardware = _detect_hardware(cmd_runner=cmd_runner)
    engines = _detect_engines(probe_ports=probe_ports, http_fn=http_fn, port_fn=port_fn)
    weights_res = scan_local_weights(
        weight_dirs=weight_dirs,
        include_ollama_api=probe_ports,
        http_fn=http_fn,
    )
    harnesses = _detect_harnesses(port)
    recommended = recommend_config(hardware, engines, weights_res["weights"], port=port)
    return {
        "ts": now_iso(),
        "demo": False,
        "hardware": hardware,
        "engines": engines,
        "weights_summary": {
            "count": weights_res["count"],
            "mlx_count": sum(1 for w in weights_res["weights"] if w["format"] == "mlx"),
            "gguf_count": sum(1 for w in weights_res["weights"] if w["format"] == "gguf"),
            "protected_count": sum(1 for w in weights_res["weights"] if w["protected"]),
            "roots": weights_res["roots"],
        },
        "weights": weights_res["weights"],
        "harnesses": harnesses,
        "recommended_config": copy.deepcopy(recommended),
    }
