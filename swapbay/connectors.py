"""Harness connectors: Pi, OpenCode (json + jsonc shadow), Magpie, and generic OpenAI snippets."""

from __future__ import annotations

import copy
import datetime as dt
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

from .config import SwapBayConfig
from .utils import compact_home, expand_path, http_json, now_iso, read_json_file, run_cmd, write_json_atomic

PROVIDER_ID = "swapbay"
DEFAULT_API_KEY = "swapbay-local"


def _list_backups(cfg_path: Path) -> list[dict[str, Any]]:
    if not cfg_path.parent.is_dir():
        return []
    prefix = f"{cfg_path.name}.bak-"
    items: list[dict[str, Any]] = []
    for p in cfg_path.parent.iterdir():
        if p.is_file() and p.name.startswith(prefix):
            try:
                st = p.stat()
                items.append(
                    {
                        "name": p.name,
                        "path": str(p),
                        "mtime": st.st_mtime,
                        "size": st.st_size,
                    }
                )
            except OSError:
                continue
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items


def _create_backup(path: Path, *, ts: str | None = None) -> Path:
    stamp = ts or dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    bak = path.with_name(f"{path.name}.bak-{stamp}")
    idx = 1
    while bak.exists():
        bak = path.with_name(f"{path.name}.bak-{stamp}-{idx}")
        idx += 1
    shutil.copy2(path, bak)
    return bak


def _build_lane_models_meta(cfg: SwapBayConfig) -> list[dict[str, Any]]:
    if cfg.mutex_lanes:
        return [
            {
                "id": m.model_id,
                "name": f"{m.label} ({m.engine} · {m.context_label})",
                "context": m.context_length,
                "output": m.max_tokens,
            }
            for m in cfg.mutex_lanes
        ]
    return [
        {"id": "fast-mlx", "name": "Fast MLX (1M)", "context": 1048576, "output": 16384},
    ]


def build_opencode_provider(cfg: SwapBayConfig) -> dict[str, Any]:
    metas = _build_lane_models_meta(cfg)
    models_map: dict[str, Any] = {}
    for m in metas:
        models_map[m["id"]] = {
            "id": m["id"],
            "name": m["name"],
            "tool_call": True,
            "limit": {"context": m["context"], "output": m["output"]},
            "modalities": {"input": ["text"], "output": ["text"]},
        }
    return {
        "name": PROVIDER_ID,
        "npm": "@ai-sdk/openai-compatible",
        "options": {
            "baseURL": cfg.gateway_url,
            "apiKey": DEFAULT_API_KEY,
            "timeout": 180000,
            "chunkTimeout": 60000,
        },
        "models": models_map,
        "whitelist": [m["id"] for m in metas],
    }


def build_pi_provider(cfg: SwapBayConfig) -> dict[str, Any]:
    metas = _build_lane_models_meta(cfg)
    return {
        "baseUrl": cfg.gateway_url,
        "api": "openai-completions",
        "apiKey": DEFAULT_API_KEY,
        "models": [
            {
                "id": m["id"],
                "name": m["name"],
                "contextWindow": m["context"],
                "maxTokens": m["output"],
            }
            for m in metas
        ],
    }


def build_magpie_command(cfg: SwapBayConfig) -> list[str]:
    model_ids = ",".join(m["id"] for m in _build_lane_models_meta(cfg))
    return [
        "magpie",
        "provider",
        "add",
        PROVIDER_ID,
        f"url={cfg.gateway_url}",
        f"key={DEFAULT_API_KEY}",
        f"models={model_ids}",
    ]


def _load_shadow_jsonc(oc_path: Path) -> tuple[Path | None, dict[str, Any] | None, str]:
    shadow = oc_path.with_name(f"{oc_path.stem}.jsonc")
    if oc_path.name != "opencode.json" or not shadow.is_file():
        return None, None, ""
    try:
        raw = json.loads(shadow.read_text(encoding="utf-8"))
    except Exception as exc:
        return shadow, None, f"Detected {shadow.name} with JSONC comments/syntax; left untouched: {exc}"
    if not isinstance(raw, dict):
        return shadow, None, f"{shadow.name} top-level value is not a JSON object."
    return shadow, raw, ""


def _compute_shadow_merged(raw: dict[str, Any], name: str) -> tuple[dict[str, Any], list[str]]:
    merged = copy.deepcopy(raw)
    changes: list[str] = []
    enabled = merged.get("enabled_providers")
    if isinstance(enabled, list) and PROVIDER_ID not in enabled:
        enabled.append(PROVIDER_ID)
        changes.append(f'Append "{PROVIDER_ID}" to {name} enabled_providers allowlist')
    disabled = merged.get("disabled_providers")
    if isinstance(disabled, list) and PROVIDER_ID in disabled:
        merged["disabled_providers"] = [x for x in disabled if x != PROVIDER_ID]
        changes.append(f'Remove "{PROVIDER_ID}" from {name} disabled_providers')
    return merged, changes


def _compute_opencode_merged(raw: dict[str, Any], cfg: SwapBayConfig) -> tuple[dict[str, Any], list[str]]:
    merged = copy.deepcopy(raw)
    changes: list[str] = []

    providers = merged.get("provider")
    if not isinstance(providers, dict):
        providers = {}
        merged["provider"] = providers

    target_prov = build_opencode_provider(cfg)
    if providers.get(PROVIDER_ID) != target_prov:
        providers[PROVIDER_ID] = target_prov
        model_list = ", ".join(target_prov["models"].keys())
        changes.append(f'Set provider["{PROVIDER_ID}"] ({model_list})')

    enabled = merged.get("enabled_providers")
    if isinstance(enabled, list) and PROVIDER_ID not in enabled:
        enabled.append(PROVIDER_ID)
        changes.append(f'Append "{PROVIDER_ID}" to enabled_providers allowlist')

    disabled = merged.get("disabled_providers")
    if isinstance(disabled, list) and PROVIDER_ID in disabled:
        merged["disabled_providers"] = [x for x in disabled if x != PROVIDER_ID]
        changes.append(f'Remove "{PROVIDER_ID}" from disabled_providers')

    return merged, changes


def _compute_pi_merged(raw: dict[str, Any], cfg: SwapBayConfig) -> tuple[dict[str, Any], list[str]]:
    merged = copy.deepcopy(raw)
    changes: list[str] = []
    providers = merged.get("providers")
    if not isinstance(providers, dict):
        providers = {}
        merged["providers"] = providers
    target_prov = build_pi_provider(cfg)
    if providers.get(PROVIDER_ID) != target_prov:
        providers[PROVIDER_ID] = target_prov
        changes.append(f'Set providers["{PROVIDER_ID}"] -> {cfg.gateway_url}')
    return merged, changes


def get_connectors_status(
    cfg: SwapBayConfig,
    *,
    opencode_path: Path | None = None,
    pi_path: Path | None = None,
    demo_store: Any | None = None,
) -> dict[str, Any]:
    oc_snippet = json.dumps({"provider": {PROVIDER_ID: build_opencode_provider(cfg)}}, indent=2)
    pi_snippet = json.dumps({"providers": {PROVIDER_ID: build_pi_provider(cfg)}}, indent=2)
    magpie_cmd = " ".join(build_magpie_command(cfg))
    generic_snippet = json.dumps(
        {
            "baseUrl": cfg.gateway_url,
            "apiKey": DEFAULT_API_KEY,
            "models": [m["id"] for m in _build_lane_models_meta(cfg)],
        },
        indent=2,
    )

    if cfg.demo and demo_store is not None:
        model_ids = [m["id"] for m in _build_lane_models_meta(cfg)]
        pi_status = demo_store.get_status("pi")
        oc_status = demo_store.get_status("opencode")
        mg_status = demo_store.get_status("magpie")
        pi_baks = demo_store.get_backups("pi")
        oc_baks = demo_store.get_backups("opencode")
        return {
            "ts": now_iso(),
            "demo": True,
            "gateway_url": cfg.gateway_url,
            "connectors": [
                {
                    "id": "pi",
                    "name": "Pi",
                    "status": pi_status,
                    "config_path": "~/.pi/agent/models.json",
                    "models_configured": model_ids if pi_status == "connected" else [],
                    "latest_backup": pi_baks[0]["path"] if pi_baks else "",
                    "backups": pi_baks[:5],
                    "supports_apply": True,
                    "supports_rollback": bool(pi_baks),
                    "supports_test": True,
                    "note": "Demo sandbox (in-memory only).",
                    "preview_snippet": pi_snippet,
                },
                {
                    "id": "opencode",
                    "name": "OpenCode",
                    "status": oc_status,
                    "config_path": "~/.config/opencode/opencode.json",
                    "models_configured": model_ids if oc_status == "connected" else [],
                    "latest_backup": oc_baks[0]["path"] if oc_baks else "",
                    "backups": oc_baks[:5],
                    "supports_apply": True,
                    "supports_rollback": bool(oc_baks),
                    "supports_test": True,
                    "note": "Merges provider.swapbay and handles opencode.jsonc allowlist shadow.",
                    "preview_snippet": oc_snippet,
                },
                {
                    "id": "magpie",
                    "name": "Magpie",
                    "status": mg_status,
                    "config_path": "magpie CLI",
                    "models_configured": model_ids if mg_status == "connected" else [],
                    "latest_backup": "",
                    "backups": [],
                    "supports_apply": True,
                    "supports_rollback": bool(demo_store.get_backups("magpie")),
                    "supports_test": True,
                    "note": "Unlocks Claude Code (/v1/messages) and Codex (/v1/responses) on top of SwapBay.",
                    "preview_snippet": magpie_cmd,
                },
                {
                    "id": "generic",
                    "name": "Any OpenAI Client",
                    "status": "available",
                    "config_path": "",
                    "models_configured": model_ids,
                    "supports_apply": False,
                    "supports_rollback": False,
                    "supports_test": False,
                    "note": "Point any OpenAI-compatible tool at SwapBay's single local port.",
                    "preview_snippet": generic_snippet,
                },
            ],
        }

    p_path = pi_path or expand_path("~/.pi/agent/models.json")
    oc_path = opencode_path or expand_path("~/.config/opencode/opencode.json")

    # 1. Pi status
    pi_raw = read_json_file(p_path, {}) if p_path.is_file() else {}
    pi_provs = (pi_raw or {}).get("providers") if isinstance(pi_raw, dict) else {}
    pi_sb = pi_provs.get(PROVIDER_ID) if isinstance(pi_provs, dict) else None
    if not isinstance(pi_sb, dict):
        pi_sb = next(
            (
                v
                for v in (pi_provs or {}).values()
                if isinstance(v, dict) and f":{cfg.port}" in str(v.get("baseUrl") or "")
            ),
            None,
        )
    pi_models = [str(m.get("id")) for m in ((pi_sb or {}).get("models") or []) if isinstance(m, dict) and m.get("id")]
    pi_url = str((pi_sb or {}).get("baseUrl") or "")
    pi_connected = bool(pi_sb and f":{cfg.port}" in pi_url and pi_models)
    pi_backups = _list_backups(p_path)

    # 2. OpenCode status
    oc_exists = oc_path.is_file()
    oc_raw = read_json_file(oc_path, {}) if oc_exists else {}
    if not isinstance(oc_raw, dict):
        oc_raw = {}
    oc_provs = oc_raw.get("provider") if isinstance(oc_raw.get("provider"), dict) else {}
    oc_sb = oc_provs.get(PROVIDER_ID) if isinstance(oc_provs, dict) else None
    oc_models = list((oc_sb.get("models") or {}).keys()) if isinstance(oc_sb, dict) and isinstance(oc_sb.get("models"), dict) else []
    oc_opts = oc_sb.get("options") if isinstance(oc_sb, dict) and isinstance(oc_sb.get("options"), dict) else {}
    oc_url = str(oc_opts.get("baseURL") or "")
    en_list = oc_raw.get("enabled_providers")
    dis_list = oc_raw.get("disabled_providers")
    in_enabled = (not isinstance(en_list, list)) or (PROVIDER_ID in en_list)
    not_disabled = (not isinstance(dis_list, list)) or (PROVIDER_ID not in dis_list)
    oc_backups = _list_backups(oc_path)
    _, oc_changes = _compute_opencode_merged(oc_raw, cfg)

    shadow_path, shadow_raw, shadow_err = _load_shadow_jsonc(oc_path)
    shadow_note = ""
    if shadow_path is not None and shadow_raw is not None:
        s_en = shadow_raw.get("enabled_providers")
        s_dis = shadow_raw.get("disabled_providers")
        if isinstance(s_en, list) and PROVIDER_ID not in s_en:
            in_enabled = False
        if isinstance(s_dis, list) and PROVIDER_ID in s_dis:
            not_disabled = False
        _, s_changes = _compute_shadow_merged(shadow_raw, shadow_path.name)
        oc_changes.extend(s_changes)
        if s_changes:
            shadow_note = f"Detected {shadow_path.name} shadowing enabled_providers; apply updates both with backups."
    elif shadow_err:
        shadow_note = shadow_err

    oc_connected = bool(oc_sb and f":{cfg.port}" in oc_url and oc_models and in_enabled and not_disabled)

    # 3. Magpie status (read-only CLI check)
    magpie_bin = shutil.which("magpie") or (str(expand_path("~/.local/bin/magpie")) if expand_path("~/.local/bin/magpie").is_file() else "")
    mg_connected = False
    mg_note = "Install Magpie to unlock Claude Code (/v1/messages) and Codex (/v1/responses) via SwapBay."
    if magpie_bin:
        ok_mg, out_mg, _ = run_cmd([magpie_bin, "providers"], timeout=5.0)
        if ok_mg and PROVIDER_ID in out_mg.lower():
            mg_connected = True
            mg_note = "Connected via Magpie — Claude Code (/v1/messages) and Codex (/v1/responses) unlocked."
        else:
            mg_note = "Run `magpie provider add swapbay ...` to unlock Claude Code (/v1/messages) and Codex (/v1/responses)."

    return {
        "ts": now_iso(),
        "demo": False,
        "gateway_url": cfg.gateway_url,
        "connectors": [
            {
                "id": "pi",
                "name": "Pi",
                "status": "connected" if pi_connected else "available",
                "config_exists": p_path.is_file(),
                "config_path": compact_home(p_path),
                "models_configured": pi_models,
                "latest_backup": pi_backups[0]["path"] if pi_backups else "",
                "backups": pi_backups[:5],
                "supports_apply": True,
                "supports_rollback": bool(pi_backups),
                "supports_test": True,
                "preview_snippet": pi_snippet,
            },
            {
                "id": "opencode",
                "name": "OpenCode",
                "status": "connected" if oc_connected else "available",
                "config_exists": oc_exists,
                "config_path": compact_home(oc_path),
                "models_configured": oc_models,
                "in_enabled_providers": in_enabled,
                "not_in_disabled_providers": not_disabled,
                "latest_backup": oc_backups[0]["path"] if oc_backups else "",
                "backups": oc_backups[:5],
                "pending_changes": oc_changes,
                "shadow_config_path": compact_home(shadow_path) if shadow_path else "",
                "note": shadow_note,
                "supports_apply": True,
                "supports_rollback": bool(oc_backups),
                "supports_test": True,
                "preview_snippet": oc_snippet,
            },
            {
                "id": "magpie",
                "name": "Magpie",
                "status": "connected" if mg_connected else "available",
                "binary_present": bool(magpie_bin),
                "config_path": "magpie CLI",
                "models_configured": [m["id"] for m in _build_lane_models_meta(cfg)] if mg_connected else [],
                "latest_backup": "",
                "backups": [],
                "supports_apply": bool(magpie_bin),
                "supports_rollback": False,
                "supports_test": True,
                "note": mg_note,
                "preview_snippet": magpie_cmd,
            },
            {
                "id": "generic",
                "name": "Any OpenAI Client",
                "status": "available",
                "config_path": "",
                "models_configured": [m["id"] for m in _build_lane_models_meta(cfg)],
                "supports_apply": False,
                "supports_rollback": False,
                "supports_test": False,
                "note": "Copy this snippet into any OpenAI-compatible agent or SDK.",
                "preview_snippet": generic_snippet,
            },
        ],
    }


def apply_connector(
    target: str,
    cfg: SwapBayConfig,
    *,
    dry_run: bool = False,
    opencode_path: Path | None = None,
    pi_path: Path | None = None,
    demo_store: Any | None = None,
) -> tuple[int, dict[str, Any]]:
    tgt = (target or "").strip().lower()
    if tgt not in ("pi", "opencode", "magpie"):
        return 400, {"ok": False, "error": f"Unsupported target '{tgt}'. Choose pi | opencode | magpie."}

    if cfg.demo and demo_store is not None:
        if dry_run:
            return 200, {
                "ok": True,
                "dry_run": True,
                "demo": True,
                "target": tgt,
                "changes": [
                    "Demo preview: " + (" ".join(build_magpie_command(cfg)) if tgt == "magpie" else f"Merge provider '{PROVIDER_ID}' pointing to {cfg.gateway_url}")
                ],
                "command": build_magpie_command(cfg) if tgt == "magpie" else None,
                "message": f"Demo dry-run for {tgt} (no disk writes).",
            }
        res = demo_store.apply(tgt)
        return 200, {
            "ok": True,
            "dry_run": False,
            "demo": True,
            "target": tgt,
            "backup_path": f"demo://backups/{res['backup_name']}",
            "changes": [f"Simulated {tgt} connection in demo memory (no real config touched)."],
            "message": f"Demo: connected {tgt} in memory (backup: {res['backup_name']}).",
            "ts": now_iso(),
        }

    if tgt == "magpie":
        cmd = build_magpie_command(cfg)
        if dry_run:
            return 200, {
                "ok": True,
                "dry_run": True,
                "target": "magpie",
                "command": cmd,
                "command_str": " ".join(cmd),
                "message": "Preview only. Magpie unlocks Claude Code (/v1/messages) and Codex (/v1/responses) on top of SwapBay.",
            }
        magpie_bin = shutil.which("magpie") or (str(expand_path("~/.local/bin/magpie")) if expand_path("~/.local/bin/magpie").is_file() else "")
        if not magpie_bin:
            return 404, {"ok": False, "error": "magpie CLI not found in PATH.", "command_str": " ".join(cmd)}
        full_cmd = [magpie_bin, *cmd[1:]]
        ok, out, err = run_cmd(full_cmd, timeout=15.0)
        if not ok:
            return 500, {"ok": False, "error": (err or out).strip()[:240] or "magpie provider add failed.", "command_str": " ".join(cmd)}
        return 200, {
            "ok": True,
            "dry_run": False,
            "target": "magpie",
            "command_str": " ".join(cmd),
            "output": out.strip()[:240],
            "message": "Connected SwapBay to Magpie. Claude Code (/v1/messages) and Codex (/v1/responses) can now route through SwapBay.",
            "ts": now_iso(),
        }

    if tgt == "pi":
        p_path = pi_path or expand_path("~/.pi/agent/models.json")
        if p_path.is_file():
            try:
                raw = json.loads(p_path.read_text(encoding="utf-8"))
            except Exception as exc:
                return 500, {"ok": False, "error": f"Failed to parse Pi config: {exc}"}
            if not isinstance(raw, dict):
                return 400, {"ok": False, "error": "Pi config top-level value is not a JSON object."}
        else:
            raw = {"providers": {}}
        merged, changes = _compute_pi_merged(raw, cfg)
        if dry_run:
            return 200, {
                "ok": True,
                "dry_run": True,
                "target": "pi",
                "config_path": compact_home(p_path),
                "changes": changes,
                "already_synced": len(changes) == 0,
                "preview_provider": build_pi_provider(cfg),
                "message": "Dry-run preview only; no files modified.",
            }
        bak = _create_backup(p_path) if p_path.is_file() else None
        if changes or not p_path.is_file():
            write_json_atomic(p_path, merged)
        return 200, {
            "ok": True,
            "dry_run": False,
            "target": "pi",
            "config_path": compact_home(p_path),
            "backup_path": str(bak) if bak else "",
            "changes": changes,
            "message": f"Connected Pi to {cfg.gateway_url}" + (f" (backup: {bak.name})." if bak else "."),
            "ts": now_iso(),
        }

    # OpenCode (handles opencode.json + optional opencode.jsonc shadow)
    oc_path = opencode_path or expand_path("~/.config/opencode/opencode.json")
    if not oc_path.is_file():
        return 404, {"ok": False, "error": f"OpenCode config not found: {compact_home(oc_path)}"}
    try:
        raw = json.loads(oc_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return 500, {"ok": False, "error": f"Failed to read OpenCode config: {exc}"}
    if not isinstance(raw, dict):
        return 400, {"ok": False, "error": "OpenCode config top-level value is not a JSON object."}

    merged, changes = _compute_opencode_merged(raw, cfg)
    shadow_path, shadow_raw, shadow_err = _load_shadow_jsonc(oc_path)
    if shadow_err:
        return 409, {"ok": False, "error": shadow_err}
    shadow_merged: dict[str, Any] | None = None
    shadow_changes: list[str] = []
    if shadow_path is not None and shadow_raw is not None:
        shadow_merged, shadow_changes = _compute_shadow_merged(shadow_raw, shadow_path.name)
    all_changes = [*changes, *shadow_changes]

    if dry_run:
        return 200, {
            "ok": True,
            "dry_run": True,
            "target": "opencode",
            "config_path": compact_home(oc_path),
            "shadow_config_path": compact_home(shadow_path) if shadow_path else "",
            "changes": all_changes,
            "already_synced": len(all_changes) == 0,
            "preview_provider": build_opencode_provider(cfg),
            "message": "Dry-run preview only; merges provider.swapbay and allowlist without touching other entries.",
        }

    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    bak = _create_backup(oc_path, ts=stamp)
    if changes:
        write_json_atomic(oc_path, merged)
    shadow_bak: Path | None = None
    if shadow_path is not None and shadow_merged is not None and shadow_changes:
        shadow_bak = _create_backup(shadow_path, ts=stamp)
        write_json_atomic(shadow_path, shadow_merged)

    return 200, {
        "ok": True,
        "dry_run": False,
        "target": "opencode",
        "config_path": compact_home(oc_path),
        "shadow_config_path": compact_home(shadow_path) if shadow_path else "",
        "backup_path": str(bak),
        "shadow_backup_path": str(shadow_bak) if shadow_bak else "",
        "changes": all_changes,
        "models_configured": list(build_opencode_provider(cfg)["models"].keys()),
        "message": (
            f"Connected OpenCode (backup: {bak.name}"
            + (f", {shadow_bak.name}" if shadow_bak else "")
            + ")."
        ),
        "ts": now_iso(),
    }


def rollback_connector(
    target: str,
    cfg: SwapBayConfig,
    *,
    backup_path: str = "",
    opencode_path: Path | None = None,
    pi_path: Path | None = None,
    demo_store: Any | None = None,
) -> tuple[int, dict[str, Any]]:
    tgt = (target or "").strip().lower()
    if cfg.demo and demo_store is not None:
        ok, info = demo_store.rollback(tgt)
        if not ok:
            return 404, {"ok": False, "error": info}
        return 200, {
            "ok": True,
            "demo": True,
            "target": tgt,
            "restored_from": f"demo://backups/{info}",
            "message": f"Demo: rolled back {tgt} from {info}.",
            "ts": now_iso(),
        }

    if tgt == "opencode":
        target_path = opencode_path or expand_path("~/.config/opencode/opencode.json")
    elif tgt == "pi":
        target_path = pi_path or expand_path("~/.pi/agent/models.json")
    else:
        return 400, {"ok": False, "error": f"Rollback supported for opencode or pi (got '{tgt}')."}

    backups = _list_backups(target_path)
    if backup_path:
        cand = Path(backup_path).expanduser().resolve()
    elif backups:
        cand = Path(backups[0]["path"]).resolve()
    else:
        return 404, {"ok": False, "error": f"No {target_path.name}.bak-* backups found."}

    if (
        cand.parent != target_path.resolve().parent
        or not cand.name.startswith(f"{target_path.name}.bak-")
        or not cand.is_file()
    ):
        return 400, {"ok": False, "error": "Invalid backup path (must reside next to target config)."}

    try:
        parsed = json.loads(cand.read_text(encoding="utf-8"))
        if not isinstance(parsed, dict):
            return 400, {"ok": False, "error": "Backup file is not a valid JSON object."}
    except Exception as exc:
        return 400, {"ok": False, "error": f"Backup JSON parse error: {exc}"}

    mode = (target_path.stat().st_mode & 0o777) if target_path.exists() else 0o600
    tmp = target_path.with_name(f".{target_path.name}.rollback-tmp-{os.getpid()}")
    shutil.copy2(cand, tmp)
    try:
        os.chmod(tmp, mode)
    except OSError:
        pass
    os.replace(tmp, target_path)

    restored_shadow = ""
    if tgt == "opencode":
        suffix = cand.name[len(f"{target_path.name}.bak-"):]
        shadow_path = target_path.with_name(f"{target_path.stem}.jsonc")
        shadow_bak = target_path.with_name(f"{shadow_path.name}.bak-{suffix}")
        if shadow_path.is_file() and shadow_bak.is_file():
            s_mode = shadow_path.stat().st_mode & 0o777
            s_tmp = shadow_path.with_name(f".{shadow_path.name}.rollback-tmp-{os.getpid()}")
            shutil.copy2(shadow_bak, s_tmp)
            try:
                os.chmod(s_tmp, s_mode)
            except OSError:
                pass
            os.replace(s_tmp, shadow_path)
            restored_shadow = compact_home(shadow_bak)

    return 200, {
        "ok": True,
        "target": tgt,
        "config_path": compact_home(target_path),
        "restored_from": compact_home(cand),
        "restored_shadow_from": restored_shadow,
        "message": f"Rolled back {tgt} to {cand.name}.",
        "ts": now_iso(),
    }


def test_connector(
    target: str,
    cfg: SwapBayConfig,
    *,
    gateway_url: str | None = None,
) -> tuple[int, dict[str, Any]]:
    tgt = (target or "").strip().lower()
    if tgt not in ("pi", "opencode", "magpie"):
        return 400, {"ok": False, "error": f"Unsupported test target '{tgt}'."}

    gw = gateway_url or cfg.gateway_url
    model_id = cfg.mutex_lanes[0].model_id if cfg.mutex_lanes else "fast-mlx"
    payload = {
        "model": model_id,
        "messages": [
            {"role": "system", "content": "Reply with OK."},
            {"role": "user", "content": "Say OK only."},
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "swapbay_ping",
                    "description": "Read active local lane",
                    "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
                },
            }
        ],
        "tool_choice": "auto",
        "max_tokens": 64,
        "temperature": 0.1,
        "stream": False,
    }
    t0 = time.monotonic()
    ok_gw, gw_data, gw_err = http_json(f"{gw}/chat/completions", method="POST", payload=payload, timeout=30.0)
    elapsed_s = round(time.monotonic() - t0, 2)
    choice = ((gw_data or {}).get("choices") or [{}])[0] if isinstance(gw_data, dict) else {}
    msg = choice.get("message") if isinstance(choice, dict) else {}
    preview = str((msg or {}).get("content") or "").strip()[:120]

    return (200 if ok_gw else 502), {
        "ok": bool(ok_gw),
        "target": tgt,
        "gateway_probe": {
            "ok": bool(ok_gw),
            "elapsed_s": elapsed_s,
            "model_requested": model_id,
            "model_returned": str((gw_data or {}).get("model") or "") if isinstance(gw_data, dict) else "",
            "tool_schema_accepted": bool(ok_gw),
            "content_preview": preview,
            "error": gw_err if not ok_gw else "",
        },
        "message": (
            f"Verified {tgt} tool-call probe via {gw} ({elapsed_s}s)."
            if ok_gw
            else f"Probe failed for {tgt}: {gw_err}"
        ),
        "ts": now_iso(),
    }
