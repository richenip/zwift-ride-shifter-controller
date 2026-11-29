"""Coordinated BLE supervisor bridging Zwift Ride shifters to Zwift Cog virtual gears.

Optimized for Raspberry Pi Zero W (CYW43438 shared Wi-Fi + BLE radio):
  - Performs BLE scanning ONLY when a needed device is disconnected.
  - Stops scanning immediately once all needed devices are connected.
  - Supports Standby mode (toggled via Zwift Ride Y button or web dashboard):
      * Disconnects from the smart trainer and stops scanning for it so another
        app (e.g. Wahoo X SYSTM ERG mode) has exclusive trainer control.
      * Keeps the Zwift Ride shifter connected so pressing Y exits Standby.
      * Persists Standby state across reboots (including read-only OverlayFS).
  - Auto-reconnects on sleep/wake, power cycle, or transient BlueZ drops.
  - Serializes trainer writes so rapid paddle taps always land on the latest gear.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import AppConfig
from .gears import GearChange, VirtualGearbox
from .mock import MockShifterClient, MockTrainerClient
from .shifter import DiscoveredCandidate, ZwiftRideShifterClient, score_shifter_candidate
from .state import PersistentState, load_persistent_state, save_persistent_state
from .trainer import ZwiftCogTrainerClient, score_trainer_candidate
from .watchdog import SystemdNotifier

LOGGER = logging.getLogger(__name__)

ScannerFn = Callable[[float, str], "asyncio.Future[List[DiscoveredCandidate]]"]


async def scan_ble_devices(
    timeout_s: float, ble_adapter: str = "hci0"
) -> List[DiscoveredCandidate]:
    """Run a single BLE discovery window and return normalized device candidates."""
    from bleak import BleakScanner  # lazy import

    kwargs: Dict[str, Any] = {"timeout": timeout_s, "return_adv": True}
    if sys.platform.startswith("linux") and ble_adapter:
        kwargs["adapter"] = ble_adapter

    discovered = await BleakScanner.discover(**kwargs)
    candidates: List[DiscoveredCandidate] = []
    for _addr, (ble_device, adv_data) in discovered.items():
        name = (adv_data.local_name or ble_device.name or "").strip()
        service_uuids = tuple(str(u).lower() for u in (adv_data.service_uuids or ()))
        mfg_data = {
            int(k): bytes(v) for k, v in (adv_data.manufacturer_data or {}).items()
        }
        candidates.append(
            DiscoveredCandidate(
                address=str(ble_device.address),
                name=name,
                service_uuids=service_uuids,
                manufacturer_data=mfg_data,
                rssi=getattr(adv_data, "rssi", None),
                ble_device=ble_device,
            )
        )
    return candidates


def select_best_candidates(
    candidates: List[DiscoveredCandidate], cfg: AppConfig
) -> Tuple[Optional[DiscoveredCandidate], Optional[DiscoveredCandidate]]:
    """Pick the highest-scoring shifter and trainer from a scan result."""
    best_shifter: Optional[DiscoveredCandidate] = None
    best_shifter_score = 0
    best_trainer: Optional[DiscoveredCandidate] = None
    best_trainer_score = 0

    for cand in candidates:
        s_score = score_shifter_candidate(cand, cfg.devices)
        if s_score > best_shifter_score:
            best_shifter_score = s_score
            best_shifter = cand

    for cand in candidates:
        if best_shifter is not None and cand.address.lower() == best_shifter.address.lower():
            continue
        t_score = score_trainer_candidate(cand, cfg.devices)
        if t_score > best_trainer_score:
            best_trainer_score = t_score
            best_trainer = cand

    return best_shifter, best_trainer


class ShifterController:
    """Main headless controller coordinating shifter input, virtual gearbox, and trainer."""

    def __init__(
        self,
        config: AppConfig,
        *,
        mock: bool = False,
        notifier: Optional[SystemdNotifier] = None,
        scanner: Optional[Any] = None,
    ) -> None:
        self.config = config
        self.mock = mock
        self.notifier = notifier or SystemdNotifier()
        self._scanner = scanner or scan_ble_devices

        self.gearbox = VirtualGearbox(
            ratios=config.shifting.effective_ratios,
            initial_gear=config.shifting.initial_gear,
        )

        loaded_state = load_persistent_state(
            config.supervisor.persistent_state_read_paths,
            fallback_state_file=config.supervisor.state_file,
        )
        self._standby: bool = loaded_state.standby
        self._standby_changed_at: Optional[float] = None
        self._standby_reason: Optional[str] = "persisted" if self._standby else None
        self._mode_lock = asyncio.Lock()

        if mock:
            self.shifter: Any = MockShifterClient(
                config.shifting,
                self._handle_shift_request,
                on_standby_toggle=self._handle_standby_toggle_request,
            )
            self.trainer: Any = MockTrainerClient(config.rider)
        else:
            self.shifter = ZwiftRideShifterClient(
                config.devices,
                config.shifting,
                self._handle_shift_request,
                on_standby_toggle=self._handle_standby_toggle_request,
                debug_ble=config.logging.debug_ble,
            )
            self.trainer = ZwiftCogTrainerClient(
                config.devices,
                config.rider,
                debug_ble=config.logging.debug_ble,
            )

        self._started_at = time.time()
        self._last_shift_time: Optional[float] = None
        self._last_shift_reason: Optional[str] = None
        self._total_shifts: int = 0
        self._sync_lock = asyncio.Lock()
        self._pending_sync = False
        self._stop_event = asyncio.Event()
        self._wakeup_event = asyncio.Event()
        self._scan_count = 0

    @property
    def standby(self) -> bool:
        return self._standby

    async def _handle_shift_request(self, delta: int, reason: str) -> None:
        """Callback invoked on shifter paddle press."""
        await self.shift(delta, reason=reason)

    async def _handle_standby_toggle_request(self, reason: str) -> None:
        """Callback invoked when the configured Standby toggle button (e.g. Y) is pressed."""
        await self.toggle_standby(reason=reason)

    async def set_standby(self, enabled: bool, reason: str = "manual") -> bool:
        """Enable or disable Standby mode (releasing or reclaiming trainer BLE control)."""
        async with self._mode_lock:
            target = bool(enabled)
            if target == self._standby:
                LOGGER.debug("Standby already %s [%s]", "ON" if target else "OFF", reason)
                return self._standby

            self._standby = target
            self._standby_changed_at = time.time()
            self._standby_reason = reason

            save_persistent_state(
                PersistentState(standby=self._standby),
                state_file=self.config.supervisor.state_file,
                runtime_sync_file=self.config.supervisor.runtime_state_sync_file,
            )

            if self._standby:
                LOGGER.info(
                    "STANDBY ENABLED [%s] - releasing trainer BLE control (shifter stays connected)",
                    reason,
                )
                try:
                    await self.trainer.disconnect()
                except Exception as exc:
                    LOGGER.debug("Error disconnecting trainer on standby: %s", exc)
            else:
                LOGGER.info(
                    "STANDBY DISABLED [%s] - resuming trainer virtual shifting",
                    reason,
                )
                if self.mock and not self.trainer.is_connected:
                    dummy_trainer = DiscoveredCandidate(
                        address="AA:BB:CC:DD:EE:FF",
                        name="KICKR CORE Zwift Cog (Mock)",
                        service_uuids=(),
                        manufacturer_data={},
                    )
                    await self.trainer.connect(dummy_trainer, self.gearbox)

            self._wakeup_event.set()
            self._update_systemd_status()
            return self._standby

    async def toggle_standby(self, reason: str = "toggle") -> bool:
        """Toggle Standby mode ON <-> OFF."""
        return await self.set_standby(not self._standby, reason=reason)

    async def shift(self, delta: int, reason: str = "manual") -> GearChange:
        """Change virtual gear by delta and push the new ratio to the trainer."""
        if self._standby:
            LOGGER.info("Ignoring shift (%+d) while in STANDBY [%s]", delta, reason)
            return GearChange(
                previous_gear=self.gearbox.current_gear,
                current_gear=self.gearbox.current_gear,
                gear_ratio=self.gearbox.current_ratio,
                max_gear=self.gearbox.max_gear,
                changed=False,
            )

        change = self.gearbox.shift(delta)
        self._last_shift_time = time.time()
        self._last_shift_reason = reason
        if change.changed:
            self._total_shifts += 1
            LOGGER.info(
                "Gear %d -> %d/%d (ratio %.2f) [%s]",
                change.previous_gear,
                change.current_gear,
                change.max_gear,
                change.gear_ratio,
                reason,
            )
            await self._sync_trainer_gear()
            self._update_systemd_status()
        else:
            LOGGER.debug(
                "Gear limit reached at %d/%d (ratio %.2f) [%s]",
                change.current_gear,
                change.max_gear,
                change.gear_ratio,
                reason,
            )
        return change

    async def set_gear(self, gear: int, reason: str = "manual") -> GearChange:
        """Jump directly to a 1-based gear index and push to the trainer."""
        if self._standby:
            LOGGER.info("Ignoring set_gear(%d) while in STANDBY [%s]", gear, reason)
            return GearChange(
                previous_gear=self.gearbox.current_gear,
                current_gear=self.gearbox.current_gear,
                gear_ratio=self.gearbox.current_ratio,
                max_gear=self.gearbox.max_gear,
                changed=False,
            )

        change = self.gearbox.set_gear(gear)
        self._last_shift_time = time.time()
        self._last_shift_reason = reason
        if change.changed:
            self._total_shifts += 1
        LOGGER.info(
            "Gear set to %d/%d (ratio %.2f) [%s]",
            change.current_gear,
            change.max_gear,
            change.gear_ratio,
            reason,
        )
        await self._sync_trainer_gear()
        self._update_systemd_status()
        return change

    async def reset_gear(self, reason: str = "reset") -> GearChange:
        """Reset to configured initial gear and push to the trainer."""
        if self._standby:
            LOGGER.info("Ignoring reset_gear while in STANDBY [%s]", reason)
            return GearChange(
                previous_gear=self.gearbox.current_gear,
                current_gear=self.gearbox.current_gear,
                gear_ratio=self.gearbox.current_ratio,
                max_gear=self.gearbox.max_gear,
                changed=False,
            )

        change = self.gearbox.reset()
        self._last_shift_time = time.time()
        self._last_shift_reason = reason
        LOGGER.info(
            "Gear reset to %d/%d (ratio %.2f) [%s]",
            change.current_gear,
            change.max_gear,
            change.gear_ratio,
            reason,
        )
        await self._sync_trainer_gear()
        self._update_systemd_status()
        return change

    async def _sync_trainer_gear(self) -> None:
        """Coalescing sync: ensures rapid shifts converge cleanly onto the latest gear."""
        if self._standby:
            return
        self._pending_sync = True
        if self._sync_lock.locked():
            return

        async with self._sync_lock:
            while self._pending_sync:
                self._pending_sync = False
                if self._standby:
                    return
                try:
                    await self.trainer.apply_gear(self.gearbox)
                except Exception as exc:
                    LOGGER.warning("Failed to send gear command to trainer: %s", exc)
                    try:
                        await self.trainer.disconnect()
                    except Exception:
                        pass
                    return

    def _update_systemd_status(self) -> None:
        shifter_state = "OK" if self.shifter.is_connected else "SEARCHING"
        if self._standby:
            self.notifier.status(
                f"STANDBY (Trainer Released) | Shifter: {shifter_state}"
            )
            return
        trainer_state = "OK" if self.trainer.is_connected else "SEARCHING"
        self.notifier.status(
            f"Gear {self.gearbox.current_gear}/{self.gearbox.max_gear} "
            f"(ratio {self.gearbox.current_ratio:.2f}) | "
            f"Shifter: {shifter_state} | Trainer: {trainer_state}"
        )

    def snapshot(self) -> Dict[str, Any]:
        """Return a JSON-serializable snapshot of controller state."""
        telemetry = self.trainer.telemetry
        return {
            "status": "ok",
            "mode": "mock" if self.mock else "ble",
            "standby": self._standby,
            "standby_button": self.config.shifting.standby_button,
            "standby_changed_at": self._standby_changed_at,
            "standby_reason": self._standby_reason,
            "uptime_s": round(time.time() - self._started_at, 1),
            "gear": {
                "current": self.gearbox.current_gear,
                "min": self.gearbox.min_gear,
                "max": self.gearbox.max_gear,
                "ratio": self.gearbox.current_ratio,
                "total_shifts": self._total_shifts,
                "last_shift_time": self._last_shift_time,
                "last_shift_reason": self._last_shift_reason,
                "shift_style": self.config.shifting.shift_style,
            },
            "shifter": {
                "connected": self.shifter.is_connected,
                "name": self.shifter.name,
                "address": self.shifter.address,
                "packet_count": self.shifter.packet_count,
                "last_packet_time": self.shifter.last_packet_time,
            },
            "trainer": {
                "connected": self.trainer.is_connected,
                "released_for_standby": self._standby,
                "name": self.trainer.name,
                "address": self.trainer.address,
                "protocol": self.trainer.active_protocol,
                "last_applied_gear": self.trainer.last_applied_gear,
                "last_applied_ratio": self.trainer.last_applied_ratio,
                "shifts_sent": self.trainer.shifts_sent,
                "telemetry": {
                    "power_watts": telemetry.power_watts,
                    "cadence_rpm": telemetry.cadence_rpm,
                    "speed_kmh": telemetry.speed_kmh,
                    "heart_rate_bpm": telemetry.heart_rate_bpm,
                    "last_update": self.trainer.last_telemetry_time,
                },
            },
            "supervisor": {
                "scans_completed": self._scan_count,
                "ble_adapter": self.config.devices.ble_adapter,
            },
        }

    def request_stop(self) -> None:
        """Signal the supervisor loop to exit cleanly."""
        self._stop_event.set()
        self._wakeup_event.set()

    async def _sleep_interruptible(self, seconds: float) -> None:
        if seconds <= 0:
            return
        tasks = [
            asyncio.create_task(self._stop_event.wait()),
            asyncio.create_task(self._wakeup_event.wait()),
        ]
        try:
            _done, pending = await asyncio.wait(
                tasks, timeout=seconds, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        finally:
            self._wakeup_event.clear()

    async def _run_mock_connections(self) -> None:
        dummy_shifter = DiscoveredCandidate(
            address="00:11:22:33:44:55",
            name="Zwift SF2 (Mock)",
            service_uuids=(),
            manufacturer_data={},
        )
        dummy_trainer = DiscoveredCandidate(
            address="AA:BB:CC:DD:EE:FF",
            name="KICKR CORE Zwift Cog (Mock)",
            service_uuids=(),
            manufacturer_data={},
        )
        if not self._standby:
            await self.trainer.connect(dummy_trainer, self.gearbox)
        await self.shifter.connect(dummy_shifter)
        self._update_systemd_status()

    async def _refresh_loop(self) -> None:
        interval = self.config.supervisor.gear_refresh_interval_s
        if interval <= 0:
            return
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass
            if self._stop_event.is_set():
                break
            if not self._standby and self.trainer.is_connected:
                await self._sync_trainer_gear()

    async def run(self) -> None:
        """Run the always-on supervisor loop until request_stop() is called."""
        self.notifier.ready()
        self._update_systemd_status()

        watchdog_task = asyncio.create_task(
            self.notifier.run_watchdog_loop(self._stop_event)
        )
        refresh_task = asyncio.create_task(self._refresh_loop())

        backoff = self.config.supervisor.reconnect_min_delay_s
        try:
            if self.mock:
                await self._run_mock_connections()
                await self._stop_event.wait()
                return

            LOGGER.info(
                "Starting Zwift Ride -> Zwift Cog BLE supervisor (adapter=%s, "
                "protocol=%s, shift_style=%s, initial_gear=%d, standby=%s, standby_button=%s)",
                self.config.devices.ble_adapter,
                self.config.devices.trainer_protocol,
                self.config.shifting.shift_style,
                self.gearbox.current_gear,
                self._standby,
                self.config.shifting.standby_button,
            )

            while not self._stop_event.is_set():
                self._wakeup_event.clear()

                if self._standby and self.trainer.is_connected:
                    try:
                        await self.trainer.disconnect()
                    except Exception as exc:
                        LOGGER.debug("Error disconnecting trainer in standby: %s", exc)

                need_shifter = not self.shifter.is_connected
                need_trainer = (not self._standby) and (not self.trainer.is_connected)

                if not need_shifter and not need_trainer:
                    # All required devices connected: zero BLE scanning to keep
                    # Pi Zero W CYW43438 Wi-Fi + BLE radio rock solid.
                    backoff = self.config.supervisor.reconnect_min_delay_s
                    self._update_systemd_status()
                    await self._wait_for_any_event()
                    continue

                self._update_systemd_status()
                missing = []
                if need_shifter:
                    missing.append("Zwift Ride shifter")
                if need_trainer:
                    missing.append("smart trainer")
                LOGGER.info(
                    "Scanning for %s (%.1fs)...",
                    " and ".join(missing),
                    self.config.supervisor.scan_timeout_s,
                )

                try:
                    candidates = await self._scanner(
                        self.config.supervisor.scan_timeout_s,
                        self.config.devices.ble_adapter,
                    )
                    self._scan_count += 1
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    LOGGER.error("BLE scan failed: %s", exc)
                    await self._sleep_interruptible(backoff)
                    backoff = min(
                        backoff * 1.5, self.config.supervisor.reconnect_max_delay_s
                    )
                    continue

                if self._stop_event.is_set():
                    break

                shifter_cand, trainer_cand = select_best_candidates(
                    candidates, self.config
                )
                made_progress = False

                if need_trainer and (not self._standby) and trainer_cand is not None:
                    try:
                        await self.trainer.connect(trainer_cand, self.gearbox)
                        made_progress = True
                    except Exception as exc:
                        LOGGER.warning(
                            "Failed to connect to trainer %s [%s]: %s",
                            trainer_cand.name,
                            trainer_cand.address,
                            exc,
                        )

                if self._stop_event.is_set():
                    break

                if need_shifter and shifter_cand is not None:
                    try:
                        await self.shifter.connect(shifter_cand)
                        made_progress = True
                    except Exception as exc:
                        LOGGER.warning(
                            "Failed to connect to shifter %s [%s]: %s",
                            shifter_cand.name,
                            shifter_cand.address,
                            exc,
                        )

                if made_progress:
                    backoff = self.config.supervisor.reconnect_min_delay_s
                    self._update_systemd_status()
                else:
                    await self._sleep_interruptible(backoff)
                    backoff = min(
                        backoff * 1.5, self.config.supervisor.reconnect_max_delay_s
                    )
        finally:
            self.notifier.stopping()
            self._stop_event.set()
            watchdog_task.cancel()
            refresh_task.cancel()
            await asyncio.gather(watchdog_task, refresh_task, return_exceptions=True)
            await self.shifter.disconnect()
            await self.trainer.disconnect()
            LOGGER.info("ShifterController stopped cleanly")

    async def _wait_for_any_event(self) -> None:
        """Sleep quietly until a BLE device disconnects, mode toggles, or stop is requested."""
        tasks = [
            asyncio.create_task(self._stop_event.wait()),
            asyncio.create_task(self._wakeup_event.wait()),
            asyncio.create_task(self.shifter.wait_disconnected()),
        ]
        if (not self._standby) and self.trainer.is_connected:
            tasks.append(asyncio.create_task(self.trainer.wait_disconnected()))

        try:
            _done, pending = await asyncio.wait(
                tasks, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        except asyncio.CancelledError:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
