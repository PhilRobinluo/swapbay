"""Zero-dependency shared helpers for SwapBay."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def compact_home(path: str | Path) -> str:
    """Replace the current user's home prefix with `~` for portable configs and display."""
    raw = str(path)
    home = str(Path.home())
    if raw == home:
        return "~"
    if raw.startswith(home + os.sep):
        return "~" + raw[len(home):]
    return raw


def expand_path(path: str | Path) -> Path:
    return Path(os.path.expanduser(str(path)))


def format_gib(size_bytes: int | float | None) -> float | None:
    if size_bytes is None or size_bytes < 0:
        return None
    return round(float(size_bytes) / (1024 ** 3), 1)


def entry_size_bytes(path: Path, max_depth: int = 2) -> int:
    """Compute approximate disk size of a file or model directory without following external symlinks."""
    total = 0
    try:
        if path.is_file() or path.is_symlink():
            return path.stat().st_size if path.exists() else 0
        if not path.is_dir():
            return 0
        stack: list[tuple[Path, int]] = [(path, 0)]
        seen_inodes: set[tuple[int, int]] = set()
        while stack:
            cur, depth = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for ent in it:
                        try:
                            if ent.is_file(follow_symlinks=False):
                                st = ent.stat(follow_symlinks=False)
                                key = (st.st_dev, st.st_ino)
                                if key not in seen_inodes:
                                    seen_inodes.add(key)
                                    total += st.st_size
                            elif ent.is_dir(follow_symlinks=False) and depth < max_depth:
                                stack.append((Path(ent.path), depth + 1))
                        except OSError:
                            continue
            except OSError:
                continue
    except OSError:
        return 0
    return total


def clean_env() -> dict[str, str]:
    """Return a subprocess environment stripped of HTTP proxies and augmented with standard macOS tool paths."""
    env = os.environ.copy()
    for key in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env.pop(key, None)
    home = str(Path.home())
    extra_parts = [
        f"{home}/.local/bin",
        f"{home}/bin",
        f"{home}/.lmstudio/bin",
        f"{home}/.opencode/bin",
        f"{home}/.omlx/bin",
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ]
    existing = env.get("PATH", "")
    merged = ":".join(extra_parts) + (f":{existing}" if existing else "")
    env["PATH"] = merged
    env["NO_PROXY"] = "127.0.0.1,localhost,::1"
    env["no_proxy"] = "127.0.0.1,localhost,::1"
    return env


def resolve_lsof_bin() -> str:
    found = shutil.which("lsof", path=clean_env()["PATH"])
    if found:
        return found
    for cand in ("/usr/sbin/lsof", "/usr/bin/lsof", "/sbin/lsof"):
        if Path(cand).exists():
            return cand
    return "lsof"


def run_cmd(cmd: list[str], *, timeout: float = 10.0, env: dict[str, str] | None = None) -> tuple[bool, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            env=env or clean_env(),
            check=False,
        )
        return proc.returncode == 0, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired:
        return False, "", f"timeout after {timeout}s"
    except OSError as exc:
        return False, "", str(exc)


def http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 3.0,
    headers: dict[str, str] | None = None,
) -> tuple[bool, Any, str]:
    """Perform a proxy-free HTTP request expecting JSON."""
    data: bytes | None = None
    req_headers = {"Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            if not raw.strip():
                return True, {}, ""
            return True, json.loads(raw), ""
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        return False, None, f"HTTP {exc.code}: {body or exc.reason}"
    except Exception as exc:
        return False, None, str(exc)


def read_json_file(path: Path, default: Any = None) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json_atomic(path: Path, data: Any, *, mode: int | None = None) -> None:
    file_mode = mode if mode is not None else 0o600
    if mode is None and path.exists():
        try:
            file_mode = path.stat().st_mode & 0o777
        except OSError:
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.swapbay-tmp-{os.getpid()}-{threading.get_ident()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, file_mode)
    except OSError:
        pass
    os.replace(tmp, path)


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class TTLCache:
    """Thread-safe tiny TTL cache with prefix invalidation."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._store: dict[str, tuple[float, Any]] = {}

    def get_or_compute(
        self,
        key: str,
        ttl_s: float,
        fn: Callable[[], Any],
        *,
        force: bool = False,
    ) -> Any:
        now = time.monotonic()
        if not force:
            with self._lock:
                hit = self._store.get(key)
                if hit is not None and (now - hit[0]) < ttl_s:
                    return hit[1]
        val = fn()
        with self._lock:
            self._store[key] = (time.monotonic(), val)
        return val

    def invalidate(self, prefix: str = "") -> None:
        with self._lock:
            if not prefix:
                self._store.clear()
                return
            for k in [key for key in self._store if key.startswith(prefix)]:
                self._store.pop(k, None)
