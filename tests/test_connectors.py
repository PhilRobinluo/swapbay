"""Unit tests for Pi, OpenCode (json + jsonc shadow), Magpie, and Demo connectors."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from swapbay.config import config_from_dict
from swapbay.connectors import apply_connector, build_magpie_command, get_connectors_status, rollback_connector
from swapbay.demo import DemoConnectorStore, build_demo_config


class TestConnectors(unittest.TestCase):
    def _cfg(self):
        return config_from_dict(
            {
                "gateway": {"port": 4375},
                "mutex_lanes": [
                    {"id": "fast-mlx", "label": "Fast MLX", "engine": "omlx", "model_id": "fast-mlx", "port": 8000, "context_length": 1048576, "max_tokens": 16384},
                    {"id": "heavy-gguf", "label": "Heavy 256K", "engine": "strata", "model_id": "heavy-gguf", "port": 8089, "context_length": 262144, "max_tokens": 16384},
                ],
            }
        )

    def test_opencode_json_and_shadow_jsonc_apply_and_rollback(self) -> None:
        cfg = self._cfg()
        with tempfile.TemporaryDirectory() as td:
            oc_json = Path(td) / "opencode.json"
            oc_jsonc = Path(td) / "opencode.jsonc"
            orig_json = {"provider": {"other": {"name": "keep"}}, "enabled_providers": ["other"], "disabled_providers": ["swapbay"]}
            orig_jsonc = {"enabled_providers": ["other"], "disabled_providers": ["swapbay"]}
            oc_json.write_text(json.dumps(orig_json, indent=2), encoding="utf-8")
            oc_jsonc.write_text(json.dumps(orig_jsonc, indent=2), encoding="utf-8")

            c_dry, r_dry = apply_connector("opencode", cfg, dry_run=True, opencode_path=oc_json)
            self.assertEqual(c_dry, 200)
            self.assertTrue(r_dry["dry_run"])
            self.assertEqual(json.loads(oc_json.read_text(encoding="utf-8")), orig_json)

            c_app, r_app = apply_connector("opencode", cfg, dry_run=False, opencode_path=oc_json)
            self.assertEqual(c_app, 200)
            self.assertTrue(Path(r_app["backup_path"]).is_file())
            self.assertTrue(Path(r_app["shadow_backup_path"]).is_file())

            merged_json = json.loads(oc_json.read_text(encoding="utf-8"))
            merged_jsonc = json.loads(oc_jsonc.read_text(encoding="utf-8"))
            self.assertIn("swapbay", merged_json["provider"])
            self.assertIn("other", merged_json["provider"])
            self.assertIn("swapbay", merged_json["enabled_providers"])
            self.assertNotIn("swapbay", merged_json["disabled_providers"])
            self.assertIn("swapbay", merged_jsonc["enabled_providers"])
            self.assertNotIn("swapbay", merged_jsonc["disabled_providers"])

            st = get_connectors_status(cfg, opencode_path=oc_json, pi_path=Path(td) / "missing.json")
            oc_entry = next(c for c in st["connectors"] if c["id"] == "opencode")
            self.assertEqual(oc_entry["status"], "connected")

            c_rb, _ = rollback_connector("opencode", cfg, backup_path=r_app["backup_path"], opencode_path=oc_json)
            self.assertEqual(c_rb, 200)
            self.assertEqual(json.loads(oc_json.read_text(encoding="utf-8")), orig_json)
            self.assertEqual(json.loads(oc_jsonc.read_text(encoding="utf-8")), orig_jsonc)

    def test_pi_apply_and_rollback(self) -> None:
        cfg = self._cfg()
        with tempfile.TemporaryDirectory() as td:
            pi_path = Path(td) / "models.json"
            orig = {"providers": {"keep-me": {"baseUrl": "http://example.invalid/v1"}}}
            pi_path.write_text(json.dumps(orig, indent=2), encoding="utf-8")

            c_app, r_app = apply_connector("pi", cfg, opencode_path=None, pi_path=pi_path)
            self.assertEqual(c_app, 200)
            updated = json.loads(pi_path.read_text(encoding="utf-8"))
            self.assertIn("keep-me", updated["providers"])
            self.assertIn("swapbay", updated["providers"])

            c_rb, _ = rollback_connector("pi", cfg, backup_path=r_app["backup_path"], pi_path=pi_path)
            self.assertEqual(c_rb, 200)
            self.assertEqual(json.loads(pi_path.read_text(encoding="utf-8")), orig)

    def test_magpie_command_and_dry_run(self) -> None:
        cfg = self._cfg()
        cmd = build_magpie_command(cfg)
        self.assertEqual(cmd[:4], ["magpie", "provider", "add", "swapbay"])
        self.assertIn("url=http://127.0.0.1:4375/v1", cmd)
        code, res = apply_connector("magpie", cfg, dry_run=True)
        self.assertEqual(code, 200)
        self.assertIn("/v1/messages", res["message"])
        self.assertIn("/v1/responses", res["message"])

    def test_demo_store_zero_disk_writes(self) -> None:
        cfg = build_demo_config()
        store = DemoConnectorStore()
        c_app, r_app = apply_connector("opencode", cfg, demo_store=store)
        self.assertEqual(c_app, 200)
        self.assertTrue(r_app["backup_path"].startswith("demo://"))
        st = get_connectors_status(cfg, demo_store=store)
        oc = next(c for c in st["connectors"] if c["id"] == "opencode")
        self.assertEqual(oc["status"], "connected")
        c_rb, _ = rollback_connector("opencode", cfg, demo_store=store)
        self.assertEqual(c_rb, 200)
        st2 = get_connectors_status(cfg, demo_store=store)
        oc2 = next(c for c in st2["connectors"] if c["id"] == "opencode")
        self.assertEqual(oc2["status"], "available")


if __name__ == "__main__":
    unittest.main()
