"""Command-line entry point for the headless Zwift Ride shifter controller."""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from pathlib import Path
from typing import List, Optional

from . import __version__
from .config import AppConfig, load_config
from .controller import ShifterController, scan_ble_devices
from .http_server import HeadlessHttpServer
from .shifter import score_shifter_candidate
from .trainer import score_trainer_candidate

DEFAULT_CONFIG_PATHS = (
    Path("/etc/zwift-shifter/config.toml"),
    Path("./config.toml"),
)


def _configure_logging(level_name: str) -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
        force=True,
    )
    # Keep bleak/dbus internals quiet unless DEBUG is explicitly requested.
    if level > logging.DEBUG:
        logging.getLogger("bleak").setLevel(logging.WARNING)
        logging.getLogger("dbus_fast").setLevel(logging.WARNING)


def _resolve_config_path(explicit: Optional[str]) -> Optional[Path]:
    if explicit:
        return Path(explicit)
    for candidate in DEFAULT_CONFIG_PATHS:
        if candidate.exists():
            return candidate
    return None


async def _run_scan(cfg: AppConfig, scan_seconds: float) -> int:
    print(
        f"Scanning BLE devices for {scan_seconds:.1f}s on adapter {cfg.devices.ble_adapter}..."
    )
    candidates = await scan_ble_devices(scan_seconds, cfg.devices.ble_adapter)
    if not candidates:
        print("No BLE devices discovered.")
        return 0

    print(f"\nDiscovered {len(candidates)} BLE device(s):\n")
    for cand in sorted(candidates, key=lambda c: c.rssi if c.rssi is not None else -999, reverse=True):
        s_score = score_shifter_candidate(cand, cfg.devices)
        t_score = score_trainer_candidate(cand, cfg.devices)
        tags: List[str] = []
        if s_score > 0:
            tags.append(f"SHIFTER(score={s_score})")
        if t_score > 0:
            tags.append(f"TRAINER(score={t_score})")
        tag_str = f"  <-- {', '.join(tags)}" if tags else ""
        rssi_str = f"{cand.rssi} dBm" if cand.rssi is not None else "n/a"
        uuids_str = ", ".join(cand.service_uuids) if cand.service_uuids else "none"
        print(
            f"  {cand.address:20s}  {cand.name or '(unnamed)':24s}  RSSI={rssi_str:8s}  UUIDs=[{uuids_str}]{tag_str}"
        )
    print(
        "\nTip: Copy the MAC addresses above into shifter_address / trainer_address "
        "in /etc/zwift-shifter/config.toml to pin your exact devices."
    )
    return 0


async def _run_daemon(cfg: AppConfig, mock: bool) -> int:
    controller = ShifterController(cfg, mock=mock)
    http_server: Optional[HeadlessHttpServer] = None

    if cfg.http.enabled:
        http_server = HeadlessHttpServer(controller, host=cfg.http.host, port=cfg.http.port)
        await http_server.start()

    loop = asyncio.get_running_loop()

    def _on_signal(sig_name: str) -> None:
        logging.getLogger(__name__).info("Received %s, shutting down...", sig_name)
        controller.request_stop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _on_signal, sig.name)
        except NotImplementedError:
            pass

    try:
        await controller.run()
    finally:
        if http_server is not None:
            await http_server.stop()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="zwift-shifter",
        description="Headless Raspberry Pi Zero W controller for Zwift Ride shifters -> Zwift Cog.",
    )
    parser.add_argument(
        "-c",
        "--config",
        help="Path to TOML configuration file (default: /etc/zwift-shifter/config.toml or ./config.toml).",
    )
    parser.add_argument(
        "--scan",
        action="store_true",
        help="Scan nearby BLE devices, identify Zwift Ride shifters & trainers, and exit.",
    )
    parser.add_argument(
        "--scan-seconds",
        type=float,
        default=8.0,
        help="Duration of --scan discovery window in seconds (default: 8.0).",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Run with in-memory mock BLE shifter & trainer (for testing without hardware).",
    )
    parser.add_argument(
        "--debug-ble",
        action="store_true",
        help="Enable verbose DEBUG logging including raw BLE hex frames.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    config_path = _resolve_config_path(args.config)
    cfg = load_config(config_path)

    if args.debug_ble:
        cfg.logging.debug_ble = True
        cfg.logging.level = "DEBUG"

    _configure_logging(cfg.logging.level)
    if config_path is not None:
        logging.getLogger(__name__).info("Loaded configuration from %s", config_path)
    else:
        logging.getLogger(__name__).info("No config file found; using defaults + environment")

    try:
        if args.scan:
            return asyncio.run(_run_scan(cfg, args.scan_seconds))
        return asyncio.run(_run_daemon(cfg, mock=args.mock))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
