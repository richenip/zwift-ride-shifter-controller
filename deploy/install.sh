#!/usr/bin/env bash
# One-command idempotent installer for Raspberry Pi Zero W (Raspberry Pi OS Lite 32-bit).
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
    echo "Please run as root: sudo bash deploy/install.sh"
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
INSTALL_DIR="/opt/zwift-shifter"
CONFIG_DIR="/etc/zwift-shifter"
CONFIG_FILE="${CONFIG_DIR}/config.toml"
SERVICE_USER="zwiftshifter"

echo "==> [1/7] Installing system packages (BlueZ, Python 3, rfkill, iw)..."
apt-get update -qq
apt-get install -y --no-install-recommends \
    bluez \
    rfkill \
    iw \
    python3 \
    python3-venv \
    python3-pip \
    python3-setuptools \
    python3-dbus || true

# Install prebuilt distro python3-bleak if available (saves time on ARMv6 Pi Zero W)
apt-get install -y --no-install-recommends python3-bleak || true

echo "==> [2/7] Creating system user '${SERVICE_USER}' in 'bluetooth' group..."
if ! id -u "${SERVICE_USER}" >/dev/null 2>&1; then
    useradd --system --no-create-home --shell /usr/sbin/nologin --groups bluetooth "${SERVICE_USER}"
else
    usermod -a -G bluetooth "${SERVICE_USER}"
fi

echo "==> [3/7] Installing application files into ${INSTALL_DIR}..."
mkdir -p "${INSTALL_DIR}"
cp -r "${SRC_DIR}/zwift_shifter" "${INSTALL_DIR}/"
cp -r "${SRC_DIR}/deploy" "${INSTALL_DIR}/"
cp "${SRC_DIR}/pyproject.toml" "${SRC_DIR}/requirements.txt" "${SRC_DIR}/README.md" "${SRC_DIR}/config.example.toml" "${INSTALL_DIR}/"
chmod +x "${INSTALL_DIR}/deploy/bt-prepare.sh" "${INSTALL_DIR}/deploy/persist-state.sh" "${INSTALL_DIR}/deploy/install.sh" "${INSTALL_DIR}/deploy/uninstall.sh"

echo "==> [4/7] Setting up Python virtual environment (reusing system site packages)..."
python3 -m venv --system-site-packages "${INSTALL_DIR}/venv"
"${INSTALL_DIR}/venv/bin/pip" install --no-cache-dir --no-build-isolation --no-deps -e "${INSTALL_DIR}" || \
    "${INSTALL_DIR}/venv/bin/pip" install --no-cache-dir -e "${INSTALL_DIR}"

# Verify bleak is importable; install via pip if distro package was unavailable
if ! "${INSTALL_DIR}/venv/bin/python" -c "import bleak" >/dev/null 2>&1; then
    echo "    Installing bleak via pip..."
    "${INSTALL_DIR}/venv/bin/pip" install --no-cache-dir "bleak>=0.21.1"
fi

echo "==> [5/7] Configuring ${CONFIG_FILE}..."
mkdir -p "${CONFIG_DIR}"
if [ ! -f "${CONFIG_FILE}" ]; then
    cp "${INSTALL_DIR}/config.example.toml" "${CONFIG_FILE}"
    echo "    Created default configuration at ${CONFIG_FILE}"
else
    echo "    Preserving existing configuration at ${CONFIG_FILE}"
fi
chown -R root:bluetooth "${CONFIG_DIR}"
chmod 640 "${CONFIG_FILE}"
chown -R "${SERVICE_USER}:bluetooth" "${INSTALL_DIR}"
chmod 755 "${INSTALL_DIR}/deploy/bt-prepare.sh" "${INSTALL_DIR}/deploy/persist-state.sh"

echo "==> [6/7] Reducing SD card log wear (volatile 16MB journald)..."
mkdir -p /etc/systemd/journald.conf.d
cat >/etc/systemd/journald.conf.d/zwift-shifter.conf <<'EOF'
[Journal]
Storage=volatile
RuntimeMaxUse=16M
EOF
systemctl restart systemd-journald || true

echo "==> [7/7] Enabling Bluetooth, Wi-Fi stability, and zwift-shifter boot services..."
systemctl enable bluetooth.service
systemctl start bluetooth.service || true

cp "${INSTALL_DIR}/deploy/wifi-powersave-off.service" /etc/systemd/system/wifi-powersave-off.service
cp "${INSTALL_DIR}/deploy/zwift-shifter.service" /etc/systemd/system/zwift-shifter.service
cp "${INSTALL_DIR}/deploy/zwift-shifter-state-sync.service" /etc/systemd/system/zwift-shifter-state-sync.service
cp "${INSTALL_DIR}/deploy/zwift-shifter-state-sync.path" /etc/systemd/system/zwift-shifter-state-sync.path

# Ensure Bluetooth D-Bus policy grants the bluetooth group full access
cat >/etc/dbus-1/system.d/zwift-shifter-bluez.conf <<'EOF'
<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-BUS Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <policy group="bluetooth">
    <allow send_destination="org.bluez"/>
    <allow send_interface="org.bluez.Agent1"/>
    <allow send_interface="org.bluez.GattCharacteristic1"/>
    <allow send_interface="org.bluez.GattDescriptor1"/>
    <allow send_interface="org.freedesktop.DBus.ObjectManager"/>
    <allow send_interface="org.freedesktop.DBus.Properties"/>
  </policy>
</busconfig>
EOF
systemctl reload dbus || true

systemctl daemon-reload
systemctl enable wifi-powersave-off.service
systemctl start wifi-powersave-off.service || true
systemctl enable zwift-shifter-state-sync.path
systemctl restart zwift-shifter-state-sync.path
systemctl enable zwift-shifter.service
systemctl restart zwift-shifter.service

echo ""
echo "================================================================="
echo " Zwift Shifter Controller installed and running!"
echo "-----------------------------------------------------------------"
echo " Check status:   systemctl status zwift-shifter"
echo " Live logs:      journalctl -u zwift-shifter -f"
echo " Scan BLE:       sudo -u ${SERVICE_USER} ${INSTALL_DIR}/venv/bin/zwift-shifter --scan"
echo " Edit config:    sudo nano ${CONFIG_FILE}"
echo " Web dashboard:  http://$(hostname -I | awk '{print $1}'):8080"
echo "================================================================="
