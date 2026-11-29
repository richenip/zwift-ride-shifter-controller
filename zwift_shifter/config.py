"""Configuration loading (TOML + environment overrides) with Python 3.9+ support.

Uses stdlib `tomllib` on Python 3.11+ and a lightweight zero-dependency TOML
subset parser on Python 3.9/3.10 so no external packages are needed on older
Raspberry Pi OS images.
"""

from __future__ import annotations

import ast
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .gears import DEFAULT_ZWIFT_24_GEAR_RATIOS

try:
    import tomllib  # type: ignore[import-not-found]
except ModuleNotFoundError:  # Python 3.9 / 3.10
    tomllib = None  # type: ignore[assignment]

VALID_TRAINER_PROTOCOLS = ("auto", "zwift", "ftms")
VALID_SHIFT_STYLES = ("sequential", "up_down", "shimano_2x")


@dataclass
class DevicesConfig:
    shifter_address: str = ""
    trainer_address: str = ""
    shifter_name_prefixes: Tuple[str, ...] = ("Zwift SF2", "Zwift Ride")
    trainer_name_prefixes: Tuple[str, ...] = (
        "KICKR",
        "ZWIFT HUB",
        "VICTORY",
        "DIRETO",
        "TACX",
        "WAHOO",
        "ELITE",
    )
    trainer_protocol: str = "auto"
    ble_adapter: str = "hci0"


@dataclass
class ShiftingConfig:
    shift_style: str = "sequential"
    initial_gear: int = 12
    debounce_ms: int = 60
    repeat_initial_ms: int = 400
    repeat_interval_ms: int = 180
    standby_button: str = "Y"
    standby_debounce_ms: int = 350
    custom_gear_ratios: Tuple[float, ...] = ()

    @property
    def effective_ratios(self) -> Tuple[float, ...]:
        return (
            self.custom_gear_ratios
            if self.custom_gear_ratios
            else DEFAULT_ZWIFT_24_GEAR_RATIOS
        )


@dataclass
class RiderConfig:
    rider_weight_kg: float = 75.0
    bike_weight_kg: float = 9.0
    init_simulation_mode: bool = True
    sim_grade_percent: float = 0.0
    sim_wind_mps: float = 0.0
    sim_crr: float = 0.004
    sim_cwa: float = 0.51


@dataclass
class SupervisorConfig:
    scan_timeout_s: float = 6.0
    reconnect_min_delay_s: float = 1.5
    reconnect_max_delay_s: float = 10.0
    gear_refresh_interval_s: float = 0.0
    state_file: str = "/var/lib/zwift-shifter/state.json"
    persistent_state_read_paths: Tuple[str, ...] = (
        "/boot/firmware/zwift-shifter-state.json",
        "/var/lib/zwift-shifter/state.json",
    )
    runtime_state_sync_file: str = "/run/zwift-shifter/state.json"


@dataclass
class HttpConfig:
    enabled: bool = True
    host: str = "0.0.0.0"
    port: int = 8080


@dataclass
class LoggingConfig:
    level: str = "INFO"
    debug_ble: bool = False


@dataclass
class AppConfig:
    devices: DevicesConfig = field(default_factory=DevicesConfig)
    shifting: ShiftingConfig = field(default_factory=ShiftingConfig)
    rider: RiderConfig = field(default_factory=RiderConfig)
    supervisor: SupervisorConfig = field(default_factory=SupervisorConfig)
    http: HttpConfig = field(default_factory=HttpConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)


def _strip_toml_comment(line: str) -> str:
    """Strip inline # comments outside quoted strings."""
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "'" and not in_double:
            in_single = not in_single
        elif ch == "#" and not in_single and not in_double:
            return line[:idx]
    return line


def _parse_simple_toml_value(raw: str) -> Any:
    val = raw.strip()
    if val == "true":
        return True
    if val == "false":
        return False
    if val.startswith("[") and val.endswith("]"):
        # Parse flat list of strings/numbers/booleans
        py_lit = (
            val.replace("true", "True").replace("false", "False")
            if '"' not in val and "'" not in val
            else val
        )
        return ast.literal_eval(py_lit)
    return ast.literal_eval(val)


def parse_toml(text: str) -> Dict[str, Any]:
    """Parse TOML text using stdlib tomllib (3.11+) or built-in fallback (3.9/3.10)."""
    if tomllib is not None:
        return tomllib.loads(text)

    data: Dict[str, Any] = {}
    current_section: Dict[str, Any] = data
    pending_key: Optional[str] = None
    pending_val: List[str] = []

    for raw_line in text.splitlines():
        line = _strip_toml_comment(raw_line).strip()
        if not line:
            continue

        if pending_key is not None:
            pending_val.append(line)
            joined = " ".join(pending_val)
            if joined.count("[") <= joined.count("]"):
                current_section[pending_key] = _parse_simple_toml_value(joined)
                pending_key = None
                pending_val = []
            continue

        if line.startswith("[") and line.endswith("]"):
            sec_name = line[1:-1].strip()
            current_section = data.setdefault(sec_name, {})
            continue

        if "=" not in line:
            raise ValueError(f"Invalid TOML line: {raw_line!r}")
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if val.startswith("[") and val.count("[") > val.count("]"):
            pending_key = key
            pending_val = [val]
            continue
        current_section[key] = _parse_simple_toml_value(val)

    if pending_key is not None:
        raise ValueError(f"Unterminated list for key {pending_key!r}")
    return data


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def load_config(path: Optional[Path] = None) -> AppConfig:
    """Load configuration from a TOML file (if provided/present) + env vars."""
    raw: Dict[str, Any] = {}
    if path is not None:
        config_path = Path(path)
        if not config_path.exists():
            raise FileNotFoundError(f"Configuration file not found: {config_path}")
        raw = parse_toml(config_path.read_text(encoding="utf-8"))

    cfg = AppConfig()

    dev = raw.get("devices", {})
    cfg.devices.shifter_address = str(
        os.environ.get("ZWIFT_SHIFTER_ADDRESS", dev.get("shifter_address", ""))
    ).strip()
    cfg.devices.trainer_address = str(
        os.environ.get("ZWIFT_TRAINER_ADDRESS", dev.get("trainer_address", ""))
    ).strip()
    if "shifter_name_prefixes" in dev:
        cfg.devices.shifter_name_prefixes = tuple(str(x) for x in dev["shifter_name_prefixes"])
    if "trainer_name_prefixes" in dev:
        cfg.devices.trainer_name_prefixes = tuple(str(x) for x in dev["trainer_name_prefixes"])
    cfg.devices.trainer_protocol = str(
        os.environ.get(
            "ZWIFT_TRAINER_PROTOCOL",
            dev.get("trainer_protocol", cfg.devices.trainer_protocol),
        )
    ).strip().lower()
    if cfg.devices.trainer_protocol not in VALID_TRAINER_PROTOCOLS:
        raise ValueError(
            f"Invalid trainer_protocol {cfg.devices.trainer_protocol!r}; "
            f"expected one of {VALID_TRAINER_PROTOCOLS}"
        )
    cfg.devices.ble_adapter = str(
        os.environ.get("ZWIFT_BLE_ADAPTER", dev.get("ble_adapter", cfg.devices.ble_adapter))
    ).strip()

    sh = raw.get("shifting", {})
    cfg.shifting.shift_style = str(
        os.environ.get("ZWIFT_SHIFT_STYLE", sh.get("shift_style", cfg.shifting.shift_style))
    ).strip().lower()
    if cfg.shifting.shift_style not in VALID_SHIFT_STYLES:
        raise ValueError(
            f"Invalid shift_style {cfg.shifting.shift_style!r}; "
            f"expected one of {VALID_SHIFT_STYLES}"
        )
    cfg.shifting.initial_gear = int(
        os.environ.get("ZWIFT_INITIAL_GEAR", sh.get("initial_gear", cfg.shifting.initial_gear))
    )
    cfg.shifting.debounce_ms = max(0, int(sh.get("debounce_ms", cfg.shifting.debounce_ms)))
    cfg.shifting.repeat_initial_ms = max(
        0, int(sh.get("repeat_initial_ms", cfg.shifting.repeat_initial_ms))
    )
    cfg.shifting.repeat_interval_ms = max(
        50, int(sh.get("repeat_interval_ms", cfg.shifting.repeat_interval_ms))
    )
    cfg.shifting.standby_button = str(
        os.environ.get(
            "ZWIFT_STANDBY_BUTTON",
            sh.get("standby_button", cfg.shifting.standby_button),
        )
    ).strip().upper()
    cfg.shifting.standby_debounce_ms = max(
        0, int(sh.get("standby_debounce_ms", cfg.shifting.standby_debounce_ms))
    )
    if "custom_gear_ratios" in sh and sh["custom_gear_ratios"]:
        cfg.shifting.custom_gear_ratios = tuple(float(x) for x in sh["custom_gear_ratios"])

    rider = raw.get("rider", {})
    cfg.rider.rider_weight_kg = float(
        os.environ.get(
            "ZWIFT_RIDER_WEIGHT_KG",
            rider.get("rider_weight_kg", cfg.rider.rider_weight_kg),
        )
    )
    cfg.rider.bike_weight_kg = float(
        os.environ.get(
            "ZWIFT_BIKE_WEIGHT_KG",
            rider.get("bike_weight_kg", cfg.rider.bike_weight_kg),
        )
    )
    cfg.rider.init_simulation_mode = _env_bool(
        "ZWIFT_INIT_SIM_MODE",
        bool(rider.get("init_simulation_mode", cfg.rider.init_simulation_mode)),
    )
    cfg.rider.sim_grade_percent = float(
        rider.get("sim_grade_percent", cfg.rider.sim_grade_percent)
    )
    cfg.rider.sim_wind_mps = float(rider.get("sim_wind_mps", cfg.rider.sim_wind_mps))
    cfg.rider.sim_crr = float(rider.get("sim_crr", cfg.rider.sim_crr))
    cfg.rider.sim_cwa = float(rider.get("sim_cwa", cfg.rider.sim_cwa))

    sup = raw.get("supervisor", {})
    cfg.supervisor.scan_timeout_s = max(
        1.0, float(sup.get("scan_timeout_s", cfg.supervisor.scan_timeout_s))
    )
    cfg.supervisor.reconnect_min_delay_s = max(
        0.5, float(sup.get("reconnect_min_delay_s", cfg.supervisor.reconnect_min_delay_s))
    )
    cfg.supervisor.reconnect_max_delay_s = max(
        cfg.supervisor.reconnect_min_delay_s,
        float(sup.get("reconnect_max_delay_s", cfg.supervisor.reconnect_max_delay_s)),
    )
    cfg.supervisor.gear_refresh_interval_s = max(
        0.0, float(sup.get("gear_refresh_interval_s", cfg.supervisor.gear_refresh_interval_s))
    )
    cfg.supervisor.state_file = str(
        os.environ.get("ZWIFT_STATE_FILE", sup.get("state_file", cfg.supervisor.state_file))
    ).strip()
    if "persistent_state_read_paths" in sup:
        cfg.supervisor.persistent_state_read_paths = tuple(
            str(x) for x in sup["persistent_state_read_paths"]
        )
    cfg.supervisor.runtime_state_sync_file = str(
        os.environ.get(
            "ZWIFT_RUNTIME_STATE_SYNC_FILE",
            sup.get("runtime_state_sync_file", cfg.supervisor.runtime_state_sync_file),
        )
    ).strip()

    http = raw.get("http", {})
    cfg.http.enabled = _env_bool("ZWIFT_HTTP_ENABLED", bool(http.get("enabled", cfg.http.enabled)))
    cfg.http.host = str(os.environ.get("ZWIFT_HTTP_HOST", http.get("host", cfg.http.host)))
    cfg.http.port = int(os.environ.get("ZWIFT_HTTP_PORT", http.get("port", cfg.http.port)))

    log = raw.get("logging", {})
    cfg.logging.level = str(
        os.environ.get("ZWIFT_LOG_LEVEL", log.get("level", cfg.logging.level))
    ).upper()
    cfg.logging.debug_ble = _env_bool(
        "ZWIFT_DEBUG_BLE", bool(log.get("debug_ble", cfg.logging.debug_ble))
    )

    return cfg
