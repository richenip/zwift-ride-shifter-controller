#!/usr/bin/env bash
# Remove the Zwift Shifter Controller systemd service and installation directory.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
    echo "Please run as root: sudo bash deploy/uninstall.sh"
    exit 1
fi

systemctl stop zwift-shifter.service || true
systemctl disable zwift-shifter.service || true
systemctl stop zwift-shifter-state-sync.path || true
systemctl disable zwift-shifter-state-sync.path || true
systemctl disable wifi-powersave-off.service || true

rm -f /etc/systemd/system/zwift-shifter.service
rm -f /etc/systemd/system/zwift-shifter-state-sync.service
rm -f /etc/systemd/system/zwift-shifter-state-sync.path
rm -f /etc/systemd/system/wifi-powersave-off.service
rm -f /etc/dbus-1/system.d/zwift-shifter-bluez.conf
rm -f /etc/systemd/journald.conf.d/zwift-shifter.conf
systemctl daemon-reload
systemctl reload dbus || true
systemctl restart systemd-journald || true

rm -rf /opt/zwift-shifter
echo "Removed /opt/zwift-shifter and systemd services."
echo "Note: /etc/zwift-shifter/config.toml was preserved (delete manually if desired)."
