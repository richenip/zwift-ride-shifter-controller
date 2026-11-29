"""Zwift Ride & Zwift Virtual Shifting (ZVS) + FTMS BLE protocol definitions.

Protocol summary (community reverse-engineered by Makinolo, OpenBikeControl,
GearsCore, and QZ):
  - Zwift Service UUIDs:
      * Modern (2024/2025+ firmware): 0000fc82-0000-1000-8000-00805f9b34fb (0xFC82)
      * Legacy (original Zwift Hub / early Ride): 00000001-19ca-4651-86e5-fa29dcdd09d1
  - Characteristics (shared across both service UUIDs):
      * Measurement / Async Notify:  00000002-19ca-4651-86e5-fa29dcdd09d1
      * Control Point / Sync RX:     00000003-19ca-4651-86e5-fa29dcdd09d1
      * Command Response / Sync TX:  00000004-19ca-4651-86e5-fa29dcdd09d1
  - Handshake:
      * Write ASCII b"RideOn" to Control Point (00000003-...).
  - Zwift Ride Controller:
      * Advertised local name: "Zwift SF2" (or "Zwift Ride")
      * BLE Manufacturer ID: 0x094A (Zwift), Device ID 8 = Left (master), 7 = Right
      * Incoming opcode 0x23 (RideKeyPadStatus): protobuf field 1 = active-low 32-bit ButtonMap
  - Zwift Virtual Shifting Trainer (Zwift Cog on KICKR CORE / Zwift Hub / JetBlack Victory):
      * Outgoing opcode 0x04 (HubCommand):
          - field 3: PowerTarget (uint32)
          - field 4: SimulationParam { wind(1), incline_x100(2), cwa_x10000(3), crr_x100000(4) }
          - field 5: PhysicalParam { gear_ratio_x10000(2), bike_weight_x100(4), rider_weight_x100(5) }
      * Incoming opcode 0x03 (HubRidingData):
          - field 1: Power (W), field 2: Cadence (rpm), field 3: Speed*100, field 4: HR
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntFlag
from typing import Optional

from .protobuf_wire import (
    ProtobufDecodeError,
    decode_fields,
    encode_bytes_field,
    encode_sint32_field,
    encode_varint_field,
)

# ---------------------------------------------------------------------------
# BLE UUIDs
# ---------------------------------------------------------------------------

ZWIFT_SERVICE_UUID_MODERN = "0000fc82-0000-1000-8000-00805f9b34fb"
ZWIFT_SERVICE_UUID_LEGACY = "00000001-19ca-4651-86e5-fa29dcdd09d1"
ZWIFT_SERVICE_UUIDS = (ZWIFT_SERVICE_UUID_MODERN, ZWIFT_SERVICE_UUID_LEGACY)

ZWIFT_MEASUREMENT_CHAR_UUID = "00000002-19ca-4651-86e5-fa29dcdd09d1"
ZWIFT_CONTROL_POINT_CHAR_UUID = "00000003-19ca-4651-86e5-fa29dcdd09d1"
ZWIFT_RESPONSE_CHAR_UUID = "00000004-19ca-4651-86e5-fa29dcdd09d1"

# Standard Bluetooth Fitness Machine Service (FTMS) & Cycling Power UUIDs
FTMS_SERVICE_UUID = "00001826-0000-1000-8000-00805f9b34fb"
FTMS_INDOOR_BIKE_DATA_CHAR_UUID = "00002ad2-0000-1000-8000-00805f9b34fb"
FTMS_CONTROL_POINT_CHAR_UUID = "00002ad9-0000-1000-8000-00805f9b34fb"
FTMS_STATUS_CHAR_UUID = "00002ada-0000-1000-8000-00805f9b34fb"
CYCLING_POWER_SERVICE_UUID = "00001818-0000-1000-8000-00805f9b34fb"

# BLE Manufacturer ID assigned to Zwift, Inc.
ZWIFT_MANUFACTURER_ID = 0x094A
ZWIFT_RIDE_DEVICE_ID_RIGHT = 7
ZWIFT_RIDE_DEVICE_ID_LEFT = 8
ZWIFT_RIDE_DEVICE_IDS = (ZWIFT_RIDE_DEVICE_ID_LEFT, ZWIFT_RIDE_DEVICE_ID_RIGHT)

# Handshake & Opcodes
RIDE_ON_HANDSHAKE = b"RideOn"

OPCODE_HUB_RIDING_DATA = 0x03
OPCODE_HUB_COMMAND = 0x04
OPCODE_CONTROLLER_IDLE_15 = 0x15
OPCODE_CONTROLLER_IDLE_19 = 0x19
OPCODE_RIDE_KEYPAD_STATUS = 0x23

# FTMS Control Point Opcodes
FTMS_OP_REQUEST_CONTROL = 0x00
FTMS_OP_RESET = 0x01
FTMS_OP_SET_TARGET_RESISTANCE = 0x04
FTMS_OP_START_OR_RESUME = 0x07


# ---------------------------------------------------------------------------
# Zwift Ride Button Bitmask
# ---------------------------------------------------------------------------


class RideButton(IntFlag):
    """Bitmask flags for Zwift Ride handlebar controller buttons.

    Note: Over BLE, RideKeyPadStatus.ButtonMap uses ACTIVE-LOW logic
    (bit == 0 means pressed, bit == 1 means released).
    `parse_ride_keypad_status` inverts the bits so callers always receive
    intuitive ACTIVE-HIGH flags (bit == 1 means pressed).
    """

    NONE = 0x00000
    LEFT = 0x00001
    UP = 0x00002
    RIGHT = 0x00004
    DOWN = 0x00008
    A = 0x00010
    B = 0x00020
    Y = 0x00040
    Z = 0x00100
    SHIFT_UP_L = 0x00200
    SHIFT_DOWN_L = 0x00400
    POWERUP_L = 0x00800
    ONOFF_L = 0x01000
    SHIFT_UP_R = 0x02000
    SHIFT_DOWN_R = 0x04000
    POWERUP_R = 0x10000
    ONOFF_R = 0x20000

    ALL_KNOWN = (
        LEFT
        | UP
        | RIGHT
        | DOWN
        | A
        | B
        | Y
        | Z
        | SHIFT_UP_L
        | SHIFT_DOWN_L
        | POWERUP_L
        | ONOFF_L
        | SHIFT_UP_R
        | SHIFT_DOWN_R
        | POWERUP_R
        | ONOFF_R
    )


@dataclass(frozen=True)
class RideKeyPadState:
    """Decoded Zwift Ride button state."""

    pressed: RideButton
    raw_button_map: int


@dataclass(frozen=True)
class TrainerTelemetry:
    """Live telemetry decoded from Zwift HubRidingData (0x03) notifications."""

    power_watts: Optional[int] = None
    cadence_rpm: Optional[int] = None
    speed_kmh: Optional[float] = None
    heart_rate_bpm: Optional[int] = None


# ---------------------------------------------------------------------------
# Zwift Ride Shifter Decoding
# ---------------------------------------------------------------------------


def parse_ride_keypad_status(payload: bytes) -> Optional[RideKeyPadState]:
    """Parse a Zwift Ride notification packet (opcode 0x23).

    Returns None for non-0x23 packets (e.g., idle heartbeats 0x15/0x19) or
    packets that do not contain field 1 (ButtonMap).
    """
    if not payload or payload[0] != OPCODE_RIDE_KEYPAD_STATUS:
        return None
    if len(payload) < 2:
        return None

    try:
        fields = decode_fields(payload[1:])
    except ProtobufDecodeError:
        return None

    button_map_values = fields.get(1)
    if not button_map_values or not isinstance(button_map_values[0], int):
        return None

    raw_map = button_map_values[0] & 0xFFFFFFFF
    # Active-low conversion: 0 bit on wire => button is currently pressed.
    pressed_bits = (~raw_map) & int(RideButton.ALL_KNOWN)
    return RideKeyPadState(pressed=RideButton(pressed_bits), raw_button_map=raw_map)


# ---------------------------------------------------------------------------
# Zwift Virtual Shifting (Trainer) Encoding & Telemetry Decoding
# ---------------------------------------------------------------------------


def encode_physical_param_command(
    gear_ratio: float,
    bike_weight_kg: float = 9.0,
    rider_weight_kg: float = 75.0,
) -> bytes:
    """Build a Zwift HubCommand (0x04) PhysicalParam packet for virtual shifting.

    Fields inside PhysicalParam (HubCommand field 5):
      - field 2: GearRatioX10000 (uint32)
      - field 4: BikeWeightx100  (uint32)
      - field 5: RiderWeightx100 (uint32)
    """
    if gear_ratio <= 0:
        raise ValueError(f"gear_ratio must be positive, got {gear_ratio}")
    if bike_weight_kg < 0 or rider_weight_kg < 0:
        raise ValueError("Weights must be non-negative")

    gear_ratio_x10000 = max(1, int(round(gear_ratio * 10_000)))
    bike_weight_x100 = int(round(bike_weight_kg * 100))
    rider_weight_x100 = int(round(rider_weight_kg * 100))

    physical_body = (
        encode_varint_field(2, gear_ratio_x10000)
        + encode_varint_field(4, bike_weight_x100)
        + encode_varint_field(5, rider_weight_x100)
    )
    hub_command_body = encode_bytes_field(5, physical_body)
    return bytes([OPCODE_HUB_COMMAND]) + hub_command_body


def encode_simulation_param_command(
    grade_percent: float = 0.0,
    wind_mps: float = 0.0,
    cwa: float = 0.51,
    crr: float = 0.004,
) -> bytes:
    """Build a Zwift HubCommand (0x04) SimulationParam packet.

    Fields inside SimulationParam (HubCommand field 4):
      - field 1: Wind        (sint32, m/s * 100)
      - field 2: InclineX100 (sint32, grade% * 100)
      - field 3: CWa         (uint32, CwA * 10000)
      - field 4: Crr         (uint32, Crr * 100000)
    """
    wind_x100 = int(round(wind_mps * 100))
    incline_x100 = int(round(grade_percent * 100))
    cwa_x10000 = max(0, int(round(cwa * 10_000)))
    crr_x100000 = max(0, int(round(crr * 100_000)))

    sim_body = (
        encode_sint32_field(1, wind_x100)
        + encode_sint32_field(2, incline_x100)
        + encode_varint_field(3, cwa_x10000)
        + encode_varint_field(4, crr_x100000)
    )
    hub_command_body = encode_bytes_field(4, sim_body)
    return bytes([OPCODE_HUB_COMMAND]) + hub_command_body


def parse_hub_riding_data(payload: bytes) -> Optional[TrainerTelemetry]:
    """Parse trainer HubRidingData notifications (opcode 0x03)."""
    if not payload or payload[0] != OPCODE_HUB_RIDING_DATA or len(payload) < 2:
        return None
    try:
        fields = decode_fields(payload[1:])
    except ProtobufDecodeError:
        return None

    def _first_int(field_id: int) -> Optional[int]:
        vals = fields.get(field_id)
        if vals and isinstance(vals[0], int):
            return vals[0]
        return None

    power = _first_int(1)
    cadence = _first_int(2)
    speed_x100 = _first_int(3)
    hr = _first_int(4)

    if power is None and cadence is None and speed_x100 is None and hr is None:
        return None

    return TrainerTelemetry(
        power_watts=power,
        cadence_rpm=cadence,
        speed_kmh=(speed_x100 / 100.0) if speed_x100 is not None else None,
        heart_rate_bpm=hr,
    )


# ---------------------------------------------------------------------------
# FTMS Fallback Encoding
# ---------------------------------------------------------------------------


def encode_ftms_request_control() -> bytes:
    """FTMS Control Point: Request Control (0x00)."""
    return bytes([FTMS_OP_REQUEST_CONTROL])


def encode_ftms_start_or_resume() -> bytes:
    """FTMS Control Point: Start or Resume (0x07)."""
    return bytes([FTMS_OP_START_OR_RESUME])


def encode_ftms_target_resistance(level_tenths: int) -> bytes:
    """FTMS Control Point: Set Target Resistance Level (0x04, uint8 in 0.1 steps).

    Valid range for standard FTMS resistance level parameter: 0..255 (0.0..25.5).
    """
    clamped = max(0, min(255, int(level_tenths)))
    return struct.pack("<BB", FTMS_OP_SET_TARGET_RESISTANCE, clamped)
