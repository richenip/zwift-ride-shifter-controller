#!/usr/bin/env bash
# Atomically persist Zwift Shifter Standby state to /boot/firmware even when
# OverlayFS and read-only /boot/firmware are enabled.
set -euo pipefail

SRC="/run/zwift-shifter/state.json"
BOOT_MOUNT="/boot/firmware"
DST="${BOOT_MOUNT}/zwift-shifter-state.json"

if [ ! -f "${SRC}" ]; then
    exit 0
fi

# Validate compact JSON payload before touching /boot/firmware
PAYLOAD="$(cat "${SRC}")"
if [ "${#PAYLOAD}" -gt 256 ]; then
    echo "Refusing oversized state payload (${#PAYLOAD} bytes)" >&2
    exit 1
fi
if ! printf '%s' "${PAYLOAD}" | grep -Eq '^\{"standby": (true|false)\}$'; then
    echo "Refusing unexpected state payload" >&2
    exit 1
fi

# Skip disk write completely if already synced
if [ -f "${DST}" ] && cmp -s "${SRC}" "${DST}"; then
    exit 0
fi

if [ ! -d "${BOOT_MOUNT}" ]; then
    exit 0
fi

WAS_RO=0
if findmnt -no OPTIONS "${BOOT_MOUNT}" 2>/dev/null | grep -Eq '(^|,)ro(,|$)'; then
    WAS_RO=1
fi

cleanup() {
    sync || true
    if [ "${WAS_RO}" -eq 1 ]; then
        mount -o remount,ro "${BOOT_MOUNT}" || true
    fi
}
trap cleanup EXIT

if [ "${WAS_RO}" -eq 1 ]; then
    mount -o remount,rw "${BOOT_MOUNT}"
fi

TMP="${BOOT_MOUNT}/.zwift-shifter-state.tmp"
printf '%s\n' "${PAYLOAD}" > "${TMP}"
sync
mv -f "${TMP}" "${DST}"
sync
