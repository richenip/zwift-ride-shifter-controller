"""Unit tests for TOML configuration loading and environment overrides."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zwift_shifter.config import load_config

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestConfig(unittest.TestCase):
    def test_loads_example_toml(self) -> None:
        cfg = load_config(REPO_ROOT / "config.example.toml")
        self.assertEqual(cfg.devices.trainer_protocol, "auto")
        self.assertEqual(cfg.devices.ble_adapter, "hci0")
        self.assertEqual(cfg.shifting.shift_style, "sequential")
        self.assertEqual(cfg.shifting.initial_gear, 12)
        self.assertEqual(len(cfg.shifting.effective_ratios), 24)
        self.assertAlmostEqual(cfg.rider.rider_weight_kg, 75.0)
        self.assertTrue(cfg.http.enabled)
        self.assertEqual(cfg.http.port, 8080)

    def test_env_overrides(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                "ZWIFT_SHIFTER_ADDRESS": "AA:BB:CC:11:22:33",
                "ZWIFT_TRAINER_PROTOCOL": "zwift",
                "ZWIFT_SHIFT_STYLE": "shimano_2x",
                "ZWIFT_INITIAL_GEAR": "8",
                "ZWIFT_HTTP_PORT": "9090",
                "ZWIFT_DEBUG_BLE": "true",
            },
            clear=False,
        ):
            cfg = load_config(None)
        self.assertEqual(cfg.devices.shifter_address, "AA:BB:CC:11:22:33")
        self.assertEqual(cfg.devices.trainer_protocol, "zwift")
        self.assertEqual(cfg.shifting.shift_style, "shimano_2x")
        self.assertEqual(cfg.shifting.initial_gear, 8)
        self.assertEqual(cfg.http.port, 9090)
        self.assertTrue(cfg.logging.debug_ble)

    def test_invalid_shift_style_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bad.toml"
            p.write_text('[shifting]\nshift_style = "invalid_mode"\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(p)


if __name__ == "__main__":
    unittest.main()
