"""Async integration tests for BLE candidate selection, shifting, Standby, and persistence."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from zwift_shifter.config import AppConfig
from zwift_shifter.controller import ShifterController, select_best_candidates
from zwift_shifter.protobuf_wire import decode_fields, encode_varint_field
from zwift_shifter.protocol import (
    FTMS_SERVICE_UUID,
    OPCODE_RIDE_KEYPAD_STATUS,
    ZWIFT_MANUFACTURER_ID,
    ZWIFT_RIDE_DEVICE_ID_LEFT,
    ZWIFT_RIDE_DEVICE_ID_RIGHT,
    ZWIFT_SERVICE_UUID_MODERN,
    RideButton,
)
from zwift_shifter.shifter import DiscoveredCandidate


def _ride_frame(pressed: RideButton) -> bytes:
    return bytes([OPCODE_RIDE_KEYPAD_STATUS]) + encode_varint_field(
        1, (~int(pressed)) & 0xFFFFFFFF
    )


def _isolated_config(tmp_dir: str) -> AppConfig:
    cfg = AppConfig()
    state_path = str(Path(tmp_dir) / "state.json")
    sync_path = str(Path(tmp_dir) / "runtime_state.json")
    cfg.supervisor.state_file = state_path
    cfg.supervisor.persistent_state_read_paths = (state_path,)
    cfg.supervisor.runtime_state_sync_file = sync_path
    return cfg


class TestDiscoveryAndController(unittest.IsolatedAsyncioTestCase):
    def test_select_best_candidates_prefers_left_shifter_and_zwift_trainer(self) -> None:
        cfg = AppConfig()
        candidates = [
            DiscoveredCandidate(
                address="11:11:11:11:11:11",
                name="Zwift SF2",
                service_uuids=(ZWIFT_SERVICE_UUID_MODERN,),
                manufacturer_data={ZWIFT_MANUFACTURER_ID: bytes([ZWIFT_RIDE_DEVICE_ID_RIGHT])},
            ),
            DiscoveredCandidate(
                address="22:22:22:22:22:22",
                name="Zwift SF2",
                service_uuids=(ZWIFT_SERVICE_UUID_MODERN,),
                manufacturer_data={ZWIFT_MANUFACTURER_ID: bytes([ZWIFT_RIDE_DEVICE_ID_LEFT])},
            ),
            DiscoveredCandidate(
                address="33:33:33:33:33:33",
                name="KICKR CORE 1234",
                service_uuids=(FTMS_SERVICE_UUID, ZWIFT_SERVICE_UUID_MODERN),
                manufacturer_data={},
            ),
            DiscoveredCandidate(
                address="44:44:44:44:44:44",
                name="Random FTMS Bike",
                service_uuids=(FTMS_SERVICE_UUID,),
                manufacturer_data={},
            ),
        ]

        shifter, trainer = select_best_candidates(candidates, cfg)
        self.assertIsNotNone(shifter)
        self.assertIsNotNone(trainer)
        assert shifter is not None and trainer is not None
        self.assertEqual(shifter.address, "22:22:22:22:22:22")
        self.assertEqual(trainer.address, "33:33:33:33:33:33")

    async def test_end_to_end_zwift_ride_paddles_shift_trainer_cog(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _isolated_config(tmp)
            cfg.shifting.initial_gear = 12
            cfg.shifting.debounce_ms = 0
            cfg.shifting.repeat_initial_ms = 0

            controller = ShifterController(cfg, mock=True)
            run_task = asyncio.create_task(controller.run())
            await asyncio.sleep(0.05)

            try:
                self.assertEqual(controller.gearbox.current_gear, 12)
                self.assertEqual(controller.trainer.last_applied_gear, 12)
                self.assertEqual(len(controller.trainer.sent_payloads), 1)

                controller.shifter.inject_raw_packet(_ride_frame(RideButton.SHIFT_UP_R))
                await asyncio.sleep(0.03)
                controller.shifter.inject_raw_packet(_ride_frame(RideButton.NONE))
                await asyncio.sleep(0.02)

                self.assertEqual(controller.gearbox.current_gear, 13)
                self.assertAlmostEqual(controller.gearbox.current_ratio, 2.61)

                controller.shifter.inject_raw_packet(_ride_frame(RideButton.SHIFT_DOWN_L))
                await asyncio.sleep(0.02)
                controller.shifter.inject_raw_packet(_ride_frame(RideButton.NONE))
                controller.shifter.inject_raw_packet(_ride_frame(RideButton.SHIFT_UP_L))
                await asyncio.sleep(0.03)
                controller.shifter.inject_raw_packet(_ride_frame(RideButton.NONE))

                self.assertEqual(controller.gearbox.current_gear, 11)
                self.assertEqual(controller.trainer.last_applied_gear, 11)

                gear_num, ratio, raw_tx = controller.trainer.sent_payloads[-1]
                self.assertEqual(gear_num, 11)
                self.assertAlmostEqual(ratio, 2.22)
                self.assertEqual(raw_tx[0], 0x04)
                outer = decode_fields(raw_tx[1:])
                phys = decode_fields(outer[5][0])
                self.assertEqual(phys[2], [22200])
            finally:
                controller.request_stop()
                await run_task

    async def test_hold_to_repeat_multi_shift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _isolated_config(tmp)
            cfg.shifting.initial_gear = 10
            cfg.shifting.debounce_ms = 0
            cfg.shifting.repeat_initial_ms = 60
            cfg.shifting.repeat_interval_ms = 50

            controller = ShifterController(cfg, mock=True)
            run_task = asyncio.create_task(controller.run())
            await asyncio.sleep(0.03)

            try:
                controller.shifter.inject_raw_packet(_ride_frame(RideButton.SHIFT_UP_R))
                await asyncio.sleep(0.20)
                controller.shifter.inject_raw_packet(_ride_frame(RideButton.NONE))
                await asyncio.sleep(0.05)

                self.assertGreaterEqual(controller.gearbox.current_gear, 13)
            finally:
                controller.request_stop()
                await run_task

    async def test_shimano_2x_front_ring_jumps_four_gears(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _isolated_config(tmp)
            cfg.shifting.shift_style = "shimano_2x"
            cfg.shifting.initial_gear = 10
            cfg.shifting.debounce_ms = 0
            cfg.shifting.repeat_initial_ms = 0

            controller = ShifterController(cfg, mock=True)
            run_task = asyncio.create_task(controller.run())
            await asyncio.sleep(0.03)

            try:
                controller.shifter.inject_raw_packet(_ride_frame(RideButton.SHIFT_UP_L))
                await asyncio.sleep(0.02)
                self.assertEqual(controller.gearbox.current_gear, 14)

                controller.shifter.inject_raw_packet(_ride_frame(RideButton.NONE))
                controller.shifter.inject_raw_packet(_ride_frame(RideButton.SHIFT_DOWN_R))
                await asyncio.sleep(0.02)
                self.assertEqual(controller.gearbox.current_gear, 13)
            finally:
                controller.request_stop()
                await run_task

    async def test_y_button_toggles_standby_and_persists_across_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _isolated_config(tmp)
            cfg.shifting.initial_gear = 12
            cfg.shifting.debounce_ms = 0
            cfg.shifting.standby_debounce_ms = 0
            cfg.shifting.repeat_initial_ms = 0

            c1 = ShifterController(cfg, mock=True)
            t1 = asyncio.create_task(c1.run())
            await asyncio.sleep(0.04)

            try:
                self.assertFalse(c1.standby)
                self.assertTrue(c1.shifter.is_connected)
                self.assertTrue(c1.trainer.is_connected)

                # Press Y button -> enter Standby: trainer disconnects, shifter stays connected
                c1.shifter.inject_raw_packet(_ride_frame(RideButton.Y))
                await asyncio.sleep(0.03)
                c1.shifter.inject_raw_packet(_ride_frame(RideButton.NONE))

                self.assertTrue(c1.standby)
                self.assertTrue(c1.shifter.is_connected)
                self.assertFalse(c1.trainer.is_connected)

                # Verify persisted JSON written to both state_file and runtime_sync_file
                saved = json.loads(Path(cfg.supervisor.state_file).read_text(encoding="utf-8"))
                synced = json.loads(
                    Path(cfg.supervisor.runtime_state_sync_file).read_text(encoding="utf-8")
                )
                self.assertEqual(saved, {"standby": True})
                self.assertEqual(synced, {"standby": True})

                # Shift paddles ignored while in Standby
                c1.shifter.inject_raw_packet(_ride_frame(RideButton.SHIFT_UP_R))
                await asyncio.sleep(0.03)
                c1.shifter.inject_raw_packet(_ride_frame(RideButton.NONE))
                self.assertEqual(c1.gearbox.current_gear, 12)
            finally:
                c1.request_stop()
                await t1

            # Simulate reboot: brand-new ShifterController loads persisted standby=True
            c2 = ShifterController(cfg, mock=True)
            t2 = asyncio.create_task(c2.run())
            await asyncio.sleep(0.04)

            try:
                self.assertTrue(c2.standby)
                self.assertTrue(c2.shifter.is_connected)
                self.assertFalse(c2.trainer.is_connected)

                # Press Y button again -> exit Standby: trainer reconnects & shifting resumes
                c2.shifter.inject_raw_packet(_ride_frame(RideButton.Y))
                await asyncio.sleep(0.03)
                c2.shifter.inject_raw_packet(_ride_frame(RideButton.NONE))

                self.assertFalse(c2.standby)
                self.assertTrue(c2.trainer.is_connected)
                saved_after = json.loads(
                    Path(cfg.supervisor.state_file).read_text(encoding="utf-8")
                )
                self.assertEqual(saved_after, {"standby": False})

                c2.shifter.inject_raw_packet(_ride_frame(RideButton.SHIFT_UP_R))
                await asyncio.sleep(0.03)
                self.assertEqual(c2.gearbox.current_gear, 13)
            finally:
                c2.request_stop()
                await t2


if __name__ == "__main__":
    unittest.main()
