"""Persistent state management (Standby mode) with OverlayFS-safe sync support.

On read-only OverlayFS Raspberry Pi deployments:
  - Startup reads from `persistent_state_read_paths` (checking
    `/boot/firmware/zwift-shifter-state.json` first).
  - State changes are written atomically to `runtime_state_sync_file`
    (`/run/zwift-shifter/state.json`), which triggers the privileged
    `zwift-shifter-state-sync.path` systemd unit to atomically sync the file
    to `/boot/firmware/zwift-shifter-state.json` and remount `/boot/firmware`
    read-only immediately.
  - On standard writable systems (or tests), state is also written directly to
    `state_file`.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class PersistentState:
    """Minimal controller state persisted across reboots."""

    standby: bool = False


def _atomic_write_text(path: Path, text: str) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp, path)
        return True
    except OSError as exc:
        LOGGER.debug("Could not write state file %s: %s", path, exc)
        return False


def load_persistent_state(
    read_paths: Sequence[str], fallback_state_file: Optional[str] = None
) -> PersistentState:
    """Load persisted standby state from the first readable existing JSON file."""
    candidates = [p for p in read_paths if p]
    if fallback_state_file and fallback_state_file not in candidates:
        candidates.append(fallback_state_file)

    for raw_path in candidates:
        path = Path(raw_path)
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("standby"), bool):
                LOGGER.info(
                    "Loaded persisted state from %s (standby=%s)",
                    path,
                    data["standby"],
                )
                return PersistentState(standby=data["standby"])
        except Exception as exc:
            LOGGER.warning("Ignoring invalid state file %s: %s", path, exc)

    return PersistentState(standby=False)


def save_persistent_state(
    state: PersistentState,
    *,
    state_file: str = "",
    runtime_sync_file: str = "",
) -> bool:
    """Persist standby state to configured state and/or systemd sync files."""
    payload = json.dumps({"standby": bool(state.standby)}, sort_keys=True) + "\n"
    saved_any = False

    if state_file:
        if _atomic_write_text(Path(state_file), payload):
            saved_any = True

    if runtime_sync_file:
        if _atomic_write_text(Path(runtime_sync_file), payload):
            saved_any = True

    if not saved_any:
        LOGGER.warning("Failed to persist standby state to any configured path")
    return saved_any
