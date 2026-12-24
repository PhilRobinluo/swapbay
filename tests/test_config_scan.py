"""Unit tests for config loading, protected ports, and synthetic host scanning."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from swapbay.config import (
    SUPPORTED_ENGINES,
    _check_harness_points_to_port,
    build_strata_launch_cmd,
    config_from_dict,
    infer_strata_hints,
    is_protected_weight_name,
    load_config,
    parse_vm_stat_free_gb,
    recommend_config,
    resolve_gguf_entry_file,
    resolve_omlx_model_dir,
    save_config,
    scan_host,
    scan_local_weights,
)


class TestConfigAndScan(unittest.TestCase):
    def test_parse_vm_stat_free_gb(self) -> None:
        sample = (
            "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
            "Pages free:                               100000.\n"
            "Pages inactive:                           200000.\n"
            "Pages speculative:                         50000.\n"
            "Pages purgeable:                           50000.\n"
        )
        # 400000 * 16384 / 1024^3 = 6.1035 GB
        self.assertEqual(parse_vm_stat_free_gb(sample), 6.1)

    def test_protected_weight_classification(self) -> None:
        self.assertTrue(is_protected_weight_name("bge-m3:latest"))
        self.assertTrue(is_protected_weight_name("~/Models/nomic-embed-text-v1.5"))
        self.assertTrue(is_protected_weight_name("whisper-large-v3-turbo"))
        self.assertTrue(is_protected_weight_name("my-custom-voice", frozenset({"my-custom-voice"})))
        self.assertFalse(is_protected_weight_name("~/Models/mlx/qwen-35b-a3b-6bit"))

    def test_forbidden_stop_ports_includes_gateway_and_protected(self) -> None:
        cfg = config_from_dict(
            {
                "gateway": {"port": 4999},
                "protected_lanes": [
                    {"id": "voice", "engine": "lmstudio", "port": 1234, "model_id": "voice-model"},
                    {"id": "emb", "engine": "ollama", "port": 11434, "model_id": "bge-m3:latest"},
                ],
                "mutex_lanes": [],
            }
        )
        self.assertIn(4999, cfg.forbidden_stop_ports)
        self.assertIn(1234, cfg.forbidden_stop_ports)
        self.assertIn(11434, cfg.forbidden_stop_ports)

    def test_scan_local_weights_synthetic_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mlx_dir = root / "Models" / "acme" / "qwen-demo-mlx"
            mlx_dir.mkdir(parents=True)
            (mlx_dir / "config.json").write_text("{}", encoding="utf-8")
            (mlx_dir / "model.safetensors").write_bytes(b"x" * 1024)

            gguf_file = root / "Models" / "big-demo.gguf"
            gguf_file.write_bytes(b"g" * 2048)

            emb_dir = root / "Models" / "bge-m3-local"
            emb_dir.mkdir(parents=True)
            (emb_dir / "config.json").write_text("{}", encoding="utf-8")
            (emb_dir / "model.safetensors").write_bytes(b"e" * 512)

            hf_snap = root / "hub" / "models--org--coder-mlx" / "snapshots" / "abc123"
            hf_snap.mkdir(parents=True)
            (hf_snap / "config.json").write_text("{}", encoding="utf-8")
            (hf_snap / "weights.safetensors").write_bytes(b"h" * 512)

            res = scan_local_weights(
                weight_dirs=[root / "Models", root / "hub"],
                include_ollama_api=False,
            )
            self.assertEqual(res["count"], 4)
            by_name = {w["display_name"]: w for w in res["weights"]}
            self.assertEqual(by_name["qwen-demo-mlx"]["format"], "mlx")
            self.assertFalse(by_name["qwen-demo-mlx"]["protected"])
            self.assertEqual(by_name["big-demo.gguf"]["format"], "gguf")
            self.assertTrue(by_name["bge-m3-local"]["protected"])
            self.assertEqual(by_name["coder-mlx"]["source"], "huggingface")

    def test_recommend_config_ram_tiers(self) -> None:
        engines = [
            {"id": "omlx", "installed": True, "running": False, "binary_path": "omlx", "served_models": []},
            {"id": "strata", "installed": True, "running": False, "binary_path": "strata", "served_models": []},
            {"id": "lmstudio", "installed": True, "running": False, "binary_path": "lms", "served_models": []},
        ]
        weights = [
            {"id": "mlx/a", "display_name": "a", "format": "mlx", "size_gb": 18.0, "path": "~/Models/a", "protected": False},
            {"id": "gguf/b", "display_name": "b.gguf", "format": "gguf", "size_gb": 48.0, "path": "~/Models/b.gguf", "protected": False},
        ]
        c36 = recommend_config({"total_memory_gb": 32.0, "memory_tier": "36gb-"}, engines, weights)
        c64 = recommend_config({"total_memory_gb": 64.0, "memory_tier": "48-64gb"}, engines, weights)
        c128 = recommend_config({"total_memory_gb": 128.0, "memory_tier": "96gb+"}, engines, weights)
        self.assertEqual(c36["mutex_lanes"][0]["context_label"], "64K")
        self.assertEqual(c64["mutex_lanes"][0]["context_label"], "256K")
        self.assertEqual(c128["mutex_lanes"][0]["context_label"], "1M")

    def test_env_overrides_and_save_load(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "swapbay.json"
            raw = {
                "gateway": {"host": "127.0.0.1", "port": 4400, "cooldown_s": 45},
                "hardware": {"memory_gb": 64},
                "protected_lanes": [],
                "mutex_lanes": [
                    {"id": "fast", "label": "Fast", "engine": "omlx", "model_id": "fast", "port": 8000, "format": "mlx"}
                ],
            }
            save_config(config_from_dict(raw), cfg_path)
            with mock.patch.dict(os.environ, {"SWAPBAY_CONFIG": str(cfg_path), "SWAPBAY_PORT": "4499", "SWAPBAY_DEMO": "0"}):
                loaded = load_config()
                self.assertEqual(loaded.port, 4499)
                self.assertEqual(loaded.cooldown_s, 45.0)
                self.assertEqual(loaded.mutex_lanes[0].stop_timeout_s, 25.0)

    def test_scan_host_mocked(self) -> None:
        def fake_cmd(cmd, **kwargs):
            if "brand_string" in cmd:
                return True, "Apple M-Series Test\n", ""
            if "hw.memsize" in cmd:
                return True, str(128 * (1024 ** 3)), ""
            if cmd == ["vm_stat"]:
                return True, "page size of 16384 bytes\nPages free: 500000.\n", ""
            return False, "", ""

        with tempfile.TemporaryDirectory() as td:
            report = scan_host(
                port=4375,
                weight_dirs=[Path(td)],
                probe_ports=False,
                cmd_runner=fake_cmd,
                port_fn=lambda _p: False,
            )
            self.assertEqual(report["hardware"]["total_memory_gb"], 128.0)
            self.assertEqual(report["hardware"]["memory_tier"], "96gb+")
            self.assertIsInstance(json.dumps(report), str)

    def test_no_personal_paths_or_private_provider_names(self) -> None:
        omlx_cands = SUPPORTED_ENGINES["omlx"]["candidate_paths"]
        self.assertFalse(any("venv" in p or "bench" in p for p in omlx_cands))
        with tempfile.TemporaryDirectory() as td:
            oc = Path(td) / "opencode.json"
            oc.write_text('{"provider": {"other-proxy": {"baseURL": "http://127.0.0.1:4375/v1"}}}', encoding="utf-8")
            self.assertFalse(_check_harness_points_to_port("opencode", oc, 4375))
            oc.write_text('{"provider": {"swapbay": {"baseURL": "http://127.0.0.1:4375/v1"}}}', encoding="utf-8")
            self.assertTrue(_check_harness_points_to_port("opencode", oc, 4375))

    def test_engine_command_generation_contracts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            model_dir = root / "org" / "sample-mlx"
            model_dir.mkdir(parents=True)
            (model_dir / "config.json").write_text("{}", encoding="utf-8")
            (model_dir / "model.safetensors").write_bytes(b"x")

            shard_dir = root / "org" / "Qwen3.8-Sample-GGUF"
            shard_dir.mkdir(parents=True)
            s1 = shard_dir / "sample-IQ3_S-00001-of-00002.gguf"
            s2 = shard_dir / "sample-IQ3_S-00002-of-00002.gguf"
            s1.write_bytes(b"1")
            s2.write_bytes(b"2")

            self.assertEqual(resolve_omlx_model_dir(model_dir), str(model_dir.parent))
            self.assertEqual(resolve_omlx_model_dir(model_dir.parent), str(model_dir.parent))
            self.assertEqual(resolve_gguf_entry_file(shard_dir), str(s1))
            self.assertEqual(infer_strata_hints(shard_dir), ("iq3_s", "qwen"))

            engines = [
                {"id": "omlx", "installed": True, "running": False, "binary_path": "omlx", "served_models": []},
                {"id": "rapid-mlx", "installed": True, "running": False, "binary_path": "rapid-mlx", "served_models": []},
                {"id": "strata", "installed": True, "running": False, "binary_path": "strata", "served_models": []},
                {"id": "llama-server", "installed": True, "running": False, "binary_path": "llama-server", "served_models": []},
            ]
            weights = [
                {"id": "mlx/sample", "display_name": "sample-mlx", "format": "mlx", "size_gb": 20.0, "path": str(model_dir), "protected": False, "source": "local"},
                {"id": "gguf/sample", "display_name": shard_dir.name, "format": "gguf", "size_gb": 60.0, "path": str(shard_dir), "protected": False, "source": "local"},
            ]
            rec = recommend_config({"total_memory_gb": 128.0, "memory_tier": "96gb+"}, engines, weights)
            by_eng = {m["engine"]: m["start_cmd"] for m in rec["mutex_lanes"]}

            # oMLX uses parent directory, not single model folder
            self.assertEqual(by_eng["omlx"][by_eng["omlx"].index("--model-dir") + 1], str(model_dir.parent))
            # Rapid-MLX takes model positionally right after `serve` (no --model flag)
            self.assertNotIn("--model", by_eng["rapid-mlx"])
            self.assertEqual(by_eng["rapid-mlx"][:3], ["rapid-mlx", "serve", str(model_dir)])
            self.assertIn("--no-preflight", by_eng["rapid-mlx"])
            self.assertIn("--disable-disk-caches", by_eng["rapid-mlx"])
            # Strata passes explicit quant/family hints and offline-safe defaults
            self.assertIn("--model", by_eng["strata"])
            self.assertEqual(by_eng["strata"][by_eng["strata"].index("--model") + 1], "iq3_s")
            self.assertEqual(by_eng["strata"][by_eng["strata"].index("--family") + 1], "qwen")
            self.assertEqual(by_eng["strata"][by_eng["strata"].index("--vision") + 1], "off")
            self.assertEqual(by_eng["strata"][by_eng["strata"].index("--tune") + 1], "skip")
            self.assertEqual(by_eng["strata"][by_eng["strata"].index("--access") + 1], "local")
            # llama-server resolves shard dir to first .gguf shard
            self.assertEqual(by_eng["llama-server"][by_eng["llama-server"].index("-m") + 1], str(s1))

            # Generic strata helper omits quant/family cleanly when undetectable
            generic_cmd = build_strata_launch_cmd("strata", "~/Models/custom.gguf", "128K", 8089)
            self.assertNotIn("--model", generic_cmd)
            self.assertNotIn("--family", generic_cmd)
            self.assertIn("--model-path", generic_cmd)

    def test_ollama_only_non_embed_label(self) -> None:
        engines = [
            {"id": "ollama", "installed": True, "running": True, "binary_path": "ollama", "served_models": []},
        ]
        weights = [
            {"id": "ollama:qwen3:8b", "display_name": "qwen3:8b", "format": "gguf", "size_gb": 5.0, "path": "ollama://qwen3:8b", "protected": False, "source": "ollama"},
        ]
        rec = recommend_config({"total_memory_gb": 64.0, "memory_tier": "48-64gb"}, engines, weights)
        self.assertEqual(rec["mutex_lanes"], [])
        self.assertEqual(len(rec["protected_lanes"]), 1)
        self.assertEqual(rec["protected_lanes"][0]["model_id"], "qwen3:8b")
        self.assertEqual(rec["protected_lanes"][0]["id"], "ollama-protected")


if __name__ == "__main__":
    unittest.main()
