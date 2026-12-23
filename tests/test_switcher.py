"""Unit tests for MutexLaneSwitcher safety invariants."""

from __future__ import annotations

import threading
import time
import unittest

from swapbay.config import config_from_dict
from swapbay.switcher import MutexLaneSwitcher, stop_lane_process


def _make_cfg(cooldown_s: float = 60.0):
    return config_from_dict(
        {
            "gateway": {"port": 4375, "cooldown_s": cooldown_s, "default_lane": "fast-mlx"},
            "hardware": {"memory_gb": 128},
            "protected_lanes": [
                {"id": "voice", "label": "Voice", "engine": "lmstudio", "model_id": "voice-model", "port": 1234},
            ],
            "mutex_lanes": [
                {
                    "id": "fast-mlx",
                    "label": "Fast MLX",
                    "engine": "omlx",
                    "model_id": "fast-mlx",
                    "port": 8000,
                    "format": "mlx",
                    "model_path": "~/Models/mlx/fast",
                    "start_timeout_s": 5.0,
                },
                {
                    "id": "heavy-gguf",
                    "label": "Heavy GGUF",
                    "engine": "strata",
                    "model_id": "heavy-gguf",
                    "port": 8089,
                    "format": "gguf",
                    "model_path": "~/Models/gguf/heavy.gguf",
                    "mem_tight": True,
                    "start_timeout_s": 5.0,
                },
            ],
        },
        demo=False,
    )


class TestMutexLaneSwitcher(unittest.TestCase):
    def test_wait_to_drain_before_stop(self) -> None:
        cfg = _make_cfg(cooldown_s=0)
        events: list[str] = []
        online = {"fast-mlx"}

        def start_fn(lid, ov=None):
            events.append(f"start:{lid}")
            online.add(lid)
            return True, None, ""

        def stop_fn(lid, proc):
            events.append(f"stop:{lid}")
            online.discard(lid)
            return True, "ok"

        def probe_fn(lid):
            return (lid in online), ([lid] if lid in online else [])

        sw = MutexLaneSwitcher(
            cfg,
            start_fn=start_fn,
            stop_fn=stop_fn,
            probe_fn=probe_fn,
            persist=False,
            memory_settle_max_s=0,
            poll_interval_s=0.02,
        )
        sw.reconcile_on_startup()
        sw.begin_in_flight_for_test("fast-mlx")

        code, res = sw.request_switch("heavy-gguf", force=True, wait=False)
        self.assertEqual(code, 202)
        self.assertEqual(res["state"]["status"], "draining")
        time.sleep(0.08)
        self.assertNotIn("stop:fast-mlx", events)

        events.append("release")
        sw.release_lane("fast-mlx")

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and sw.get_active_lane_id() != "heavy-gguf":
            time.sleep(0.02)
        self.assertEqual(sw.get_active_lane_id(), "heavy-gguf")
        self.assertLess(events.index("release"), events.index("stop:fast-mlx"))

    def test_cooldown_queues_and_force_overrides(self) -> None:
        cfg = _make_cfg(cooldown_s=60.0)
        online = {"fast-mlx"}

        sw = MutexLaneSwitcher(
            cfg,
            start_fn=lambda lid, ov=None: (online.add(lid) or True, None, ""),
            stop_fn=lambda lid, proc: (online.discard(lid) or True, "ok"),
            probe_fn=lambda lid: (lid in online, [lid] if lid in online else []),
            persist=False,
            memory_settle_max_s=0,
            poll_interval_s=0.02,
        )
        sw.reconcile_on_startup()
        c1, r1 = sw.request_switch("heavy-gguf", force=False, wait=True, timeout_s=2.0)
        self.assertEqual(c1, 200)
        self.assertEqual(sw.get_active_lane_id(), "heavy-gguf")

        # Immediately request switch back without force -> blocked by 60s cooldown
        c2, r2 = sw.request_switch("fast-mlx", force=False, wait=False)
        self.assertEqual(c2, 202)
        self.assertTrue(r2.get("queued"))
        self.assertTrue(r2.get("cooldown_active"))
        self.assertEqual(sw.get_active_lane_id(), "heavy-gguf")

        # Force overrides cooldown
        c3, _ = sw.request_switch("fast-mlx", force=True, wait=True, timeout_s=2.0)
        self.assertEqual(c3, 200)
        self.assertEqual(sw.get_active_lane_id(), "fast-mlx")

    def test_failed_start_rolls_back_to_previous_lane(self) -> None:
        cfg = _make_cfg(cooldown_s=0.0)
        online = {"fast-mlx"}

        def start_fn(lid, ov=None):
            if lid == "heavy-gguf":
                return False, None, "OOM simulated"
            online.add(lid)
            return True, None, ""

        sw = MutexLaneSwitcher(
            cfg,
            start_fn=start_fn,
            stop_fn=lambda lid, proc: (online.discard(lid) or True, "ok"),
            probe_fn=lambda lid: (lid in online, [lid] if lid in online else []),
            persist=False,
            memory_settle_max_s=0,
            poll_interval_s=0.02,
        )
        sw.reconcile_on_startup()
        code, res = sw.request_switch("heavy-gguf", force=True, wait=True, timeout_s=2.0)
        self.assertEqual(code, 500)
        self.assertEqual(sw.get_active_lane_id(), "fast-mlx")
        self.assertEqual(res["state"]["rolled_back_to"], "fast-mlx")

    def test_protected_port_cannot_be_stopped(self) -> None:
        cfg = _make_cfg()
        bad_lane = cfg.mutex_lanes[0]
        bad_lane.port = 1234
        ok, msg = stop_lane_process(bad_lane, None, forbidden_ports=cfg.forbidden_stop_ports)
        self.assertFalse(ok)
        self.assertIn("protected", msg.lower())

    def test_assign_model_guards(self) -> None:
        cfg = _make_cfg()
        fake_scan = {
            "weights": [
                {"id": "mlx/alt", "display_name": "alt-mlx", "path": "~/Models/mlx/alt", "format": "mlx", "size_gb": 18.0, "protected": False},
                {"id": "gguf/big", "display_name": "big.gguf", "path": "~/Models/gguf/big.gguf", "format": "gguf", "size_gb": 48.0, "protected": False},
                {"id": "mlx/voice", "display_name": "voice-model", "path": "~/Models/mlx/voice", "format": "mlx", "size_gb": 14.0, "protected": True},
            ]
        }
        sw = MutexLaneSwitcher(cfg, persist=False, weights_fn=lambda _f: fake_scan)

        # Format mismatch -> 400
        c_fmt, _ = sw.assign_model("fast-mlx", model_path="~/Models/gguf/big.gguf")
        self.assertEqual(c_fmt, 400)

        # Protected weight -> 403
        c_prot, _ = sw.assign_model("fast-mlx", model_path="~/Models/mlx/voice")
        self.assertEqual(c_prot, 403)

        # Valid MLX mount -> 200
        c_ok, r_ok = sw.assign_model("fast-mlx", model_path="~/Models/mlx/alt")
        self.assertEqual(c_ok, 200)
        self.assertTrue(r_ok["state"]["lanes"][0]["is_overridden"])

        # Reset -> 200
        c_rst, r_rst = sw.assign_model("fast-mlx", reset=True)
        self.assertEqual(c_rst, 200)
        self.assertFalse(r_rst["state"]["lanes"][0]["is_overridden"])


if __name__ == "__main__":
    unittest.main()
