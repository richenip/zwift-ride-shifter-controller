"""Unit tests for Zwift Ride (0x23), HubCommand (0x04), HubRidingData (0x03), and FTMS."""

from __future__ import annotations

import unittest

from zwift_shifter.protobuf_wire import decode_fields, decode_zigzag32, encode_varint_field
from zwift_shifter.protocol import (
    OPCODE_HUB_COMMAND,
    OPCODE_HUB_RIDING_DATA,
    OPCODE_RIDE_KEYPAD_STATUS,
    RideButton,
    encode_ftms_request_control,
    encode_ftms_start_or_resume,
    encode_ftms_target_resistance,
    encode_physical_param_command,
    encode_simulation_param_command,
    parse_hub_riding_data,
    parse_ride_keypad_status,
)


def _make_ride_packet(pressed: RideButton) -> bytes:
    """Build a synthetic 0x23 Zwift Ride notification with active-low ButtonMap."""
    active_low_map = (~int(pressed)) & 0xFFFFFFFF
    return bytes([OPCODE_RIDE_KEYPAD_STATUS]) + encode_varint_field(1, active_low_map)


class TestProtocol(unittest.TestCase):
    def test_parse_ride_keypad_no_buttons_pressed(self) -> None:
        pkt = _make_ride_packet(RideButton.NONE)
        state = parse_ride_keypad_status(pkt)
        self.assertIsNotNone(state)
        assert state is not None
        self.assertEqual(state.pressed, RideButton.NONE)
        self.assertEqual(state.raw_button_map, 0xFFFFFFFF)

    def test_parse_ride_keypad_individual_shift_paddles(self) -> None:
        for btn in (
            RideButton.SHIFT_UP_L,
            RideButton.SHIFT_DOWN_L,
            RideButton.SHIFT_UP_R,
            RideButton.SHIFT_DOWN_R,
        ):
            state = parse_ride_keypad_status(_make_ride_packet(btn))
            self.assertIsNotNone(state)
            assert state is not None
            self.assertEqual(state.pressed, btn)

    def test_parse_ride_keypad_multiple_buttons(self) -> None:
        combo = RideButton.SHIFT_UP_R | RideButton.A | RideButton.POWERUP_L
        state = parse_ride_keypad_status(_make_ride_packet(combo))
        self.assertIsNotNone(state)
        assert state is not None
        self.assertEqual(state.pressed, combo)

    def test_parse_ride_keypad_ignores_idle_and_missing_button_map(self) -> None:
        self.assertIsNone(parse_ride_keypad_status(b"\x15\x00"))
        self.assertIsNone(parse_ride_keypad_status(b"\x19"))
        # 0x23 packet with only field 2 (analog) and NO field 1 must NOT look like all-pressed!
        analog_only = bytes([OPCODE_RIDE_KEYPAD_STATUS]) + encode_varint_field(2, 0)
        self.assertIsNone(parse_ride_keypad_status(analog_only))

    def test_encode_physical_param_command_exact_fields(self) -> None:
        pkt = encode_physical_param_command(
            gear_ratio=2.40, bike_weight_kg=9.5, rider_weight_kg=78.2
        )
        self.assertEqual(pkt[0], OPCODE_HUB_COMMAND)
        outer = decode_fields(pkt[1:])
        self.assertIn(5, outer)
        phys = decode_fields(outer[5][0])
        self.assertEqual(phys[2], [24000])  # GearRatioX10000
        self.assertEqual(phys[4], [950])    # BikeWeightx100
        self.assertEqual(phys[5], [7820])   # RiderWeightx100

    def test_encode_simulation_param_command_negative_grade_and_tailwind(self) -> None:
        pkt = encode_simulation_param_command(
            grade_percent=-3.25, wind_mps=-1.5, cwa=0.51, crr=0.004
        )
        self.assertEqual(pkt[0], OPCODE_HUB_COMMAND)
        outer = decode_fields(pkt[1:])
        self.assertIn(4, outer)
        sim = decode_fields(outer[4][0])
        self.assertEqual(decode_zigzag32(sim[1][0]), -150)  # Wind m/s * 100
        self.assertEqual(decode_zigzag32(sim[2][0]), -325)  # Incline * 100
        self.assertEqual(sim[3], [5100])                    # CwA * 10000
        self.assertEqual(sim[4], [400])                     # Crr * 100000

    def test_parse_hub_riding_data(self) -> None:
        payload = (
            bytes([OPCODE_HUB_RIDING_DATA])
            + encode_varint_field(1, 245)
            + encode_varint_field(2, 92)
            + encode_varint_field(3, 3425)
            + encode_varint_field(4, 158)
        )
        telemetry = parse_hub_riding_data(payload)
        self.assertIsNotNone(telemetry)
        assert telemetry is not None
        self.assertEqual(telemetry.power_watts, 245)
        self.assertEqual(telemetry.cadence_rpm, 92)
        self.assertAlmostEqual(telemetry.speed_kmh or 0.0, 34.25)
        self.assertEqual(telemetry.heart_rate_bpm, 158)

    def test_ftms_commands(self) -> None:
        self.assertEqual(encode_ftms_request_control(), b"\x00")
        self.assertEqual(encode_ftms_start_or_resume(), b"\x07")
        self.assertEqual(encode_ftms_target_resistance(120), b"\x04\x78")
        self.assertEqual(encode_ftms_target_resistance(-10), b"\x04\x00")
        self.assertEqual(encode_ftms_target_resistance(999), b"\x04\xff")


if __name__ == "__main__":
    unittest.main()
