"""SwapBay command-line interface."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .config import (
    DEFAULT_PORT,
    config_from_dict,
    get_config_path,
    get_env_port,
    load_config,
    save_config,
    scan_host,
)
from .connectors import apply_connector, get_connectors_status, rollback_connector, test_connector
from .server import SwapBayApp, run_server
from .utils import compact_home, http_json


def _cmd_up(args: argparse.Namespace) -> int:
    return run_server(host=args.host, port=args.port, config_path=args.config, demo=True if args.demo else None)


def _cmd_demo(args: argparse.Namespace) -> int:
    return run_server(host=args.host, port=args.port, demo=True)


def _cmd_scan(args: argparse.Namespace) -> int:
    port = args.port if args.port is not None else get_env_port(DEFAULT_PORT)
    report = scan_host(port=port)
    if args.write:
        out_cfg = config_from_dict(report["recommended_config"], demo=False)
        written = save_config(out_cfg, args.output)
        report["written_config_path"] = compact_home(written)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    hw = report["hardware"]
    print(f"SwapBay Host Scan (read-only)")
    print(f"  Chip / RAM : {hw['chip']} · {hw['total_memory_gb']} GB ({hw['memory_tier']})")
    if hw.get("free_memory_gb") is not None:
        print(f"  Free RAM   : {hw['free_memory_gb']} GB ({hw['free_memory_pct']}%)")
    print(f"  Free Disk  : {hw['disk_free_gb']} GB / {hw['disk_total_gb']} GB")
    print("\nEngines:")
    for e in report["engines"]:
        st = "running" if e["running"] else ("installed" if e["installed"] else "missing")
        models = f" [{', '.join(e['served_models'][:2])}]" if e["served_models"] else ""
        print(f"  - {e['label']:<10} :{e['default_port']:<5} {st}{models}")
    ws = report["weights_summary"]
    print(f"\nLocal Weights: {ws['count']} found ({ws['mlx_count']} MLX, {ws['gguf_count']} GGUF, {ws['protected_count']} protected)")
    for w in report["weights"][:12]:
        tag = " [protected]" if w["protected"] else ""
        print(f"  - {w['display_name']} ({w['format'].upper()}, {w['size_gb']} GB){tag}")
    print("\nHarnesses:")
    for h in report["harnesses"]:
        st = "-> swapbay" if h["points_to_swapbay"] else ("installed" if h["installed"] else "missing")
        print(f"  - {h['label']:<12} {st}")
    if args.write:
        print(f"\nWrote recommended config to {report['written_config_path']}")
    else:
        print(f"\nRun `swapbay scan --write` to save {compact_home(get_config_path())}")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    port = args.port if args.port is not None else get_env_port(DEFAULT_PORT)
    url = f"http://127.0.0.1:{port}"
    ok, lanes, err = http_json(f"{url}/api/lanes", timeout=2.0)
    if not ok or not isinstance(lanes, dict):
        print(f"SwapBay is not responding on {url} ({err}). Start it with `swapbay demo` or `swapbay up`.")
        return 1
    if args.json:
        print(json.dumps(lanes, ensure_ascii=False, indent=2))
        return 0
    tag = " [DEMO]" if lanes.get("demo") else ""
    print(f"SwapBay{tag} ({url})")
    print(f"  Active bay : {lanes.get('active_label')} ({lanes.get('active_lane')}, :{lanes.get('active_port')})")
    print(f"  Status     : {lanes.get('status')} — {lanes.get('status_message')}")
    print(f"  In-flight  : {lanes.get('in_flight')} · Queued: {lanes.get('queued')} · Cooldown: {lanes.get('cooldown_remaining_s')}s")
    print(f"  Protected  : {', '.join(f':{p}' for p in lanes.get('forbidden_stop_ports', []))}")
    return 0


def _cmd_switch(args: argparse.Namespace) -> int:
    port = args.port if args.port is not None else get_env_port(DEFAULT_PORT)
    url = f"http://127.0.0.1:{port}/api/lanes/switch"
    ok, data, err = http_json(
        url,
        method="POST",
        payload={"lane": args.lane, "force": bool(args.force), "wait": bool(args.wait)},
        timeout=180.0 if args.wait else 10.0,
    )
    if not ok:
        print(f"Switch failed: {err}", file=sys.stderr)
        return 1
    print(json.dumps(data, ensure_ascii=False, indent=2) if args.json else (data.get("message") or "OK"))
    return 0


def _cmd_connect(args: argparse.Namespace) -> int:
    cfg = load_config(path=args.config, port_override=args.port)
    target = args.target
    if args.check:
        status = get_connectors_status(cfg)
        match = next((c for c in status["connectors"] if c["id"] == target), None)
        if args.json:
            print(json.dumps(match or status, ensure_ascii=False, indent=2))
        elif match:
            print(f"{match['name']}: {match['status']} ({match.get('config_path') or 'n/a'})")
            if match.get("note"):
                print(f"  {match['note']}")
        return 0
    if args.rollback:
        code, res = rollback_connector(target, cfg)
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else (res.get("message") or res.get("error")))
        return 0 if code < 400 else 1
    code, res = apply_connector(target, cfg, dry_run=bool(args.dry_run))
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(res.get("message") or res.get("error"))
        for ch in res.get("changes") or []:
            print(f"  - {ch}")
        if res.get("command_str"):
            print(f"  $ {res['command_str']}")
    if code >= 400:
        return 1
    if args.test and not args.dry_run:
        tcode, tres = test_connector(target, cfg)
        print(tres.get("message") or tres.get("error"))
        return 0 if tcode < 400 else 1
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    cfg = load_config(path=args.config, port_override=args.port)
    app = SwapBayApp(cfg, reconcile=False)
    report = app.get_doctor()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["all_ok"] else 1
    print(f"SwapBay Doctor v{report['version']}")
    for c in report["checks"]:
        mark = "OK  " if c["ok"] else "WARN"
        print(f"  [{mark}] {c['label']}: {c['detail']}")
    if not report["all_ok"]:
        print("\nNext step: run `swapbay scan --write` (if config is missing) or fix any [WARN] entries above.")
    return 0 if report["all_ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="swapbay",
        description="SwapBay — One local port. Every engine. Zero OOM.",
    )
    parser.add_argument("--version", action="version", version=f"swapbay {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_up = sub.add_parser("up", help="Start the SwapBay gateway and switchboard UI")
    p_up.add_argument("--config", type=Path, default=None, help="Path to config.json (overrides SWAPBAY_CONFIG)")
    p_up.add_argument("--host", default=None)
    p_up.add_argument("--port", type=int, default=None)
    p_up.add_argument("--demo", action="store_true", help="Run in pure in-memory demo sandbox mode")
    p_up.set_defaults(func=_cmd_up)

    p_demo = sub.add_parser("demo", help="Start the interactive 128 GB demo switchboard (no local models required)")
    p_demo.add_argument("--host", default=None)
    p_demo.add_argument("--port", type=int, default=None)
    p_demo.set_defaults(func=_cmd_demo)

    p_scan = sub.add_parser("scan", help="Read-only scan of Apple Silicon RAM, engines, weights, and harnesses")
    p_scan.add_argument("--write", action="store_true", help="Write recommended config to ~/.config/swapbay/config.json")
    p_scan.add_argument("--output", type=Path, default=None)
    p_scan.add_argument("--port", type=int, default=None)
    p_scan.add_argument("--json", action="store_true")
    p_scan.set_defaults(func=_cmd_scan)

    p_status = sub.add_parser("status", help="Show active bay status from a running SwapBay server")
    p_status.add_argument("--port", type=int, default=None)
    p_status.add_argument("--json", action="store_true")
    p_status.set_defaults(func=_cmd_status)

    p_switch = sub.add_parser("switch", help="Switch the active mutually exclusive heavy bay")
    p_switch.add_argument("lane")
    p_switch.add_argument("--force", action="store_true", help="Bypass anti-ping-pong cooldown lock")
    p_switch.add_argument("--wait", action="store_true")
    p_switch.add_argument("--port", type=int, default=None)
    p_switch.add_argument("--json", action="store_true")
    p_switch.set_defaults(func=_cmd_switch)

    p_conn = sub.add_parser("connect", help="Inspect, preview, connect, or roll back a harness")
    p_conn.add_argument("target", choices=("pi", "opencode", "magpie"))
    p_conn.add_argument("--config", type=Path, default=None, help="Path to config.json (overrides SWAPBAY_CONFIG)")
    p_conn.add_argument("--dry-run", action="store_true")
    p_conn.add_argument("--check", action="store_true")
    p_conn.add_argument("--rollback", action="store_true")
    p_conn.add_argument("--test", action="store_true")
    p_conn.add_argument("--port", type=int, default=None)
    p_conn.add_argument("--json", action="store_true")
    p_conn.set_defaults(func=_cmd_connect)

    p_doc = sub.add_parser("doctor", help="Check Python, lsof, config, engines, and protected ports")
    p_doc.add_argument("--config", type=Path, default=None, help="Path to config.json (overrides SWAPBAY_CONFIG)")
    p_doc.add_argument("--port", type=int, default=None)
    p_doc.add_argument("--json", action="store_true")
    p_doc.set_defaults(func=_cmd_doctor)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))
