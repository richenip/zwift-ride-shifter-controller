"""Zero-dependency systemd sd_notify & watchdog heartbeat support.

Uses Linux abstract/filesystem Unix datagram sockets (`NOTIFY_SOCKET`) directly
via Python stdlib `socket`, avoiding any C/systemd-python build dependencies on
Raspberry Pi Zero W.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
from typing import Optional

LOGGER = logging.getLogger(__name__)


class SystemdNotifier:
    """Minimal systemd sd_notify client."""

    def __init__(self, notify_socket: Optional[str] = None) -> None:
        self._addr = notify_socket if notify_socket is not None else os.environ.get("NOTIFY_SOCKET")

    @property
    def enabled(self) -> bool:
        return bool(self._addr)

    def notify(self, state: str) -> bool:
        if not self._addr:
            return False
        addr = self._addr
        if addr.startswith("@"):
            addr = "\0" + addr[1:]
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
                sock.sendto(state.encode("utf-8"), addr)
            return True
        except OSError as exc:
            LOGGER.debug("sd_notify(%r) failed: %s", state, exc)
            return False

    def ready(self) -> bool:
        return self.notify("READY=1")

    def stopping(self) -> bool:
        return self.notify("STOPPING=1")

    def status(self, text: str) -> bool:
        return self.notify(f"STATUS={text}")

    def watchdog(self) -> bool:
        return self.notify("WATCHDOG=1")

    def watchdog_interval_s(self) -> Optional[float]:
        """Return half of WATCHDOG_USEC in seconds if systemd watchdog is active."""
        raw = os.environ.get("WATCHDOG_USEC")
        if not raw or not self.enabled:
            return None
        try:
            usec = int(raw)
        except ValueError:
            return None
        if usec <= 0:
            return None
        return max(1.0, (usec / 1_000_000.0) / 2.0)

    async def run_watchdog_loop(self, stop_event: asyncio.Event) -> None:
        interval = self.watchdog_interval_s()
        if interval is None:
            return
        LOGGER.info("Systemd watchdog heartbeat enabled (interval=%.1fs)", interval)
        while not stop_event.is_set():
            self.watchdog()
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
