"""Mutually exclusive heavy lane switcher with Wait-to-Drain, cooldown lock, and safe cleanup."""

from __future__ import annotations

import collections
import dataclasses
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .config import (
    MutexLaneConfig,
    SwapBayConfig,
    get_state_dir,
    infer_strata_hints,
    resolve_gguf_entry_file,
    resolve_omlx_model_dir,
    scan_local_weights,
)
from .utils import (
    TTLCache,
    clean_env,
    compact_home,
    expand_path,
    http_json,
    now_iso,
    port_open,
    read_json_file,
    resolve_lsof_bin,
    run_cmd,
    write_json_atomic,
)


def signal_pid_gracefully(pid: int, sig: int) -> None:
    if pid <= 1 or pid == os.getpid():
        return
    try:
        pgid = os.getpgid(pid)
    except OSError:
        pgid = -1
    if pgid == pid and pid != os.getpgrp():
        os.killpg(pgid, sig)
    else:
        os.kill(pid, sig)


def listener_pids(port: int, forbidden_ports: frozenset[int]) -> list[int]:
    if port in forbidden_ports:
        return []
    lsof_bin = resolve_lsof_bin()
    ok, out, err = run_cmd([lsof_bin, f"-tiTCP:{port}", "-sTCP:LISTEN"], timeout=4.0)
    if not ok:
        if err.strip() or port_open(port):
            sys.stderr.write(
                f"[swapbay] WARNING: {lsof_bin} failed for port :{port}: "
                f"{err.strip() or 'port is open but no PID returned'}\n"
            )
            sys.stderr.flush()
        return []
    pids: list[int] = []
    for ln in out.splitlines():
        s = ln.strip()
        if s.isdigit():
            pid = int(s)
            if pid > 1 and pid != os.getpid():
                pids.append(pid)
    return sorted(set(pids))


def stop_lane_process(
    lane: MutexLaneConfig,
    proc: subprocess.Popen[Any] | None,
    *,
    forbidden_ports: frozenset[int],
    log_prefix: str = "swapbay",
) -> tuple[bool, str]:
    """Stop a heavy lane cleanly: optional stop_cmd -> SIGTERM process group -> SIGKILL fallback."""
    if lane.port in forbidden_ports:
        return False, f"Refusing to stop protected port :{lane.port}"

    timeout_s = max(2.0, float(lane.stop_timeout_s))

    if lane.stop_cmd:
        cmd = [os.path.expanduser(part) for part in lane.stop_cmd]
        run_cmd(cmd, timeout=min(20.0, timeout_s))
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if not port_open(lane.port):
                break
            time.sleep(0.35)

    if proc is not None and proc.poll() is None:
        try:
            signal_pid_gracefully(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.25)
        if proc.poll() is None:
            try:
                signal_pid_gracefully(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                proc.wait(timeout=3.0)
            except Exception:
                pass

    # Clean up any verified orphan still listening strictly on this heavy lane's own port
    remaining = listener_pids(lane.port, forbidden_ports)
    if remaining:
        for pid in remaining:
            try:
                signal_pid_gracefully(pid, signal.SIGTERM)
            except OSError as exc:
                sys.stderr.write(f"[{log_prefix}] WARNING: SIGTERM pid={pid} on :{lane.port} failed: {exc}\n")
                sys.stderr.flush()
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline and port_open(lane.port):
            time.sleep(0.25)
        if port_open(lane.port):
            still = listener_pids(lane.port, forbidden_ports)
            if still:
                sys.stderr.write(
                    f"[{log_prefix}] WARNING: :{lane.port} still open after {timeout_s:.0f}s SIGTERM; "
                    f"escalating to SIGKILL for pids={still}\n"
                )
                sys.stderr.flush()
                for pid in still:
                    try:
                        signal_pid_gracefully(pid, signal.SIGKILL)
                    except OSError:
                        pass
            end = time.monotonic() + 4.0
            while time.monotonic() < end and port_open(lane.port):
                time.sleep(0.2)

    if port_open(lane.port):
        return False, f"Port :{lane.port} is still occupied after stopping {lane.label}."
    return True, f"Stopped {lane.label} and released :{lane.port}."


def _replace_flag_value(cmd: list[str], flags: tuple[str, ...], value: str) -> bool:
    for flag in flags:
        if flag in cmd:
            idx = cmd.index(flag)
            if idx + 1 < len(cmd):
                cmd[idx + 1] = value
                return True
    return False


def _strip_flag_pair(cmd: list[str], flag: str) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(cmd):
        if cmd[i] == flag and i + 1 < len(cmd):
            i += 2
            continue
        out.append(cmd[i])
        i += 1
    return out


def _format_ctx_arg(ctx_len: int) -> str:
    if ctx_len >= 1024 and ctx_len % 1024 == 0:
        return f"{ctx_len // 1024}k"
    return str(ctx_len)


def _build_start_cmd(lane: MutexLaneConfig, override: dict[str, Any] | None = None) -> list[str]:
    ov = override or {}
    cmd = [os.path.expanduser(part) for part in lane.start_cmd]
    model_path = ov.get("model_path")
    if model_path and cmd:
        expanded = str(expand_path(model_path))
        if lane.engine == "rapid-mlx":
            # `rapid-mlx serve <model> ...` takes the model as a positional argument (no --model flag).
            cmd = _strip_flag_pair(cmd, "--model")
            cmd = _strip_flag_pair(cmd, "--model-path")
            if "serve" in cmd:
                s_idx = cmd.index("serve")
                if s_idx + 1 < len(cmd) and not cmd[s_idx + 1].startswith("-"):
                    cmd[s_idx + 1] = expanded
                else:
                    cmd.insert(s_idx + 1, expanded)
            else:
                cmd.insert(1, expanded)
        elif lane.engine == "omlx":
            model_dir = str(expand_path(resolve_omlx_model_dir(expanded)))
            if not _replace_flag_value(cmd, ("--model-dir",), model_dir):
                cmd.extend(["--model-dir", model_dir])
        elif lane.engine == "strata":
            cmd = _strip_flag_pair(cmd, "--model")
            cmd = _strip_flag_pair(cmd, "--family")
            if not _replace_flag_value(cmd, ("--model-path",), expanded):
                cmd.extend(["--model-path", expanded])
            quant, family = infer_strata_hints(expanded)
            insert_at = cmd.index("--model-path")
            extras: list[str] = []
            if quant:
                extras.extend(["--model", quant])
            if family:
                extras.extend(["--family", family])
            if extras:
                cmd[insert_at:insert_at] = extras
        elif lane.engine == "llama-server":
            entry = str(expand_path(resolve_gguf_entry_file(expanded)))
            if not _replace_flag_value(cmd, ("-m", "--model"), entry):
                cmd.extend(["-m", entry])
        else:
            if not _replace_flag_value(cmd, ("--model-path", "--model-dir", "--model", "-m"), expanded):
                cmd.extend(["--model-path", expanded])

    ctx_raw = ov.get("context_length")
    if ctx_raw and cmd:
        ctx_int = int(ctx_raw)
        if lane.engine == "strata":
            ctx_str = _format_ctx_arg(ctx_int)
            if not _replace_flag_value(cmd, ("--context",), ctx_str):
                cmd.extend(["--context", ctx_str])
        elif lane.engine == "llama-server":
            if not _replace_flag_value(cmd, ("-c", "--ctx-size"), str(ctx_int)):
                cmd.extend(["-c", str(ctx_int)])
        elif lane.engine == "rapid-mlx":
            if not _replace_flag_value(cmd, ("--context-length",), str(ctx_int)):
                cmd.extend(["--context-length", str(ctx_int)])
    return cmd


def _resolve_executable(cmd0: str, path_env: str) -> str:
    if os.sep in cmd0:
        p = Path(cmd0)
        return str(p) if p.is_file() and os.access(p, os.X_OK) else ""
    return shutil.which(cmd0, path=path_env) or ""


def start_lane_process(
    lane: MutexLaneConfig,
    override: dict[str, Any] | None = None,
    *,
    state_dir: Path | None = None,
) -> tuple[bool, subprocess.Popen[Any] | None, str]:
    cmd = _build_start_cmd(lane, override)
    if not cmd:
        return False, None, f"No start_cmd configured for lane '{lane.id}'."
    env = clean_env()
    exe = _resolve_executable(cmd[0], env["PATH"])
    if not exe:
        return (
            False,
            None,
            f"Executable '{cmd[0]}' not found for lane '{lane.id}'. Install it or update start_cmd in config.json.",
        )
    cmd[0] = exe
    log_dir = (state_dir or get_state_dir()) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"lane-{lane.id}.log"
    if override and override.get("model_path"):
        env["MODEL_DIR"] = str(expand_path(override["model_path"]))
    try:
        with open(log_path, "ab") as log_fh:
            log_fh.write(f"\n=== [{now_iso()}] START {lane.id}: {' '.join(cmd)} ===\n".encode("utf-8"))
            log_fh.flush()
            proc = subprocess.Popen(
                cmd,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=env,
                start_new_session=True,
            )
        return True, proc, ""
    except Exception as exc:
        return False, None, f"Failed to start {lane.label}: {exc}"


def probe_lane_models(url: str, timeout: float = 1.0) -> tuple[bool, list[str]]:
    ok, data, _ = http_json(f"{url}/v1/models", timeout=timeout)
    if not ok or not isinstance(data, dict):
        return False, []
    ids = [str(m.get("id")) for m in (data.get("data") or []) if isinstance(m, dict) and m.get("id")]
    return True, ids


@dataclasses.dataclass
class _Waiter:
    target_lane: str
    force: bool
    enqueued_mono: float
    is_manual: bool = False
    event: threading.Event = dataclasses.field(default_factory=threading.Event)
    done: bool = False
    ok: bool = False
    error: str = ""


class MutexLaneSwitcher:
    """Thread-safe mutually exclusive heavy lane switcher with Wait-to-Drain & cooldown lock."""

    def __init__(
        self,
        cfg: SwapBayConfig,
        *,
        start_fn: Callable[..., tuple[bool, Any, str]] | None = None,
        stop_fn: Callable[[str, Any], tuple[bool, str]] | None = None,
        probe_fn: Callable[[str], tuple[bool, list[str]]] | None = None,
        free_mem_fn: Callable[[], float | None] | None = None,
        clock_fn: Callable[[], float] | None = None,
        weights_fn: Callable[[bool], dict[str, Any]] | None = None,
        cache: TTLCache | None = None,
        persist: bool = True,
        memory_settle_max_s: float = 2.0,
        poll_interval_s: float = 0.25,
    ) -> None:
        self._cfg = cfg
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._event_cond = threading.Condition(self._lock)
        self._clock = clock_fn or time.monotonic
        self._cache = cache or TTLCache()
        self._persist = bool(persist and not cfg.demo)
        self._state_dir = get_state_dir(expand_path(cfg.config_path)) if self._persist and cfg.config_path and not cfg.config_path.startswith("demo://") else get_state_dir()
        self._state_path = self._state_dir / "lanes_state.json"
        self._overrides_path = self._state_dir / "model_overrides.json"
        self._memory_settle_max_s = memory_settle_max_s
        self._poll_interval_s = poll_interval_s
        self._free_mem_fn = free_mem_fn
        self._weights_fn = weights_fn

        self._lanes: dict[str, MutexLaneConfig] = {m.id: m for m in cfg.mutex_lanes}
        self._lane_order: list[str] = [m.id for m in cfg.mutex_lanes]
        self._forbidden_ports: frozenset[int] = cfg.forbidden_stop_ports

        self._start_fn = start_fn or self._default_start
        self._stop_fn = stop_fn or self._default_stop
        self._probe_fn = probe_fn or self._default_probe

        saved_ov = read_json_file(self._overrides_path, {}) if self._persist else {}
        self._model_overrides: dict[str, dict[str, Any]] = {
            k: dict(v)
            for k, v in (saved_ov.items() if isinstance(saved_ov, dict) else [])
            if k in self._lanes and isinstance(v, dict)
        }
        saved_state = read_json_file(self._state_path, {}) if self._persist else {}
        saved_active = saved_state.get("active_lane") if isinstance(saved_state, dict) else None
        self._cooldown_s: float = float(cfg.cooldown_s)
        self._default_lane: str = cfg.default_lane if cfg.default_lane in self._lanes else (self._lane_order[0] if self._lane_order else "")
        self._active_lane: str = saved_active if saved_active in self._lanes else self._default_lane

        self._status: str = "ready" if (cfg.demo and self._active_lane) else "idle"
        self._status_message: str = (
            f"{self._lanes[self._active_lane].label} ready"
            if (cfg.demo and self._active_lane)
            else "Standby"
        )
        self._pending_lane: str | None = None
        self._switching: bool = False
        self._last_error: str = ""
        self._rolled_back_to: str = ""
        self._last_switch_mono: float = -1e9
        self._last_switch_at: str = str(saved_state.get("last_switch_at") or "") if isinstance(saved_state, dict) else ""
        self._last_switch_duration_s: float | None = None
        self._served_models: dict[str, list[str]] = {}
        self._last_live_mono: dict[str, float] = {}
        if cfg.demo and self._active_lane:
            self._served_models[self._active_lane] = [f"{self._active_lane}-demo"]
            self._last_live_mono[self._active_lane] = self._clock()
        self._procs: dict[str, Any] = {}
        self._in_flight: dict[str, int] = {lid: 0 for lid in self._lane_order}
        self._waiters: list[_Waiter] = []
        self._history: collections.deque[dict[str, Any]] = collections.deque(maxlen=40)
        self._event_seq: int = 0
        self._cooldown_timer_running: bool = False

    def _default_start(self, lane_id: str, override: dict[str, Any] | None = None) -> tuple[bool, Any, str]:
        return start_lane_process(self._lanes[lane_id], override, state_dir=self._state_dir)

    def _default_stop(self, lane_id: str, proc: Any) -> tuple[bool, str]:
        return stop_lane_process(self._lanes[lane_id], proc, forbidden_ports=self._forbidden_ports)

    def _default_probe(self, lane_id: str) -> tuple[bool, list[str]]:
        return probe_lane_models(self._lanes[lane_id].url, timeout=1.1)

    @property
    def forbidden_stop_ports(self) -> frozenset[int]:
        return self._forbidden_ports

    def get_lane(self, lane_id: str) -> MutexLaneConfig | None:
        return self._lanes.get(lane_id)

    def get_lane_ids(self) -> list[str]:
        return list(self._lane_order)

    def get_active_lane_id(self) -> str:
        with self._lock:
            return self._active_lane

    def get_status(self) -> str:
        with self._lock:
            return self._status

    def _bump_event(self) -> None:
        self._event_seq += 1
        self._event_cond.notify_all()

    def _save_state(self) -> None:
        if not self._persist:
            return
        try:
            write_json_atomic(
                self._state_path,
                {
                    "active_lane": self._active_lane,
                    "status": self._status,
                    "last_switch_at": self._last_switch_at,
                    "last_switch_duration_s": self._last_switch_duration_s,
                    "last_error": self._last_error,
                    "updated_at": now_iso(),
                },
            )
        except Exception:
            pass

    def _save_overrides(self) -> None:
        if not self._persist:
            return
        try:
            write_json_atomic(self._overrides_path, self._model_overrides)
        except Exception:
            pass

    def _cooldown_remaining(self) -> float:
        if self._last_switch_mono < -1e8 or self._cooldown_s <= 0:
            return 0.0
        return round(max(0.0, (self._last_switch_mono + self._cooldown_s) - self._clock()), 1)

    def _total_in_flight(self) -> int:
        return sum(self._in_flight.values())

    def _is_protected_model(self, model_id: str) -> bool:
        low = (model_id or "").strip().lower()
        if not low:
            return False
        if low in self._cfg.protected_model_ids:
            return True
        for p in self._cfg.protected_lanes:
            if p.model_id and p.model_id.lower() in low:
                return True
        return False

    def resolve_lane_for_model(self, model_id: str) -> str | None:
        mid = (model_id or "").strip()
        if not mid or self._is_protected_model(mid):
            return None
        low = mid.lower()
        for lid in self._lane_order:
            lane = self._lanes[lid]
            if low == lid.lower() or low == lane.model_id.lower() or low in {a.lower() for a in lane.aliases}:
                return lid
        return None

    def served_model_id(self, lane_id: str) -> str:
        lane = self._lanes[lane_id]
        with self._lock:
            cached = self._served_models.get(lane_id) or []
            if cached:
                return cached[0]
        ok, ids = self._probe_fn(lane_id)
        if ok and ids:
            with self._lock:
                self._served_models[lane_id] = ids
            return ids[0]
        return lane.model_id

    def reconcile_on_startup(self) -> dict[str, Any]:
        """Adopt whichever configured heavy lane is already online without restarting it."""
        if not self._lane_order:
            return self.snapshot()
        online: list[tuple[str, list[str]]] = []
        for lid in self._lane_order:
            ok, ids = self._probe_fn(lid)
            if ok:
                online.append((lid, ids))
        with self._lock:
            if online:
                chosen_lid, chosen_ids = online[0]
                for lid, ids in online:
                    if lid == self._active_lane:
                        chosen_lid, chosen_ids = lid, ids
                        break
                    if lid == self._default_lane:
                        chosen_lid, chosen_ids = lid, ids
                self._active_lane = chosen_lid
                self._served_models[chosen_lid] = chosen_ids
                self._last_live_mono[chosen_lid] = self._clock()
                self._status = "ready"
                lane = self._lanes[chosen_lid]
                self._status_message = f"{lane.label} ready (adopted :{lane.port})"
                self._last_error = ""
            else:
                self._status = "idle"
                lane = self._lanes[self._active_lane]
                self._status_message = f"{lane.label} selected (starts on demand at :{lane.port})"
            self._save_state()
            self._bump_event()
        return self.snapshot()

    def _is_lane_live(self, lane_id: str) -> bool:
        ok, ids = self._probe_fn(lane_id)
        if ok:
            with self._lock:
                self._served_models[lane_id] = ids
                self._last_live_mono[lane_id] = self._clock()
            return True
        with self._lock:
            self._last_live_mono.pop(lane_id, None)
        return False

    def _wait_memory_settle(self) -> tuple[float | None, float | None]:
        if self._free_mem_fn is None or self._memory_settle_max_s <= 0:
            return None, None
        before = self._free_mem_fn()
        last = before
        deadline = self._clock() + self._memory_settle_max_s
        stable_rounds = 0
        while self._clock() < deadline:
            time.sleep(min(0.25, max(0.05, deadline - self._clock())))
            cur = self._free_mem_fn()
            if cur is None:
                break
            if last is not None and abs(cur - last) < 0.5:
                stable_rounds += 1
                if stable_rounds >= 2:
                    last = cur
                    break
            else:
                stable_rounds = 0
            last = cur
        return before, last

    def _maybe_start_transition_locked(self, target_lane: str, force: bool, reason: str) -> None:
        if self._switching:
            return
        self._switching = True
        self._pending_lane = target_lane
        self._rolled_back_to = ""
        if self._total_in_flight() > 0:
            self._status = "draining"
            self._status_message = "Waiting for active reply to finish before switching"
        else:
            self._status = "stopping"
            self._status_message = f"Preparing switch to {self._lanes[target_lane].label}..."
        self._bump_event()
        threading.Thread(
            target=self._run_transition,
            args=(target_lane, force, reason),
            name=f"swapbay-switch-{target_lane}",
            daemon=True,
        ).start()

    def _schedule_cooldown_wakeup_locked(self) -> None:
        if self._cooldown_timer_running:
            return
        if self._cooldown_remaining() <= 0:
            return
        self._cooldown_timer_running = True

        def _loop() -> None:
            while True:
                with self._lock:
                    rem = self._cooldown_remaining()
                    pending = [w for w in self._waiters if not w.done and w.target_lane != self._active_lane]
                    if not pending or self._switching:
                        self._cooldown_timer_running = False
                        return
                    if rem <= 0:
                        self._cooldown_timer_running = False
                        self._maybe_start_transition_locked(pending[0].target_lane, False, "cooldown elapsed")
                        return
                    self._cond.wait(timeout=min(0.5, rem))

        threading.Thread(target=_loop, name="swapbay-cooldown", daemon=True).start()

    def _resolve_waiters_locked(self, lane_id: str, ok: bool, error: str = "") -> None:
        keep: list[_Waiter] = []
        for w in self._waiters:
            if not w.done and w.target_lane == lane_id:
                w.done = True
                w.ok = ok
                w.error = error
                w.event.set()
            elif not w.done:
                keep.append(w)
        self._waiters = keep

    def _promote_next_waiter_locked(self) -> None:
        if self._switching:
            return
        pending = [w for w in self._waiters if not w.done and w.target_lane != self._active_lane]
        if not pending:
            return
        nxt = pending[0]
        if nxt.force or self._cooldown_remaining() <= 0:
            self._maybe_start_transition_locked(nxt.target_lane, nxt.force, "queued switch")
        else:
            self._schedule_cooldown_wakeup_locked()

    def _run_transition(self, target_lane: str, force: bool, reason: str) -> None:
        t0 = self._clock()
        target_spec = self._lanes[target_lane]

        with self._lock:
            old_lane = self._active_lane
            old_spec = self._lanes[old_lane]
            while self._total_in_flight() > 0:
                self._status = "draining"
                self._status_message = "Waiting for active reply to finish before switching"
                self._bump_event()
                self._cond.wait(timeout=0.35)

            self._status = "stopping"
            self._pending_lane = target_lane
            self._status_message = f"Stopping {old_spec.label} (:{old_spec.port})..."
            self._bump_event()

        stop_errors: list[str] = []
        for lid in self._lane_order:
            if lid == target_lane:
                continue
            lane_obj = self._lanes[lid]
            if lane_obj.port in self._forbidden_ports:
                stop_errors.append(f"Refusing to stop protected port :{lane_obj.port}")
                continue
            with self._lock:
                proc_obj = self._procs.pop(lid, None)
                self._last_live_mono.pop(lid, None)
            if lid == old_lane or proc_obj is not None or self._is_lane_live(lid):
                ok_s, msg_s = self._stop_fn(lid, proc_obj)
                if not ok_s:
                    stop_errors.append(msg_s)

        if stop_errors:
            err_msg = "; ".join(stop_errors)
            with self._lock:
                self._switching = False
                self._pending_lane = None
                self._status = "error"
                self._last_error = err_msg
                self._status_message = f"Failed to stop previous bay: {err_msg}"
                self._history.appendleft(
                    {
                        "ts": now_iso(),
                        "from": old_lane,
                        "to": target_lane,
                        "ok": False,
                        "force": force,
                        "reason": reason,
                        "duration_s": round(self._clock() - t0, 2),
                        "error": err_msg,
                    }
                )
                self._resolve_waiters_locked(target_lane, False, err_msg)
                self._bump_event()
                self._cond.notify_all()
            return

        mem_before, mem_after = self._wait_memory_settle()

        with self._lock:
            self._status = "starting"
            self._status_message = f"Starting {target_spec.label} (:{target_spec.port})..."
            self._bump_event()

        already_live = self._is_lane_live(target_lane)
        new_proc = None
        start_ok = already_live
        start_err = ""
        if not already_live:
            with self._lock:
                target_ov = dict(self._model_overrides.get(target_lane) or {})
            try:
                start_ok, new_proc, start_err = self._start_fn(target_lane, target_ov) if target_ov else self._start_fn(target_lane)
            except TypeError:
                start_ok, new_proc, start_err = self._start_fn(target_lane)
            if start_ok:
                deadline = self._clock() + max(1.0, target_spec.start_timeout_s)
                ready = False
                while self._clock() < deadline:
                    if new_proc is not None and hasattr(new_proc, "poll") and new_proc.poll() is not None:
                        start_err = f"{target_spec.label} exited early (code={new_proc.returncode})"
                        break
                    ok_p, ids = self._probe_fn(target_lane)
                    if ok_p:
                        with self._lock:
                            self._served_models[target_lane] = ids
                            self._last_live_mono[target_lane] = self._clock()
                        ready = True
                        break
                    time.sleep(self._poll_interval_s)
                if not ready and not start_err:
                    start_err = f"Timed out waiting for {target_spec.label} (:{target_spec.port}/v1/models)"
                    self._stop_fn(target_lane, new_proc)
                start_ok = ready

        dur_s = round(self._clock() - t0, 2)
        if start_ok:
            with self._lock:
                if new_proc is not None:
                    self._procs[target_lane] = new_proc
                self._active_lane = target_lane
                self._pending_lane = None
                self._switching = False
                self._status = "ready"
                self._last_error = ""
                self._rolled_back_to = ""
                self._last_switch_mono = self._clock()
                self._last_switch_at = now_iso()
                self._last_switch_duration_s = dur_s
                self._status_message = (
                    f"{target_spec.label} ready"
                    + (" · Memory tight — switch back when done" if target_spec.mem_tight else "")
                )
                self._history.appendleft(
                    {
                        "ts": self._last_switch_at,
                        "from": old_lane,
                        "to": target_lane,
                        "ok": True,
                        "force": force,
                        "reason": reason,
                        "duration_s": dur_s,
                        "mem_before_gb": mem_before,
                        "mem_after_gb": mem_after,
                        "error": "",
                    }
                )
                self._save_state()
                self._cache.invalidate("sched:")
                self._resolve_waiters_locked(target_lane, True, "")
                self._promote_next_waiter_locked()
                self._bump_event()
                self._cond.notify_all()
            return

        # Automatic rollback to previous bay
        rollback_note = ""
        rolled_back_ok = False
        if old_lane != target_lane:
            rb_ok, rb_proc, rb_err = self._start_fn(old_lane)
            if rb_ok:
                rb_deadline = self._clock() + min(60.0, max(1.0, old_spec.start_timeout_s))
                while self._clock() < rb_deadline:
                    if rb_proc is not None and hasattr(rb_proc, "poll") and rb_proc.poll() is not None:
                        break
                    ok_rb, rb_ids = self._probe_fn(old_lane)
                    if ok_rb:
                        with self._lock:
                            if rb_proc is not None:
                                self._procs[old_lane] = rb_proc
                            self._served_models[old_lane] = rb_ids
                            self._last_live_mono[old_lane] = self._clock()
                        rolled_back_ok = True
                        break
                    time.sleep(self._poll_interval_s)
            rollback_note = (
                f" (rolled back to {old_spec.label})"
                if rolled_back_ok
                else f" (rollback to {old_spec.label} failed: {rb_err or 'timeout'})"
            )

        full_err = f"{start_err}{rollback_note}"
        with self._lock:
            self._switching = False
            self._pending_lane = None
            self._status = "error"
            self._last_error = full_err
            self._rolled_back_to = old_lane if rolled_back_ok else ""
            self._active_lane = old_lane
            self._status_message = f"Switch to {target_spec.label} failed{rollback_note}"
            self._history.appendleft(
                {
                    "ts": now_iso(),
                    "from": old_lane,
                    "to": target_lane,
                    "ok": False,
                    "force": force,
                    "reason": reason,
                    "duration_s": dur_s,
                    "rolled_back_to": old_lane if rolled_back_ok else "",
                    "error": full_err,
                }
            )
            self._save_state()
            self._resolve_waiters_locked(target_lane, False, full_err)
            if rolled_back_ok:
                self._resolve_waiters_locked(old_lane, True, "")
            self._promote_next_waiter_locked()
            self._bump_event()
            self._cond.notify_all()

    def request_switch(
        self,
        target_lane: str,
        *,
        force: bool = False,
        wait: bool = False,
        timeout_s: float = 180.0,
        reason: str = "manual switch",
    ) -> tuple[int, dict[str, Any]]:
        lid = (target_lane or "").strip()
        if lid not in self._lanes:
            opts = " | ".join(self._lane_order) or "none configured"
            return 400, {"ok": False, "error": f"Unknown lane '{lid}'. Available: {opts}"}

        with self._lock:
            same_active = lid == self._active_lane and not self._switching
        already_live = self._is_lane_live(lid) if same_active else False

        waiter: _Waiter | None = None
        with self._lock:
            if lid == self._active_lane and not self._switching and already_live:
                self._status = "ready"
                self._status_message = f"{self._lanes[lid].label} ready"
                self._bump_event()
                return 200, {
                    "ok": True,
                    "already_active": True,
                    "message": f"{self._lanes[lid].label} is already active.",
                    "state": self.snapshot(),
                }

            if lid == self._active_lane and not self._switching:
                waiter = _Waiter(target_lane=lid, force=True, enqueued_mono=self._clock(), is_manual=True)
                self._waiters.append(waiter)
                self._maybe_start_transition_locked(lid, True, reason)
            else:
                cd_rem = self._cooldown_remaining()
                if not force and cd_rem > 0 and not self._switching:
                    waiter = _Waiter(target_lane=lid, force=False, enqueued_mono=self._clock(), is_manual=True)
                    self._waiters.append(waiter)
                    self._schedule_cooldown_wakeup_locked()
                    self._bump_event()
                    if not wait:
                        return 202, {
                            "ok": True,
                            "queued": True,
                            "cooldown_active": True,
                            "cooldown_remaining_s": cd_rem,
                            "message": f"Cooldown lock active ({int(round(cd_rem))}s remaining). Queued switch to {self._lanes[lid].label}; pass force=true to override.",
                            "state": self.snapshot(),
                        }
                else:
                    waiter = _Waiter(target_lane=lid, force=force, enqueued_mono=self._clock(), is_manual=True)
                    self._waiters.append(waiter)
                    if not self._switching:
                        self._maybe_start_transition_locked(lid, force, reason)
                    else:
                        self._bump_event()

        if wait and waiter is not None:
            done = waiter.event.wait(timeout=timeout_s)
            snap = self.snapshot()
            if not done:
                return 504, {"ok": False, "error": f"Timed out switching to {self._lanes[lid].label}.", "state": snap}
            if not waiter.ok:
                return 500, {"ok": False, "error": waiter.error or "Switch failed.", "state": snap}
            return 200, {"ok": True, "message": f"Switched to {self._lanes[lid].label}.", "state": snap}

        snap = self.snapshot()
        msg = (
            "Waiting for active reply to finish before switching"
            if snap["status"] == "draining"
            else f"Switching to {self._lanes[lid].label}..."
        )
        return 202, {"ok": True, "accepted": True, "message": msg, "state": snap}

    def acquire_lane(
        self,
        target_lane: str,
        *,
        timeout_s: float = 300.0,
        on_wait: Callable[[str], None] | None = None,
    ) -> tuple[bool, str, bool]:
        if target_lane not in self._lanes:
            return False, f"Unknown lane '{target_lane}'", False

        waited = False
        waiter: _Waiter | None = None
        last_note = ""
        deadline = self._clock() + timeout_s

        while True:
            need_probe = False
            with self._lock:
                if target_lane == self._active_lane and not self._switching and self._pending_lane is None:
                    last_live = self._last_live_mono.get(target_lane, -1e9)
                    if self._status == "ready" and (self._clock() - last_live) < 15.0:
                        self._in_flight[target_lane] += 1
                        self._bump_event()
                        return True, "", waited
                    need_probe = True

            if need_probe:
                live = self._is_lane_live(target_lane)
                with self._lock:
                    if live and target_lane == self._active_lane and not self._switching and self._pending_lane is None:
                        self._in_flight[target_lane] += 1
                        if self._status == "idle":
                            self._status = "ready"
                        self._bump_event()
                        return True, "", waited

            with self._lock:
                if target_lane == self._active_lane and not self._switching and self._pending_lane is None:
                    if waiter is None:
                        waiter = _Waiter(target_lane=target_lane, force=True, enqueued_mono=self._clock())
                        self._waiters.append(waiter)
                    self._maybe_start_transition_locked(target_lane, True, "on-demand boot")
                    waited = True
                else:
                    if waiter is None:
                        waiter = _Waiter(target_lane=target_lane, force=False, enqueued_mono=self._clock())
                        self._waiters.append(waiter)
                    waited = True
                    cd_rem = self._cooldown_remaining()
                    if target_lane != self._active_lane and not self._switching:
                        if cd_rem <= 0:
                            self._maybe_start_transition_locked(target_lane, False, "auto switch")
                        else:
                            self._schedule_cooldown_wakeup_locked()
                            note = f"Cooldown lock {int(round(cd_rem))}s left; switching to {self._lanes[target_lane].label} next"
                            if on_wait and note != last_note:
                                last_note = note
                                on_wait(note)
                    elif self._status == "draining":
                        note = "Waiting for active reply to finish before switching"
                        if on_wait and note != last_note:
                            last_note = note
                            on_wait(note)
                    elif self._status in ("stopping", "starting"):
                        note = self._status_message
                        if on_wait and note != last_note:
                            last_note = note
                            on_wait(note)

                if waiter.done:
                    if not waiter.ok:
                        return False, waiter.error or "Switch failed", waited
                    waiter = None
                    continue

            rem_t = deadline - self._clock()
            if rem_t <= 0:
                with self._lock:
                    if waiter in self._waiters:
                        self._waiters.remove(waiter)
                return False, f"Timed out waiting for lane {self._lanes[target_lane].label}", waited

            waiter.event.wait(timeout=min(0.4, rem_t))
            if on_wait:
                with self._lock:
                    note = (
                        f"Cooldown lock {int(round(self._cooldown_remaining()))}s left; queued"
                        if self._cooldown_remaining() > 0 and target_lane != self._active_lane and not self._switching
                        else self._status_message
                    )
                if note and note != last_note:
                    last_note = note
                    on_wait(note)

    def release_lane(self, lane_id: str) -> None:
        with self._lock:
            cur = self._in_flight.get(lane_id, 0)
            if cur > 0:
                self._in_flight[lane_id] = cur - 1
            if self._total_in_flight() == 0:
                self._cond.notify_all()
            self._bump_event()

    def begin_in_flight_for_test(self, lane_id: str) -> None:
        """Increment in-flight counter safely (used by tests and demo drain verification)."""
        with self._lock:
            if lane_id in self._in_flight:
                self._in_flight[lane_id] += 1
                self._bump_event()

    def assign_model(
        self,
        lane_id: str,
        *,
        model_path: str = "",
        context_length: int | None = None,
        reset: bool = False,
        weights_scan: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        lid = (lane_id or "").strip()
        if lid not in self._lanes:
            opts = " | ".join(self._lane_order) or "none"
            return 400, {"ok": False, "error": f"Unknown lane '{lid}'. Available: {opts}"}

        lane = self._lanes[lid]
        if reset:
            with self._lock:
                self._model_overrides.pop(lid, None)
                self._bump_event()
            self._save_overrides()
            return 200, {
                "ok": True,
                "lane": lid,
                "reset": True,
                "message": f"Reset {lane.label} to its default weight ({Path(lane.model_path).name}).",
                "state": self.snapshot(),
            }

        raw_path = (model_path or "").strip()
        if not raw_path:
            return 400, {"ok": False, "error": "Missing model_path."}

        if self._is_protected_model(raw_path):
            return 403, {
                "ok": False,
                "blocked": True,
                "error": "Blocked: protected realtime/embedding models cannot be mounted into a heavy mutex bay.",
            }

        scan = weights_scan
        if scan is None:
            if self._weights_fn is not None:
                scan = self._weights_fn(True)
            else:
                scan = scan_local_weights(
                    weight_dirs=self._cfg.weight_dirs,
                    include_ollama_api=False,
                    protected_ids=self._cfg.protected_model_ids,
                )

        def _norm(p: str) -> str:
            return str(expand_path(p)) if not p.startswith("ollama://") else p

        target_norm = _norm(raw_path)
        matched = next(
            (w for w in (scan.get("weights") or []) if w.get("path") == raw_path or _norm(str(w.get("path") or "")) == target_norm),
            None,
        )
        if matched is None:
            return 404, {"ok": False, "error": f"Weight not found in managed directories: {raw_path}"}

        if matched.get("protected"):
            return 403, {
                "ok": False,
                "blocked": True,
                "error": f"Blocked: {matched.get('display_name')} is a protected lane weight and cannot be mounted into a heavy mutex bay.",
            }

        expected_fmt = lane.format.lower()
        actual_fmt = str(matched.get("format") or "").lower()
        if expected_fmt in ("mlx", "gguf") and actual_fmt != expected_fmt:
            return 400, {
                "ok": False,
                "error": f"Format mismatch: {lane.label} expects {expected_fmt.upper()}, got {actual_fmt.upper()}.",
            }

        ov: dict[str, Any] = {
            "model_path": matched["path"],
            "display_name": matched["display_name"],
            "format": actual_fmt,
            "size_gb": matched.get("size_gb"),
            "updated_at": now_iso(),
        }
        if context_length is not None:
            try:
                ctx_int = int(context_length)
                if 4096 <= ctx_int <= 2097152:
                    ov["context_length"] = ctx_int
            except (TypeError, ValueError):
                return 400, {"ok": False, "error": "context_length must be an integer."}

        with self._lock:
            self._model_overrides[lid] = ov
            self._bump_event()
        self._save_overrides()
        return 200, {
            "ok": True,
            "lane": lid,
            "override": ov,
            "message": f"Mounted {matched['display_name']} onto {lane.label} (applies on next switch/start).",
            "state": self.snapshot(),
        }

    def wait_for_event(self, last_seq: int, timeout_s: float = 15.0) -> tuple[int, dict[str, Any]]:
        with self._lock:
            if self._event_seq == last_seq:
                self._event_cond.wait(timeout=timeout_s)
            return self._event_seq, self.snapshot()

    def list_openai_models(self) -> list[dict[str, Any]]:
        with self._lock:
            active = self._active_lane
        items: list[dict[str, Any]] = []
        for lid in self._lane_order:
            lane = self._lanes[lid]
            items.append(
                {
                    "id": lane.model_id,
                    "object": "model",
                    "owned_by": lane.engine,
                    "lane_id": lane.id,
                    "active": lid == active,
                    "context_length": lane.context_length,
                    "max_tokens": lane.max_tokens,
                    "description": f"{lane.label} · {lane.subtitle}",
                }
            )
        return items

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            cd_rem = self._cooldown_remaining()
            in_flight_total = self._total_in_flight()
            queued_count = sum(1 for w in self._waiters if not w.done)
            queued_by_lane: dict[str, int] = {lid: 0 for lid in self._lane_order}
            for w in self._waiters:
                if not w.done:
                    queued_by_lane[w.target_lane] = queued_by_lane.get(w.target_lane, 0) + 1
            active_lane = self._lanes.get(self._active_lane)
            pending_obj = self._lanes.get(self._pending_lane) if self._pending_lane else None
            lanes_out: list[dict[str, Any]] = []
            for lid in self._lane_order:
                lane = self._lanes[lid]
                d = lane.to_dict()
                ov = self._model_overrides.get(lid) or {}
                d["is_active"] = lid == self._active_lane
                d["is_pending"] = lid == self._pending_lane
                d["in_flight"] = self._in_flight.get(lid, 0)
                d["queued"] = queued_by_lane.get(lid, 0)
                d["served_models"] = list(self._served_models.get(lid) or [])
                d["default_model_path"] = compact_home(lane.model_path) if lane.model_path else ""
                d["default_model_name"] = Path(lane.model_path).name if lane.model_path else lane.model_id
                d["is_overridden"] = bool(ov.get("model_path"))
                d["active_model_path"] = str(ov.get("model_path") or d["default_model_path"])
                d["active_model_name"] = str(ov.get("display_name") or d["default_model_name"])
                if ov.get("context_length"):
                    cv = int(ov["context_length"])
                    d["context_length"] = cv
                    d["context_label"] = "1M" if cv == 1048576 else f"{cv // 1024}K" if cv % 1024 == 0 else str(cv)
                lanes_out.append(d)

            mem_tight = bool((active_lane and active_lane.mem_tight) or (pending_obj and pending_obj.mem_tight))
            return {
                "ts": now_iso(),
                "demo": self._cfg.demo,
                "active_lane": self._active_lane,
                "active_label": active_lane.label if active_lane else "",
                "active_model_id": active_lane.model_id if active_lane else "",
                "active_port": active_lane.port if active_lane else 0,
                "default_lane": self._default_lane,
                "status": self._status,
                "status_message": self._status_message,
                "pending_lane": self._pending_lane,
                "in_flight": in_flight_total,
                "queued": queued_count,
                "cooldown_s": self._cooldown_s,
                "cooldown_remaining_s": cd_rem,
                "memory_tight": mem_tight,
                "memory_gb": self._cfg.memory_gb,
                "free_memory_gb": self._free_mem_fn() if self._free_mem_fn else None,
                "last_error": self._last_error,
                "rolled_back_to": self._rolled_back_to,
                "last_switch_at": self._last_switch_at,
                "last_switch_duration_s": self._last_switch_duration_s,
                "forbidden_stop_ports": sorted(self._forbidden_ports),
                "protected_lanes": [p.to_dict() for p in self._cfg.protected_lanes],
                "lanes": lanes_out,
                "history": list(self._history)[:20],
            }
