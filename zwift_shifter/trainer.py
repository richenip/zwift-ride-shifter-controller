"""Smart trainer BLE client for Zwift Cog virtual shifting (ZVS + FTMS fallback).

On a Zwift Ride setup, the physical Zwift Cog is a fixed single-speed sprocket
mounted on a Zwift Ready smart trainer (e.g., Wahoo KICKR CORE Zwift One,
Zwift Hub, JetBlack Victory, etc.). Virtual shifting works by sending the
selected gear ratio to the trainer over Zwift's BLE Virtual Shifting service
(0xFC82 / 00000001-19ca-4651-86e5-fa29dcdd09d1, opcode 0x04 HubCommand ->
PhysicalParam.GearRatioX10000).

If a trainer lacks native Zwift Virtual Shifting, this client can fall back to
standard Bluetooth FTMS (0x1826) Target Resistance Level commands.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from typing import Any, Dict, Optional

from .config import DevicesConfig, RiderConfig
from .gears import VirtualGearbox
from .protocol import (
    CYCLING_POWER_SERVICE_UUID,
    FTMS_CONTROL_POINT_CHAR_UUID,
    FTMS_SERVICE_UUID,
    OPCODE_HUB_RIDING_DATA,
    RIDE_ON_HANDSHAKE,
    ZWIFT_CONTROL_POINT_CHAR_UUID,
    ZWIFT_MEASUREMENT_CHAR_UUID,
    ZWIFT_RESPONSE_CHAR_UUID,
    ZWIFT_SERVICE_UUIDS,
    TrainerTelemetry,
    encode_ftms_request_control,
    encode_ftms_start_or_resume,
    encode_ftms_target_resistance,
    encode_physical_param_command,
    encode_simulation_param_command,
    parse_hub_riding_data,
)
from .shifter import DiscoveredCandidate, score_shifter_candidate

LOGGER = logging.getLogger(__name__)


def score_trainer_candidate(
    candidate: DiscoveredCandidate, devices_cfg: DevicesConfig
) -> int:
    """Score a BLE advertisement as a smart trainer candidate (0 = no match)."""
    if devices_cfg.trainer_address:
        return (
            1000
            if candidate.address.lower() == devices_cfg.trainer_address.lower()
            else 0
        )

    # Never confuse the Zwift Ride handlebar controller (or Click/Play) for a trainer.
    if (
        not devices_cfg.shifter_address
        and score_shifter_candidate(candidate, devices_cfg) > 0
    ):
        return 0

    name_lower = (candidate.name or "").strip().lower()
    if any(
        ctrl in name_lower for ctrl in ("zwift sf2", "zwift play", "zwift click")
    ):
        return 0

    uuids_lower = {u.lower() for u in candidate.service_uuids}
    has_zwift = any(u in uuids_lower for u in ZWIFT_SERVICE_UUIDS)
    has_ftms = FTMS_SERVICE_UUID in uuids_lower
    has_cp = CYCLING_POWER_SERVICE_UUID in uuids_lower
    name_matches = any(
        prefix.lower() in name_lower
        for prefix in devices_cfg.trainer_name_prefixes
        if prefix
    )

    proto = devices_cfg.trainer_protocol
    if proto == "zwift" and not (has_zwift or name_matches):
        return 0
    if proto == "ftms" and not (has_ftms or name_matches):
        return 0
    if not (has_zwift or has_ftms or (has_cp and name_matches)):
        return 0

    score = 0
    if has_zwift:
        score += 120
    if has_ftms:
        score += 80
    if has_cp:
        score += 20
    if name_matches:
        score += 40
    return score


class ZwiftCogTrainerClient:
    """BLE client driving virtual gear shifts on a Zwift Cog / Smart Trainer."""

    def __init__(
        self,
        devices_cfg: DevicesConfig,
        rider_cfg: RiderConfig,
        debug_ble: bool = False,
    ) -> None:
        self._devices_cfg = devices_cfg
        self._rider_cfg = rider_cfg
        self._debug_ble = debug_ble

        self._client: Any = None
        self._connected_address: Optional[str] = None
        self._connected_name: Optional[str] = None
        self._active_protocol: Optional[str] = None  # "zwift" or "ftms"
        self._control_char: Any = None
        self._write_with_response: bool = True

        self._write_lock = asyncio.Lock()
        self._disconnect_event = asyncio.Event()
        self._handshake_ack = asyncio.Event()

        self._telemetry: TrainerTelemetry = TrainerTelemetry()
        self._last_telemetry_time: Optional[float] = None
        self._last_applied_gear: Optional[int] = None
        self._last_applied_ratio: Optional[float] = None
        self._shifts_sent: int = 0

    @property
    def is_connected(self) -> bool:
        return bool(self._client is not None and self._client.is_connected)

    @property
    def address(self) -> Optional[str]:
        return self._connected_address

    @property
    def name(self) -> Optional[str]:
        return self._connected_name

    @property
    def active_protocol(self) -> Optional[str]:
        return self._active_protocol

    @property
    def telemetry(self) -> TrainerTelemetry:
        return self._telemetry

    @property
    def last_telemetry_time(self) -> Optional[float]:
        return self._last_telemetry_time

    @property
    def last_applied_gear(self) -> Optional[int]:
        return self._last_applied_gear

    @property
    def last_applied_ratio(self) -> Optional[float]:
        return self._last_applied_ratio

    @property
    def shifts_sent(self) -> int:
        return self._shifts_sent

    def _on_disconnected(self, _client: Any) -> None:
        LOGGER.warning(
            "Smart trainer disconnected (%s)", self._connected_address or "unknown"
        )
        self._active_protocol = None
        self._control_char = None
        self._disconnect_event.set()

    def _on_indication(self, _sender: Any, data: bytearray) -> None:
        raw = bytes(data)
        if self._debug_ble:
            LOGGER.debug("Trainer IND [%dB]: %s", len(raw), raw.hex())
        if raw.startswith(RIDE_ON_HANDSHAKE):
            self._handshake_ack.set()

    def _on_notification(self, _sender: Any, data: bytearray) -> None:
        raw = bytes(data)
        if self._debug_ble:
            LOGGER.debug("Trainer NOTIFY [%dB]: %s", len(raw), raw.hex())
        if not raw:
            return
        if raw[0] == OPCODE_HUB_RIDING_DATA:
            parsed = parse_hub_riding_data(raw)
            if parsed is not None:
                self._telemetry = parsed
                self._last_telemetry_time = time.time()

    async def connect(
        self, candidate: DiscoveredCandidate, gearbox: VirtualGearbox
    ) -> None:
        """Connect to the trainer, initialize ZVS or FTMS, and sync current gear."""
        from bleak import BleakClient  # lazy import

        await self.disconnect()
        self._disconnect_event.clear()
        self._handshake_ack.clear()

        kwargs: Dict[str, Any] = {
            "disconnected_callback": self._on_disconnected,
            "timeout": 15.0,
        }
        if sys.platform.startswith("linux") and self._devices_cfg.ble_adapter:
            kwargs["adapter"] = self._devices_cfg.ble_adapter

        target = candidate.ble_device if candidate.ble_device is not None else candidate.address
        client = BleakClient(target, **kwargs)
        await client.connect()

        try:
            zwift_ctrl = client.services.get_characteristic(
                ZWIFT_CONTROL_POINT_CHAR_UUID
            )
            zwift_meas = client.services.get_characteristic(
                ZWIFT_MEASUREMENT_CHAR_UUID
            )
            zwift_resp = client.services.get_characteristic(ZWIFT_RESPONSE_CHAR_UUID)
            ftms_ctrl = client.services.get_characteristic(FTMS_CONTROL_POINT_CHAR_UUID)

            desired = self._devices_cfg.trainer_protocol
            use_zwift = desired in ("auto", "zwift") and zwift_ctrl is not None
            use_ftms = (not use_zwift) and desired in ("auto", "ftms") and ftms_ctrl is not None

            if not use_zwift and not use_ftms:
                raise RuntimeError(
                    f"Trainer {candidate.name} ({candidate.address}) does not expose "
                    f"compatible GATT characteristics for protocol={desired!r}"
                )

            if use_zwift:
                await self._setup_zwift_protocol(
                    client, zwift_ctrl, zwift_meas, zwift_resp
                )
            else:
                await self._setup_ftms_protocol(client, ftms_ctrl)

            self._client = client
            self._connected_address = candidate.address
            self._connected_name = candidate.name or "Smart Trainer"
            LOGGER.info(
                "Connected to trainer: %s [%s] via %s",
                self._connected_name,
                self._connected_address,
                self._active_protocol,
            )

            # Immediately apply the current gear on connect/reconnect.
            await self.apply_gear(gearbox)
        except Exception:
            try:
                await client.disconnect()
            except Exception:
                pass
            raise

    async def _setup_zwift_protocol(
        self, client: Any, ctrl_char: Any, meas_char: Any, resp_char: Any
    ) -> None:
        if resp_char is not None:
            try:
                await client.start_notify(resp_char, self._on_indication)
            except Exception as exc:
                LOGGER.debug("Trainer response char notify skipped: %s", exc)
        if meas_char is not None:
            try:
                await client.start_notify(meas_char, self._on_notification)
            except Exception as exc:
                LOGGER.debug("Trainer measurement char notify skipped: %s", exc)

        self._control_char = ctrl_char
        self._write_with_response = "write-without-response" not in ctrl_char.properties
        self._active_protocol = "zwift"

        await client.write_gatt_char(
            ctrl_char, RIDE_ON_HANDSHAKE, response=self._write_with_response
        )
        try:
            await asyncio.wait_for(self._handshake_ack.wait(), timeout=2.0)
            LOGGER.info("Trainer Zwift Virtual Shifting handshake acknowledged ('RideOn')")
        except asyncio.TimeoutError:
            LOGGER.info(
                "Trainer handshake sent ('RideOn'); proceeding without explicit ack"
            )

        if self._rider_cfg.init_simulation_mode:
            sim_pkt = encode_simulation_param_command(
                grade_percent=self._rider_cfg.sim_grade_percent,
                wind_mps=self._rider_cfg.sim_wind_mps,
                cwa=self._rider_cfg.sim_cwa,
                crr=self._rider_cfg.sim_crr,
            )
            if self._debug_ble:
                LOGGER.debug("Trainer TX SimulationParam: %s", sim_pkt.hex())
            await client.write_gatt_char(
                ctrl_char, sim_pkt, response=self._write_with_response
            )

    async def _setup_ftms_protocol(self, client: Any, ftms_ctrl: Any) -> None:
        self._control_char = ftms_ctrl
        self._write_with_response = True
        self._active_protocol = "ftms"
        try:
            await client.start_notify(ftms_ctrl, self._on_indication)
        except Exception as exc:
            LOGGER.debug("FTMS control point indicate setup skipped: %s", exc)

        await client.write_gatt_char(
            ftms_ctrl, encode_ftms_request_control(), response=True
        )
        await client.write_gatt_char(
            ftms_ctrl, encode_ftms_start_or_resume(), response=True
        )
        LOGGER.info("Initialized trainer via standard FTMS control point (0x2AD9)")

    async def apply_gear(self, gearbox: VirtualGearbox) -> bool:
        """Send the current virtual gear ratio (or FTMS level) to the trainer."""
        async with self._write_lock:
            if not self.is_connected or self._control_char is None:
                LOGGER.debug(
                    "Trainer offline; gear %d (ratio %.2f) queued until reconnect",
                    gearbox.current_gear,
                    gearbox.current_ratio,
                )
                return False

            if self._active_protocol == "zwift":
                payload = encode_physical_param_command(
                    gear_ratio=gearbox.current_ratio,
                    bike_weight_kg=self._rider_cfg.bike_weight_kg,
                    rider_weight_kg=self._rider_cfg.rider_weight_kg,
                )
            elif self._active_protocol == "ftms":
                level = gearbox.ftms_resistance_level_tenths()
                payload = encode_ftms_target_resistance(level)
            else:
                return False

            if self._debug_ble:
                LOGGER.debug(
                    "Trainer TX [%s] gear=%d ratio=%.2f: %s",
                    self._active_protocol,
                    gearbox.current_gear,
                    gearbox.current_ratio,
                    payload.hex(),
                )

            await self._client.write_gatt_char(
                self._control_char, payload, response=self._write_with_response
            )
            self._last_applied_gear = gearbox.current_gear
            self._last_applied_ratio = gearbox.current_ratio
            self._shifts_sent += 1
            return True

    async def wait_disconnected(self) -> None:
        await self._disconnect_event.wait()

    async def disconnect(self) -> None:
        client = self._client
        self._client = None
        self._control_char = None
        self._active_protocol = None
        if client is not None:
            try:
                if client.is_connected:
                    await client.disconnect()
            except Exception as exc:
                LOGGER.debug("Error disconnecting trainer: %s", exc)
        self._connected_address = None
        self._connected_name = None
