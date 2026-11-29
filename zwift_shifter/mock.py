"""Mock BLE shifter and trainer backends for testing without physical hardware."""

from __future__ import annotations

import logging
import time
from typing import List, Optional, Tuple

from .config import RiderConfig, ShiftingConfig
from .gears import VirtualGearbox
from .protocol import (
    TrainerTelemetry,
    encode_physical_param_command,
    parse_ride_keypad_status,
)
from .shifter import (
    DiscoveredCandidate,
    ShiftCallback,
    ShiftInputProcessor,
    StandbyToggleCallback,
)

LOGGER = logging.getLogger(__name__)


class MockShifterClient:
    """In-memory Zwift Ride shifter simulator for tests and --mock mode."""

    def __init__(
        self,
        shifting_cfg: ShiftingConfig,
        on_shift: ShiftCallback,
        on_standby_toggle: Optional[StandbyToggleCallback] = None,
    ) -> None:
        self._processor = ShiftInputProcessor(
            shifting_cfg, on_shift, on_standby_toggle=on_standby_toggle
        )
        self._connected = False
        self._packet_count = 0
        self._last_packet_time: Optional[float] = None

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def address(self) -> Optional[str]:
        return "00:11:22:33:44:55" if self._connected else None

    @property
    def name(self) -> Optional[str]:
        return "Zwift SF2 (Mock)" if self._connected else None

    @property
    def last_packet_time(self) -> Optional[float]:
        return self._last_packet_time

    @property
    def packet_count(self) -> int:
        return self._packet_count

    async def connect(self, _candidate: DiscoveredCandidate) -> None:
        self._connected = True
        LOGGER.info("Connected to Mock Zwift Ride shifter")

    async def disconnect(self) -> None:
        self._processor.reset()
        self._connected = False

    def inject_raw_packet(self, payload: bytes) -> None:
        """Feed a raw 0x23 BLE notification frame into the shifter parser."""
        self._packet_count += 1
        self._last_packet_time = time.time()
        state = parse_ride_keypad_status(payload)
        if state is not None:
            self._processor.handle_pressed_buttons(state.pressed)


class MockTrainerClient:
    """In-memory Zwift Cog trainer simulator recording every applied gear command."""

    def __init__(self, rider_cfg: RiderConfig) -> None:
        self._rider_cfg = rider_cfg
        self._connected = False
        self._last_applied_gear: Optional[int] = None
        self._last_applied_ratio: Optional[float] = None
        self._shifts_sent: int = 0
        self.sent_payloads: List[Tuple[int, float, bytes]] = []
        self._telemetry = TrainerTelemetry(
            power_watts=185, cadence_rpm=88, speed_kmh=31.4, heart_rate_bpm=None
        )
        self._last_telemetry_time: Optional[float] = None

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def address(self) -> Optional[str]:
        return "AA:BB:CC:DD:EE:FF" if self._connected else None

    @property
    def name(self) -> Optional[str]:
        return "KICKR CORE Zwift Cog (Mock)" if self._connected else None

    @property
    def active_protocol(self) -> Optional[str]:
        return "zwift-mock" if self._connected else None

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

    async def connect(
        self, _candidate: DiscoveredCandidate, gearbox: VirtualGearbox
    ) -> None:
        self._connected = True
        self._last_telemetry_time = time.time()
        LOGGER.info("Connected to Mock Zwift Cog smart trainer")
        await self.apply_gear(gearbox)

    async def apply_gear(self, gearbox: VirtualGearbox) -> bool:
        if not self._connected:
            return False
        payload = encode_physical_param_command(
            gear_ratio=gearbox.current_ratio,
            bike_weight_kg=self._rider_cfg.bike_weight_kg,
            rider_weight_kg=self._rider_cfg.rider_weight_kg,
        )
        self.sent_payloads.append((gearbox.current_gear, gearbox.current_ratio, payload))
        self._last_applied_gear = gearbox.current_gear
        self._last_applied_ratio = gearbox.current_ratio
        self._shifts_sent += 1
        LOGGER.info(
            "[MOCK TRAINER] Applied Gear %d/%d (ratio %.2f, tx=%s)",
            gearbox.current_gear,
            gearbox.max_gear,
            gearbox.current_ratio,
            payload.hex(),
        )
        return True

    async def disconnect(self) -> None:
        self._connected = False
