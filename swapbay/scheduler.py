"""P0-P3 Priority Lease Scheduler and strict passthrough OpenAI `/v1` reverse proxy."""

from __future__ import annotations

import collections
import dataclasses
import http.client
import json
import threading
import time
import urllib.parse
import uuid
from typing import Any

from .config import SwapBayConfig, is_protected_weight_name
from .switcher import MutexLaneSwitcher
from .utils import http_json, now_iso

PRIORITY_META: dict[str, tuple[int, str, str]] = {
    "realtime": (0, "P0 · Realtime", "Protected voice, embeddings, and live bypass (zero heavy queue)"),
    "interactive": (1, "P1 · Interactive", "Foreground chat & IDE edits (preempts waiting batch tasks)"),
    "hook": (2, "P2 · Hook Shield", "Tiny classifier/router calls rerouted to protected fast lane"),
    "batch": (3, "P3 · Batch", "Background audits and long tasks (yields to foreground)"),
}

PASSTHROUGH_SAMPLING_KEYS = (
    "temperature",
    "top_p",
    "top_k",
    "min_p",
    "presence_penalty",
    "frequency_penalty",
    "repetition_penalty",
    "reasoning_effort",
    "tools",
    "tool_choice",
    "parallel_tool_calls",
    "response_format",
    "max_tokens",
    "max_completion_tokens",
    "stop",
    "seed",
    "logprobs",
    "top_logprobs",
    "n",
)


@dataclasses.dataclass
class LeaseTicket:
    request_id: str
    seq: int
    lane: str  # "fast" | "heavy"
    priority: str
    priority_rank: int
    client: str
    requested_model: str
    effective_model: str
    backend_name: str
    backend_url: str
    msg_count: int
    max_tokens: int | None
    stream: bool
    created_mono: float
    created_at: str
    state: str = "queued"
    started_mono: float | None = None
    finished_mono: float | None = None
    first_token_mono: float | None = None
    queue_wait_s: float = 0.0
    ttft_s: float | None = None
    elapsed_s: float = 0.0
    tokens_out: int = 0
    tps: float | None = None
    rerouted_reason: str = ""
    error: str = ""
    cancelled: bool = False
    target_lane: str = ""

    def to_dict(self, queue_pos: int = 0) -> dict[str, Any]:
        now_m = time.monotonic()
        q_wait = self.queue_wait_s if self.state != "queued" else round(max(0.0, now_m - self.created_mono), 1)
        run_s = 0.0
        if self.state == "active" and self.started_mono is not None:
            run_s = round(max(0.0, now_m - self.started_mono), 1)
        elif self.finished_mono is not None and self.started_mono is not None:
            run_s = round(max(0.0, self.finished_mono - self.started_mono), 2)
        return {
            "request_id": self.request_id,
            "lane": self.lane,
            "priority": self.priority,
            "priority_label": PRIORITY_META.get(self.priority, (3, self.priority, ""))[1],
            "priority_rank": self.priority_rank,
            "client": self.client,
            "requested_model": self.requested_model,
            "effective_model": self.effective_model,
            "backend_name": self.backend_name,
            "msg_count": self.msg_count,
            "max_tokens": self.max_tokens,
            "stream": self.stream,
            "created_at": self.created_at,
            "state": self.state,
            "queue_position": queue_pos,
            "queue_wait_s": round(q_wait, 2),
            "running_s": run_s,
            "ttft_s": self.ttft_s,
            "elapsed_s": self.elapsed_s,
            "tokens_out": self.tokens_out,
            "tps": self.tps,
            "rerouted_reason": self.rerouted_reason,
            "error": self.error,
            "target_lane": self.target_lane,
        }


class PriorityLeaseScheduler:
    """Thread-safe P0-P3 priority lease scheduler fronting SwapBay's local engines."""

    def __init__(
        self,
        cfg: SwapBayConfig,
        switcher: MutexLaneSwitcher,
        *,
        initial_history: list[dict[str, Any]] | None = None,
    ) -> None:
        self._cfg = cfg
        self._switcher = switcher
        self._cond = threading.Condition()
        self._seq = 0
        self._active_heavy: dict[str, LeaseTicket] = {}
        self._active_fast: dict[str, LeaseTicket] = {}
        self._waiting_heavy: list[LeaseTicket] = []
        self._waiting_fast: list[LeaseTicket] = []
        self._history: collections.deque[dict[str, Any]] = collections.deque(maxlen=60)
        if initial_history:
            for item in initial_history:
                self._history.append(item)
        self._stats = {
            "total_requests": len(initial_history or []),
            "completed": sum(1 for x in (initial_history or []) if x.get("state") == "done"),
            "cancelled": 0,
            "errors": 0,
            "hook_rerouted": sum(1 for x in (initial_history or []) if x.get("rerouted_reason")),
            "interactive_preemptions": 0,
        }
        self._sched_cfg = {
            "heavy_max_concurrent": 1,
            "fast_max_concurrent": 2,
            "hook_shield_enabled": bool(cfg.hook_shield_enabled),
            "max_queue_wait_s": int(cfg.max_queue_wait_s),
        }

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._cond:
            if "heavy_max_concurrent" in patch:
                self._sched_cfg["heavy_max_concurrent"] = max(1, min(8, int(patch["heavy_max_concurrent"])))
            if "fast_max_concurrent" in patch:
                self._sched_cfg["fast_max_concurrent"] = max(1, min(8, int(patch["fast_max_concurrent"])))
            if "hook_shield_enabled" in patch:
                self._sched_cfg["hook_shield_enabled"] = bool(patch["hook_shield_enabled"])
            if "max_queue_wait_s" in patch:
                self._sched_cfg["max_queue_wait_s"] = max(30, min(3600, int(patch["max_queue_wait_s"])))
            out = dict(self._sched_cfg)
            self._cond.notify_all()
        return out

    def _find_protected_lane_for_model(self, model_id: str) -> Any | None:
        low = (model_id or "").strip().lower()
        for p in self._cfg.protected_lanes:
            if p.model_id and (low == p.model_id.lower() or p.model_id.lower() in low):
                return p
        return None

    def _first_protected_chat_lane(self) -> Any | None:
        for p in self._cfg.protected_lanes:
            if not is_protected_weight_name(f"{p.id} {p.model_id}") and p.engine != "ollama":
                return p
        return None

    def _first_protected_fallback_lane(self) -> Any | None:
        for p in self._cfg.protected_lanes:
            if not is_protected_weight_name(f"{p.id} {p.model_id}"):
                return p
        return self._cfg.protected_lanes[0] if self._cfg.protected_lanes else None

    def classify_and_prepare(self, headers: dict[str, str], body: dict[str, Any]) -> LeaseTicket:
        h_low = {str(k).lower(): str(v) for k, v in headers.items()}
        req_id = (h_low.get("x-swapbay-request-id") or "").strip() or str(uuid.uuid4())
        client = (h_low.get("x-swapbay-client") or h_low.get("user-agent") or "openai-client").strip()[:48]
        raw_prio = (h_low.get("x-swapbay-priority") or "").strip().lower()

        default_model = (
            self._cfg.mutex_lanes[0].model_id if self._cfg.mutex_lanes else ""
        )
        requested_model = str(body.get("model") or default_model).strip()
        messages = body.get("messages") if isinstance(body.get("messages"), list) else []
        msg_count = len(messages)
        max_tokens = int(body["max_tokens"]) if isinstance(body.get("max_tokens"), (int, float)) else None
        stream = bool(body.get("stream", False))

        rf = body.get("response_format") if isinstance(body.get("response_format"), dict) else {}
        schema_name = str(((rf.get("json_schema") or {}).get("name")) or "").lower()
        is_hook_shape = (
            raw_prio == "hook"
            or "hook" in client.lower()
            or schema_name in ("hook_intent", "pick", "route", "triage")
            or (not stream and msg_count <= 3 and max_tokens is not None and max_tokens <= 48 and rf.get("type") == "json_schema")
        )

        effective_model = requested_model
        rerouted_reason = ""
        prot_match = self._find_protected_lane_for_model(requested_model)
        prot_chat = self._first_protected_chat_lane()

        if is_hook_shape and self._sched_cfg["hook_shield_enabled"] and prot_chat is not None and prot_match is None:
            effective_model = prot_chat.model_id
            prot_match = prot_chat
            rerouted_reason = f"Hook shield rerouted {requested_model} -> {prot_chat.model_id} (kept heavy bay free)"
            with self._cond:
                self._stats["hook_rerouted"] += 1

        if raw_prio in PRIORITY_META:
            priority = raw_prio
        elif prot_match is not None:
            priority = "hook" if is_hook_shape else "realtime"
        elif is_hook_shape:
            priority = "hook"
        elif msg_count > 16:
            priority = "batch"
        else:
            priority = "interactive"

        rank = PRIORITY_META[priority][0]
        lane_kind = "fast" if prot_match is not None else "heavy"
        target_lane = "" if lane_kind == "fast" else (self._switcher.resolve_lane_for_model(effective_model) or "")

        if prot_match is not None:
            backend_name = prot_match.engine
            backend_url = prot_match.url
        elif target_lane:
            lane_cfg = self._switcher.get_lane(target_lane)
            assert lane_cfg is not None
            backend_name = lane_cfg.engine
            backend_url = lane_cfg.url
        elif self._cfg.mutex_lanes:
            fallback = self._switcher.get_lane(self._switcher.get_active_lane_id()) or self._cfg.mutex_lanes[0]
            backend_name = fallback.engine
            backend_url = fallback.url
        else:
            prot_fallback = self._first_protected_fallback_lane()
            if prot_fallback is not None:
                lane_kind = "fast"
                backend_name = prot_fallback.engine
                backend_url = prot_fallback.url
                if not requested_model and prot_fallback.model_id:
                    effective_model = prot_fallback.model_id
            else:
                backend_name = "unconfigured"
                backend_url = ""

        with self._cond:
            self._seq += 1
            seq = self._seq
            self._stats["total_requests"] += 1

        return LeaseTicket(
            request_id=req_id,
            seq=seq,
            lane=lane_kind,
            priority=priority,
            priority_rank=rank,
            client=client,
            requested_model=requested_model,
            effective_model=effective_model,
            backend_name=backend_name,
            backend_url=backend_url,
            msg_count=msg_count,
            max_tokens=max_tokens,
            stream=stream,
            created_mono=time.monotonic(),
            created_at=now_iso(),
            rerouted_reason=rerouted_reason,
            target_lane=target_lane,
        )

    def acquire_lease(self, ticket: LeaseTicket) -> tuple[bool, str]:
        max_wait = float(self._sched_cfg["max_queue_wait_s"])
        with self._cond:
            active_map = self._active_fast if ticket.lane == "fast" else self._active_heavy
            wait_list = self._waiting_fast if ticket.lane == "fast" else self._waiting_heavy
            limit_key = "fast_max_concurrent" if ticket.lane == "fast" else "heavy_max_concurrent"

            if len(active_map) < int(self._sched_cfg[limit_key]) and not wait_list:
                ticket.state = "active"
                ticket.started_mono = time.monotonic()
                ticket.queue_wait_s = 0.0
                active_map[ticket.request_id] = ticket
                return True, ""

            if ticket.lane == "heavy" and any(w.priority_rank > ticket.priority_rank for w in wait_list):
                self._stats["interactive_preemptions"] += 1

            wait_list.append(ticket)
            wait_list.sort(key=lambda t: (t.priority_rank, t.seq))

            while True:
                if ticket.cancelled:
                    if ticket in wait_list:
                        wait_list.remove(ticket)
                    ticket.state = "cancelled"
                    ticket.finished_mono = time.monotonic()
                    self._stats["cancelled"] += 1
                    self._history.appendleft(ticket.to_dict(0))
                    return False, "Request cancelled from queue."

                elapsed_wait = time.monotonic() - ticket.created_mono
                if elapsed_wait >= max_wait:
                    if ticket in wait_list:
                        wait_list.remove(ticket)
                    ticket.state = "error"
                    ticket.error = f"Queue wait exceeded {int(max_wait)}s limit."
                    ticket.finished_mono = time.monotonic()
                    self._stats["errors"] += 1
                    self._history.appendleft(ticket.to_dict(0))
                    return False, ticket.error

                limit = int(self._sched_cfg[limit_key])
                if wait_list and wait_list[0].request_id == ticket.request_id and len(active_map) < limit:
                    wait_list.pop(0)
                    ticket.state = "active"
                    ticket.started_mono = time.monotonic()
                    ticket.queue_wait_s = round(ticket.started_mono - ticket.created_mono, 2)
                    active_map[ticket.request_id] = ticket
                    return True, ""

                self._cond.wait(timeout=min(0.5, max(0.05, max_wait - elapsed_wait)))

    def release_lease(self, ticket: LeaseTicket) -> None:
        with self._cond:
            active_map = self._active_fast if ticket.lane == "fast" else self._active_heavy
            active_map.pop(ticket.request_id, None)
            ticket.finished_mono = time.monotonic()
            if ticket.started_mono is not None:
                ticket.elapsed_s = round(ticket.finished_mono - ticket.started_mono, 3)
            if ticket.tokens_out > 0 and ticket.started_mono is not None:
                gen_start = ticket.first_token_mono or ticket.started_mono
                gen_dur = max(0.02, ticket.finished_mono - gen_start)
                ticket.tps = round(ticket.tokens_out / gen_dur, 2)
            if ticket.state == "active":
                ticket.state = "done"
                self._stats["completed"] += 1
            elif ticket.state == "error":
                self._stats["errors"] += 1
            self._history.appendleft(ticket.to_dict(0))
            self._cond.notify_all()

    def cancel_queued(self, request_id: str) -> tuple[bool, str]:
        with self._cond:
            for w_list in (self._waiting_heavy, self._waiting_fast):
                for t in w_list:
                    if t.request_id == request_id:
                        t.cancelled = True
                        self._cond.notify_all()
                        return True, f"Cancelled queued request {request_id[:8]}."
            return False, "Queued request not found (already running or finished)."

    def snapshot(self) -> dict[str, Any]:
        with self._cond:
            active = [t.to_dict(0) for t in self._active_heavy.values()] + [
                t.to_dict(0) for t in self._active_fast.values()
            ]
            waiting = [t.to_dict(i + 1) for i, t in enumerate(self._waiting_heavy)] + [
                t.to_dict(i + 1) for i, t in enumerate(self._waiting_fast)
            ]
            return {
                "ts": now_iso(),
                "gateway_url": self._cfg.gateway_url,
                "config": dict(self._sched_cfg),
                "stats": dict(self._stats),
                "tiers": [
                    {"id": k, "rank": v[0], "label": v[1], "desc": v[2]}
                    for k, v in sorted(PRIORITY_META.items(), key=lambda x: x[1][0])
                ],
                "active_leases": active,
                "waiting_queue": waiting,
                "history": list(self._history)[:30],
            }


def build_passthrough_payload(body: dict[str, Any], effective_model: str) -> dict[str, Any]:
    """Copy the client request body verbatim, rewriting ONLY `model`."""
    forward_body = dict(body)
    forward_body["model"] = effective_model
    return forward_body


def aggregate_openai_models(cfg: SwapBayConfig, switcher: MutexLaneSwitcher) -> tuple[int, dict[str, Any]]:
    models: list[dict[str, Any]] = []
    seen: set[str] = set()

    for entry in switcher.list_openai_models():
        mid = str(entry.get("id") or "")
        if mid and mid not in seen:
            seen.add(mid)
            models.append(entry)

    for p in cfg.protected_lanes:
        if p.model_id and p.model_id not in seen:
            seen.add(p.model_id)
            models.append(
                {
                    "id": p.model_id,
                    "object": "model",
                    "owned_by": f"{p.engine}-protected",
                    "protected": True,
                    "port": p.port,
                    "description": f"{p.label} (always-on protected bay)",
                }
            )

    if not cfg.demo:
        probes: list[tuple[str, str]] = [(p.engine, p.url) for p in cfg.protected_lanes]
        for m in cfg.mutex_lanes:
            if m.id == switcher.get_active_lane_id():
                probes.append((m.engine, m.url))
        for eng, url in probes:
            ok, data, _ = http_json(f"{url}/v1/models", timeout=0.9)
            if ok and isinstance(data, dict):
                for m in data.get("data") or []:
                    mid = str(m.get("id") or "")
                    if mid and mid not in seen:
                        seen.add(mid)
                        item = dict(m)
                        item.setdefault("owned_by", eng)
                        models.append(item)

    return 200, {"object": "list", "data": models}


def _send_demo_chat(
    handler: Any,
    ticket: LeaseTicket,
    forward_body: dict[str, Any],
    sse_headers_sent: bool,
) -> None:
    preserved = {k: forward_body[k] for k in PASSTHROUGH_SAMPLING_KEYS if k in forward_body}
    messages = forward_body.get("messages") if isinstance(forward_body.get("messages"), list) else []
    last_user = ""
    for m in reversed(messages):
        if isinstance(m, dict) and m.get("role") == "user":
            last_user = str(m.get("content") or "")[:80]
            break
    reply_text = (
        f"[SwapBay Demo] Routed '{ticket.requested_model}' -> bay '{ticket.backend_name}' "
        f"({ticket.effective_model}, priority={ticket.priority})."
    )
    if last_user:
        reply_text += f" Echo: {last_user}"
    ticket.first_token_mono = time.monotonic()
    if ticket.started_mono is not None:
        ticket.ttft_s = round(ticket.first_token_mono - ticket.started_mono, 3)

    if not ticket.stream:
        resp_obj = {
            "id": f"chatcmpl-{ticket.request_id[:12]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": ticket.effective_model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": reply_text},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 18, "completion_tokens": 24, "total_tokens": 42},
            "swapbay_meta": {
                "demo": True,
                "lane": ticket.target_lane or ticket.lane,
                "backend": ticket.backend_name,
                "priority": ticket.priority,
                "passthrough": preserved,
            },
        }
        ticket.tokens_out = 24
        raw = json.dumps(resp_obj, ensure_ascii=False).encode("utf-8")
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("X-SwapBay-Request-Id", ticket.request_id)
        handler.send_header("X-SwapBay-Backend", ticket.backend_name)
        handler.send_header("X-SwapBay-Effective-Model", ticket.effective_model)
        handler.send_header("X-SwapBay-Lane", ticket.target_lane or ticket.lane)
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)
        handler.wfile.flush()
        return

    if not sse_headers_sent:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Connection", "close")
        handler.send_header("X-SwapBay-Request-Id", ticket.request_id)
        handler.send_header("X-SwapBay-Backend", ticket.backend_name)
        handler.send_header("X-SwapBay-Effective-Model", ticket.effective_model)
        handler.send_header("X-SwapBay-Lane", ticket.target_lane or ticket.lane)
        handler.end_headers()

    words = reply_text.split(" ")
    for i, w in enumerate(words):
        piece = w if i == len(words) - 1 else w + " "
        chunk = {
            "id": f"chatcmpl-{ticket.request_id[:12]}",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": ticket.effective_model,
            "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}],
        }
        handler.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8"))
        handler.wfile.flush()
        ticket.tokens_out += 1
        time.sleep(0.01)

    end_chunk = {
        "id": f"chatcmpl-{ticket.request_id[:12]}",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": ticket.effective_model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }
    handler.wfile.write(f"data: {json.dumps(end_chunk, ensure_ascii=False)}\n\n".encode("utf-8"))
    handler.wfile.write(b"data: [DONE]\n\n")
    handler.wfile.flush()


def execute_proxied_chat(
    handler: Any,
    cfg: SwapBayConfig,
    switcher: MutexLaneSwitcher,
    scheduler: PriorityLeaseScheduler,
    headers: dict[str, str],
    body: dict[str, Any],
) -> None:
    """Acquire mutex lane + priority lease and proxy `/v1/chat/completions` with zero mutation of sampling params."""
    ticket = scheduler.classify_and_prepare(headers, body)
    if ticket.backend_name == "unconfigured" or not ticket.backend_url:
        raw = json.dumps(
            {
                "error": {
                    "message": "No local backend lane configured. Run `swapbay scan --write` or configure ~/.config/swapbay/config.json.",
                    "type": "no_backend_configured",
                }
            }
        ).encode("utf-8")
        handler.send_response(503)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)
        handler.wfile.flush()
        return
    lane_acquired = False
    sse_headers_sent = False

    def _emit_sse_wait_hint(note: str) -> None:
        nonlocal sse_headers_sent
        if not ticket.stream:
            return
        try:
            if not sse_headers_sent:
                handler.send_response(200)
                handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
                handler.send_header("Cache-Control", "no-cache")
                handler.send_header("Connection", "close")
                handler.send_header("X-SwapBay-Request-Id", ticket.request_id)
                handler.send_header("X-SwapBay-Lane", ticket.target_lane or ticket.lane)
                handler.end_headers()
                sse_headers_sent = True
            safe = str(note or "Waiting for active reply to finish before switching").replace("\n", " ")
            handler.wfile.write(f": {safe}\n\n".encode("utf-8"))
            handler.wfile.flush()
        except Exception:
            pass

    if ticket.target_lane:
        ok_lane, lane_err, _ = switcher.acquire_lane(
            ticket.target_lane,
            timeout_s=float(scheduler._sched_cfg["max_queue_wait_s"]),
            on_wait=_emit_sse_wait_hint if ticket.stream else None,
        )
        if not ok_lane:
            if sse_headers_sent:
                err_evt = json.dumps({"error": {"message": lane_err or "lane switch failed", "type": "lane_switch_error"}})
                handler.wfile.write(f"data: {err_evt}\n\ndata: [DONE]\n\n".encode("utf-8"))
                handler.wfile.flush()
                return
            raw = json.dumps({"error": {"message": lane_err or "lane switch failed", "type": "lane_switch_error"}}).encode("utf-8")
            handler.send_response(503)
            handler.send_header("Content-Type", "application/json; charset=utf-8")
            handler.send_header("Retry-After", "5")
            handler.send_header("Content-Length", str(len(raw)))
            handler.end_headers()
            handler.wfile.write(raw)
            return
        lane_acquired = True
        lane_cfg = switcher.get_lane(ticket.target_lane)
        assert lane_cfg is not None
        ticket.backend_name = lane_cfg.engine
        ticket.backend_url = lane_cfg.url
        ticket.effective_model = switcher.served_model_id(ticket.target_lane)

    lane_cfg_obj = switcher.get_lane(ticket.target_lane) if ticket.target_lane else None
    concurrent_passthrough = bool(lane_cfg_obj and lane_cfg_obj.concurrent_safe)
    if concurrent_passthrough:
        with scheduler._cond:
            ticket.state = "active"
            ticket.started_mono = time.monotonic()
            ticket.queue_wait_s = 0.0
            scheduler._active_heavy[ticket.request_id] = ticket
        acquired, err_msg = True, ""
    else:
        acquired, err_msg = scheduler.acquire_lease(ticket)

    if not acquired:
        if lane_acquired:
            switcher.release_lane(ticket.target_lane)
        raw = json.dumps({"error": {"message": err_msg, "type": "queue_cancelled"}}).encode("utf-8")
        if sse_headers_sent:
            handler.wfile.write(f"data: {raw.decode('utf-8')}\n\ndata: [DONE]\n\n".encode("utf-8"))
            handler.wfile.flush()
            return
        handler.send_response(503)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)
        return

    # Strict 100% passthrough of all client sampling/style/tool parameters — ONLY `model` is rewritten
    forward_body = build_passthrough_payload(body, ticket.effective_model)
    conn: http.client.HTTPConnection | None = None
    try:
        if cfg.demo:
            _send_demo_chat(handler, ticket, forward_body, sse_headers_sent)
            return

        payload_bytes = json.dumps(forward_body, ensure_ascii=False).encode("utf-8")
        parsed = urllib.parse.urlparse(ticket.backend_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 8000
        up_headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if ticket.stream else "application/json",
            "Connection": "close",
            "Content-Length": str(len(payload_bytes)),
        }
        h_low = {str(k).lower(): str(v) for k, v in headers.items()}
        if h_low.get("authorization"):
            up_headers["Authorization"] = h_low["authorization"]

        conn_timeout = 45 if (ticket.lane == "fast" and not ticket.stream) else 900
        conn = http.client.HTTPConnection(host, port, timeout=conn_timeout)
        conn.request("POST", "/v1/chat/completions", body=payload_bytes, headers=up_headers)
        resp = conn.getresponse()

        if not ticket.stream or resp.status >= 400:
            resp_bytes = resp.read()
            ticket.first_token_mono = time.monotonic()
            if ticket.started_mono is not None:
                ticket.ttft_s = round(ticket.first_token_mono - ticket.started_mono, 3)
            if resp.status >= 400:
                ticket.state = "error"
                ticket.error = f"HTTP {resp.status}: {resp_bytes.decode('utf-8', 'replace')[:140]}"
                if sse_headers_sent:
                    err_evt = json.dumps({"error": {"message": ticket.error}})
                    handler.wfile.write(f"data: {err_evt}\n\ndata: [DONE]\n\n".encode("utf-8"))
                    handler.wfile.flush()
                    return
            else:
                try:
                    parsed_resp = json.loads(resp_bytes.decode("utf-8", "replace"))
                    usage = parsed_resp.get("usage") or {}
                    ticket.tokens_out = int(usage.get("completion_tokens") or 0)
                except Exception:
                    pass
            handler.send_response(resp.status)
            handler.send_header("Content-Type", resp.getheader("Content-Type") or "application/json; charset=utf-8")
            handler.send_header("X-SwapBay-Request-Id", ticket.request_id)
            handler.send_header("X-SwapBay-Effective-Model", ticket.effective_model)
            handler.send_header("X-SwapBay-Backend", ticket.backend_name)
            if ticket.target_lane:
                handler.send_header("X-SwapBay-Lane", ticket.target_lane)
            handler.send_header("Content-Length", str(len(resp_bytes)))
            handler.end_headers()
            handler.wfile.write(resp_bytes)
            handler.wfile.flush()
            return

        if not sse_headers_sent:
            handler.send_response(resp.status)
            handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
            handler.send_header("Cache-Control", "no-cache")
            handler.send_header("Connection", "close")
            handler.send_header("X-SwapBay-Request-Id", ticket.request_id)
            handler.send_header("X-SwapBay-Effective-Model", ticket.effective_model)
            handler.send_header("X-SwapBay-Backend", ticket.backend_name)
            if ticket.target_lane:
                handler.send_header("X-SwapBay-Lane", ticket.target_lane)
            handler.end_headers()
            sse_headers_sent = True

        saw_done = False
        while True:
            line = resp.fp.readline()
            if not line:
                break
            if line.startswith(b"data:"):
                raw_data = line[5:].strip()
                if raw_data == b"[DONE]":
                    saw_done = True
                elif raw_data:
                    try:
                        evt = json.loads(raw_data.decode("utf-8", "replace"))
                        choices = evt.get("choices") or []
                        if choices:
                            delta = choices[0].get("delta") or {}
                            if (
                                delta.get("content")
                                or delta.get("reasoning_content")
                                or delta.get("reasoning")
                                or delta.get("tool_calls")
                            ):
                                if ticket.first_token_mono is None:
                                    ticket.first_token_mono = time.monotonic()
                                    if ticket.started_mono is not None:
                                        ticket.ttft_s = round(ticket.first_token_mono - ticket.started_mono, 3)
                                ticket.tokens_out += 1
                        usage = evt.get("usage")
                        if isinstance(usage, dict) and usage.get("completion_tokens"):
                            ticket.tokens_out = int(usage["completion_tokens"])
                    except Exception:
                        pass
            handler.wfile.write(line)
            if line in (b"\n", b"\r\n"):
                handler.wfile.flush()
                if saw_done:
                    break
        handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError):
        ticket.state = "cancelled"
        ticket.error = "Client disconnected."
    except Exception as exc:
        ticket.state = "error"
        ticket.error = str(exc)[:180]
        try:
            if sse_headers_sent:
                err_evt = json.dumps({"error": {"message": ticket.error}})
                handler.wfile.write(f"data: {err_evt}\n\ndata: [DONE]\n\n".encode("utf-8"))
                handler.wfile.flush()
            else:
                raw_err = json.dumps({"error": {"message": ticket.error}}).encode("utf-8")
                handler.send_response(502)
                handler.send_header("Content-Type", "application/json; charset=utf-8")
                handler.send_header("Content-Length", str(len(raw_err)))
                handler.end_headers()
                handler.wfile.write(raw_err)
        except Exception:
            pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        scheduler.release_lease(ticket)
        if lane_acquired:
            switcher.release_lane(ticket.target_lane)
