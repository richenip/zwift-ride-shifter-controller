#!/usr/bin/env bash
# Prepare the Raspberry Pi Zero W Bluetooth controller (CYW43438) before daemon start.
set -euo pipefail

ADAPTER="${ZWIFT_BLE_ADAPTER:-hci0}"

if command -v rfkill >/dev/null 2>&1; then
    rfkill unblock bluetooth || true
fi

# Wait up to 20s for hciuart to finish uploading CYW43438 firmware on boot
for _ in $(seq 1 20); do
    if [ -d "/sys/class/bluetooth/${ADAPTER}" ]; then
        break
    fi
    sleep 1
done

if command -v hciconfig >/dev/null 2>&1; then
    hciconfig "${ADAPTER}" up || true
fi

if command -v bluetoothctl >/dev/null 2>&1; then
    bluetoothctl power on >/dev/null 2>&1 || true
fi
