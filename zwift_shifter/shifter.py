"""Zwift Ride handlebar shifter BLE client and button-to-shift input processor."""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Optional, Sequence, Tuple

from .config import DevicesConfig, ShiftingConfig
from .protocol import (
    OPCODE_CONTROLLER_IDLE_15,
    OPCODE_CONTROLLER_IDLE_19,
    OPCODE_RIDE_KEYPAD_STATUS,
    RIDE_ON_HANDSHAKE,
    ZWIFT_CONTROL_POINT_CHAR_UUID,
    ZWIFT_MANUFACTURER_ID,
    ZWIFT_MEASUREMENT_CHAR_UUID,
    ZWIFT_RESPONSE_CHAR_UUID,
    ZWIFT_RIDE_DEVICE_ID_LEFT,
    ZWIFT_RIDE_DEVICE_IDS,
    ZWIFT_SERVICE_UUIDS,
    RideButton,
    parse_ride_keypad_status,
)

LOGGER = logging.getLogger(__name__)

ShiftCallback = Callable[[int, str], Awaitable[None]]
StandbyToggleCallback = Callable[[str], Awaitable[None]]


def resolve_standby_button(name: str) -> Optional[RideButton]:
    """Resolve a configured button name (e.g. 'Y', 'POWERUP_R') to a RideButton flag."""
    cleaned = (name or "").strip().upper()
    if not cleaned or cleaned in ("NONE", "OFF", "DISABLED"):
        return None
    try:
        btn = RideButton[cleaned]
        return btn if btn != RideButton.NONE else None
    except KeyError:
        LOGGER.warning("Unknown standby_button %r; disabling handlebar standby toggle", name)
        return None


@dataclass(frozen=True)
class DiscoveredCandidate:
    """Lightweight representation of a scanned BLE advertisement."""

    address: str
    name: str
    service_uuids: Tuple[str, ...]
    manufacturer_data: Dict[int, bytes]
    rssi: Optional[int] = None
    ble_device: Any = None


def extract_zwift_device_id(manufacturer_data: Dict[int, bytes]) -> Optional[int]:
    """Extract Zwift hardware device ID from BLE manufacturer data (0x094A)."""
    raw = manufacturer_data.get(ZWIFT_MANUFACTURER_ID)
    if not raw:
        return None
    # Zwift Ride advertisements place the device type ID in byte 0 or byte 1
    # depending on controller firmware revision.
    if len(raw) >= 1 and raw[0] in ZWIFT_RIDE_DEVICE_IDS:
        return raw[0]
    if len(raw) >= 2 and raw[1] in ZWIFT_RIDE_DEVICE_IDS:
        return raw[1]
    return raw[0]


def score_shifter_candidate(
    candidate: DiscoveredCandidate, devices_cfg: DevicesConfig
) -> int:
    """Score a BLE advertisement as a Zwift Ride shifter candidate (0 = no match)."""
    if devices_cfg.shifter_address:
        return (
            1000
            if candidate.address.lower() == devices_cfg.shifter_address.lower()
            else 0
        )

    name_lower = (candidate.name or "").strip().lower()
    uuids_lower = {u.lower() for u in candidate.service_uuids}
    has_zwift_service = any(u in uuids_lower for u in ZWIFT_SERVICE_UUIDS)
    zwift_dev_id = extract_zwift_device_id(candidate.manufacturer_data)
    name_matches = any(
        name_lower.startswith(prefix.lower())
        for prefix in devices_cfg.shifter_name_prefixes
        if prefix
    )

    if not name_matches and zwift_dev_id not in ZWIFT_RIDE_DEVICE_IDS:
        return 0

    score = 100
    if name_matches:
        score += 50
    if has_zwift_service:
        score += 40
    # Zwift Ride Left controller (ID 8) aggregates both Left & Right handlebars.
    if zwift_dev_id == ZWIFT_RIDE_DEVICE_ID_LEFT:
        score += 30
    elif zwift_dev_id in ZWIFT_RIDE_DEVICE_IDS:
        score += 10
    return score


def map_button_to_shift_delta(button: RideButton, shift_style: str) -> int:
    """Map a single pressed Zwift Ride button flag to a gear delta."""
    if shift_style == "sequential":
        if button in (RideButton.SHIFT_UP_R, RideButton.SHIFT_DOWN_R):
            return 1
        if button in (RideButton.SHIFT_UP_L, RideButton.SHIFT_DOWN_L):
            return -1
        return 0

    if shift_style == "up_down":
        if button in (RideButton.SHIFT_UP_L, RideButton.SHIFT_UP_R):
            return 1
        if button in (RideButton.SHIFT_DOWN_L, RideButton.SHIFT_DOWN_R):
            return -1
        return 0

    if shift_style == "shimano_2x":
        if button == RideButton.SHIFT_UP_R:
            return 1
        if button == RideButton.SHIFT_DOWN_R:
            return -1
        if button == RideButton.SHIFT_UP_L:
            return 4
        if button == RideButton.SHIFT_DOWN_L:
            return -4
        return 0

    return 0


SHIFT_BUTTON_FLAGS: Tuple[RideButton, ...] = (
    RideButton.SHIFT_UP_R,
    RideButton.SHIFT_DOWN_R,
    RideButton.SHIFT_UP_L,
    RideButton.SHIFT_DOWN_L,
)


class ShiftInputProcessor:
    """Translates raw Zwift Ride button bitmasks into debounced shift events.

    Supports edge-triggered shifts + optional hold-to-repeat shifting.
    """

    def __init__(
        self,
        shifting_cfg: ShiftingConfig,
        on_shift: ShiftCallback,
        on_standby_toggle: Optional[StandbyToggleCallback] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._cfg = shifting_cfg
        self._on_shift = on_shift
        self._on_standby_toggle = on_standby_toggle
        self._standby_button: Optional[RideButton] = resolve_standby_button(
            shifting_cfg.standby_button
        )
        self._clock = clock
        self._previous_pressed: RideButton = RideButton.NONE
        self._last_shift_time: Dict[RideButton, float] = {}
        self._last_standby_toggle_time: float = -1e9
        self._repeat_task: Optional[asyncio.Task[None]] = None
        self._held_button: Optional[RideButton] = None

    def reset(self) -> None:
        """Reset tracked button states (e.g., on BLE disconnect)."""
        self._previous_pressed = RideButton.NONE
        self._held_button = None
        self._cancel_repeat()

    def _cancel_repeat(self) -> None:
        if self._repeat_task is not None and not self._repeat_task.done():
            self._repeat_task.cancel()
        self._repeat_task = None

    def handle_pressed_buttons(
        self, pressed: RideButton, loop: Optional[asyncio.AbstractEventLoop] = None
    ) -> None:
        """Process a newly decoded active-high button bitmask."""
        newly_pressed = pressed & ~self._previous_pressed
        released = self._previous_pressed & ~pressed
        self._previous_pressed = pressed

        if self._held_button is not None and (released & self._held_button):
            self._held_button = None
            self._cancel_repeat()

        now = self._clock()
        debounce_s = self._cfg.debounce_ms / 1000.0
        target_loop = loop or asyncio.get_running_loop()

        # Check Standby toggle button (e.g. Y button on Zwift Ride right handlebar)
        if (
            self._standby_button is not None
            and self._on_standby_toggle is not None
            and (newly_pressed & self._standby_button)
        ):
            standby_debounce_s = self._cfg.standby_debounce_ms / 1000.0
            if (now - self._last_standby_toggle_time) >= standby_debounce_s:
                self._last_standby_toggle_time = now
                reason = f"shifter:{self._standby_button.name}"
                target_loop.create_task(self._emit_standby_toggle(reason))
            else:
                LOGGER.debug("Debounced duplicate press on %s", self._standby_button.name)

        for btn in SHIFT_BUTTON_FLAGS:
            if not (newly_pressed & btn):
                continue
            delta = map_button_to_shift_delta(btn, self._cfg.shift_style)
            if delta == 0:
                continue

            last_t = self._last_shift_time.get(btn, -1e9)
            if (now - last_t) < debounce_s:
                LOGGER.debug("Debounced duplicate press on %s", btn.name)
                continue

            self._last_shift_time[btn] = now
            reason = f"shifter:{btn.name}"
            target_loop.create_task(self._emit_shift(delta, reason))

            if self._cfg.repeat_initial_ms > 0:
                self._held_button = btn
                self._cancel_repeat()
                self._repeat_task = target_loop.create_task(
                    self._hold_repeat_loop(btn, delta)
                )

    async def _emit_shift(self, delta: int, reason: str) -> None:
        try:
            await self._on_shift(delta, reason)
        except Exception:
            LOGGER.exception("Unhandled error in shift callback (%s)", reason)

    async def _emit_standby_toggle(self, reason: str) -> None:
        if self._on_standby_toggle is None:
            return
        try:
            await self._on_standby_toggle(reason)
        except Exception:
            LOGGER.exception("Unhandled error in standby toggle callback (%s)", reason)

    async def _hold_repeat_loop(self, button: RideButton, delta: int) -> None:
        try:
            await asyncio.sleep(self._cfg.repeat_initial_ms / 1000.0)
            while self._held_button == button and (self._previous_pressed & button):
                await self._emit_shift(delta, f"shifter:{button.name}:hold")
                await asyncio.sleep(self._cfg.repeat_interval_ms / 1000.0)
        except asyncio.CancelledError:
            return


class ZwiftRideShifterClient:
    """BLE client for Zwift Ride handlebar controllers (Zwift SF2)."""

    def __init__(
        self,
        devices_cfg: DevicesConfig,
        shifting_cfg: ShiftingConfig,
        on_shift: ShiftCallback,
        on_standby_toggle: Optional[StandbyToggleCallback] = None,
        debug_ble: bool = False,
    ) -> None:
        self._devices_cfg = devices_cfg
        self._debug_ble = debug_ble
        self._processor = ShiftInputProcessor(
            shifting_cfg, on_shift, on_standby_toggle=on_standby_toggle
        )
        self._client: Any = None
        self._connected_address: Optional[str] = None
        self._connected_name: Optional[str] = None
        self._disconnect_event = asyncio.Event()
        self._handshake_ack = asyncio.Event()
        self._last_packet_time: Optional[float] = None
        self._packet_count: int = 0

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
    def last_packet_time(self) -> Optional[float]:
        return self._last_packet_time

    @property
    def packet_count(self) -> int:
        return self._packet_count

    def _on_disconnected(self, _client: Any) -> None:
        LOGGER.warning(
            "Zwift Ride shifter disconnected (%s)", self._connected_address or "unknown"
        )
        self._processor.reset()
        self._disconnect_event.set()

    def _on_indication(self, _sender: Any, data: bytearray) -> None:
        raw = bytes(data)
        if self._debug_ble:
            LOGGER.debug("Shifter IND [%dB]: %s", len(raw), raw.hex())
        if raw.startswith(RIDE_ON_HANDSHAKE):
            self._handshake_ack.set()

    def _on_notification(self, _sender: Any, data: bytearray) -> None:
        raw = bytes(data)
        self._last_packet_time = time.time()
        self._packet_count += 1

        if self._debug_ble:
            LOGGER.debug("Shifter NOTIFY [%dB]: %s", len(raw), raw.hex())

        if not raw:
            return

        opcode = raw[0]
        if opcode in (OPCODE_CONTROLLER_IDLE_15, OPCODE_CONTROLLER_IDLE_19):
            return

        if opcode == OPCODE_RIDE_KEYPAD_STATUS:
            state = parse_ride_keypad_status(raw)
            if state is None:
                LOGGER.debug("Ignoring malformed 0x23 packet: %s", raw.hex())
                return
            if self._debug_ble and state.pressed != RideButton.NONE:
                LOGGER.debug(
                    "Shifter pressed=%s (raw=0x%08x)",
                    state.pressed.name,
                    state.raw_button_map,
                )
            self._processor.handle_pressed_buttons(state.pressed)

    async def connect(self, candidate: DiscoveredCandidate) -> None:
        """Connect to the discovered Zwift Ride controller and complete RideOn handshake."""
        from bleak import BleakClient  # lazy import for Pi/desktop portability

        await self.disconnect()
        self._disconnect_event.clear()
        self._handshake_ack.clear()
        self._processor.reset()

        kwargs: Dict[str, Any] = {
            "disconnected_callback": self._on_disconnected,
            "timeout": 12.0,
        }
        if sys.platform.startswith("linux") and self._devices_cfg.ble_adapter:
            kwargs["adapter"] = self._devices_cfg.ble_adapter

        target = candidate.ble_device if candidate.ble_device is not None else candidate.address
        client = BleakClient(target, **kwargs)
        await client.connect()

        try:
            # Verify Zwift control/measurement characteristics exist
            measurement_char = client.services.get_characteristic(
                ZWIFT_MEASUREMENT_CHAR_UUID
            )
            control_char = client.services.get_characteristic(
                ZWIFT_CONTROL_POINT_CHAR_UUID
            )
            response_char = client.services.get_characteristic(
                ZWIFT_RESPONSE_CHAR_UUID
            )
            if measurement_char is None or control_char is None:
                raise RuntimeError(
                    f"Device {candidate.name} ({candidate.address}) is missing "
                    "Zwift Ride GATT characteristics"
                )

            if response_char is not None:
                try:
                    await client.start_notify(response_char, self._on_indication)
                except Exception as exc:
                    LOGGER.debug("Optional response char notify skipped: %s", exc)

            await client.start_notify(measurement_char, self._on_notification)

            write_with_response = "write-without-response" not in control_char.properties
            await client.write_gatt_char(
                control_char,
                RIDE_ON_HANDSHAKE,
                response=write_with_response,
            )

            try:
                await asyncio.wait_for(self._handshake_ack.wait(), timeout=2.0)
                LOGGER.info("Zwift Ride handshake acknowledged ('RideOn')")
            except asyncio.TimeoutError:
                LOGGER.info(
                    "Zwift Ride handshake sent ('RideOn'); proceeding without explicit ack"
                )

            self._client = client
            self._connected_address = candidate.address
            self._connected_name = candidate.name or "Zwift Ride"
            LOGGER.info(
                "Connected to Zwift Ride shifter: %s [%s]",
                self._connected_name,
                self._connected_address,
            )
        except Exception:
            try:
                await client.disconnect()
            except Exception:
                pass
            raise

    async def wait_disconnected(self) -> None:
        """Wait until the BLE link drops."""
        await self._disconnect_event.wait()

    async def disconnect(self) -> None:
        """Cleanly disconnect from the Zwift Ride shifter."""
        self._processor.reset()
        client = self._client
        self._client = None
        if client is not None:
            try:
                if client.is_connected:
                    await client.disconnect()
            except Exception as exc:
                LOGGER.debug("Error disconnecting shifter: %s", exc)
        self._connected_address = None
        self._connected_name = None
