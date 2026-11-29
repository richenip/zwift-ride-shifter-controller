# Raspberry Pi Zero W Headless Setup Guide (64GB microSDHC)

This guide takes you from a blank **64GB microSDHC card** and a **Raspberry Pi Zero W** to an always-on, headless, power-cut-proof Zwift Ride → Zwift Cog shifter controller that boots cleanly every time you plug it in.

---

## 1. Flash the 64GB microSDHC Card

1. Download and open **Raspberry Pi Imager** on your computer.
2. **Choose Device:** `Raspberry Pi Zero` (or `No filtering`).
3. **Choose OS:** **Raspberry Pi OS (other) → Raspberry Pi OS Lite (32-bit)** *(tested on Raspberry Pi OS 13 Trixie 32-bit `armv6l`)*
   > **Important:** The original **Raspberry Pi Zero W** has a 32-bit ARMv6 CPU. You **must** choose the **32-bit** Lite image (64-bit images will not boot on a Pi Zero W).
4. **Choose Storage:** Select your **64GB microSDHC card**.
5. Click **Next → Edit Settings** (OS Customisation):
   - **Hostname:** `zwift-shifter` (reachable on your network as `zwift-shifter.local`)
   - **Username & Password:** e.g., `pi` (and a strong password)
   - **Configure wireless LAN:** Enter your **2.4 GHz Wi-Fi SSID**, password, and country code *(Pi Zero W supports 2.4 GHz Wi-Fi only)*.
   - **Services tab:** Enable **SSH** (password or SSH public key).
6. Flash the card, insert it into the Pi Zero W, and power on. Give it ~90 seconds on first boot to expand the filesystem and join Wi-Fi.

---

## 2. Copy the Project & Run the One-Command Installer

From your computer (in this project folder):

```bash
scp -4 -r . pi@zwift-shifter.local:~/zwift-shifter-src
ssh -4 -t pi@zwift-shifter.local "cd ~/zwift-shifter-src && sudo bash deploy/install.sh"
```

*(Using `-4` avoids IPv6 `.local` mDNS delays on macOS.)*

What `install.sh` sets up automatically:
- Installs BlueZ, Python 3, `python3-bleak`, `python3-setuptools`, `rfkill`, and `iw` using prebuilt distro packages (fast install on ARMv6 Pi Zero W).
- Installs the controller into `/opt/zwift-shifter` and creates `/etc/zwift-shifter/config.toml` (preserving any existing config on upgrades).
- Enables `zwift-shifter.service` (auto-start on boot, `bt-prepare.sh` RF-kill unblock + `hci0` wait, `Restart=always`, `WatchdogSec=45`).
- Enables `zwift-shifter-state-sync.path` + `zwift-shifter-state-sync.service` so Standby mode toggles persist to `/boot/firmware/zwift-shifter-state.json` even with read-only OverlayFS active.
- Disables Wi-Fi power saving (`wifi-powersave-off.service`) for reliable SSH + BLE coexistence on the CYW43438 combo radio.
- Configures volatile 16MB RAM `journald` logging to prevent SD card wear.

---

## 3. Verify Discovery & Optionally Pin Your MAC Addresses

Wake up your **Zwift Ride** handlebars (press the **Z** button until the LED pulses blue) and power on your smart trainer with Zwift Cog (e.g., Wahoo KICKR CORE).

Watch the live controller logs:

```bash
ssh -4 pi@zwift-shifter.local "sudo journalctl -u zwift-shifter -f"
```

You should see:
1. `Connected to trainer: KICKR CORE ... via zwift`
2. `Connected to Zwift Ride shifter: Zwift Ride [...]`
3. Tapping the right/left shift paddles logs `Gear 12 -> 13/24 (ratio 2.61) [shifter:SHIFT_DOWN_R]` and immediately shifts the trainer.

### Pin Your Exact MAC Addresses & Rider Weight (Recommended)

Pinning your device MAC addresses makes boot-time reconnection finish in a single BLE scan:

```bash
sudo nano /etc/zwift-shifter/config.toml
```

Update:
```toml
[devices]
shifter_address = "XX:XX:XX:XX:XX:XX"
trainer_address = "YY:YY:YY:YY:YY:YY"

[rider]
rider_weight_kg = 70.0
```

Restart and verify:
```bash
sudo systemctl restart zwift-shifter
curl http://127.0.0.1:8080/status
```

---

## 4. Headless Web Dashboard & Standby Mode (Wahoo X SYSTM)

Open `http://zwift-shifter.local:8080/` from your phone or computer:
- **Live Gear & Telemetry:** Shows current virtual gear (`1`–`24`), gear ratio, connection badges, power, and cadence.
- **Standby Toggle:** Tap **Enter Standby** in the web dashboard *or* press the **`Y` button** on your Zwift Ride handlebars:
  - Immediately disconnects the Pi from your smart trainer so **Wahoo X SYSTM** (or any other ERG app) has exclusive trainer control.
  - Keeps the Zwift Ride handlebars connected so pressing **`Y`** resumes virtual shifting anytime.
  - Persists automatically across reboots and power cuts.

---

## 5. Make It Power-Cut Proof (Read-Only OverlayFS)

Once your configuration is finalized and tested, enable Raspberry Pi OS's built-in **OverlayFS** and read-only `/boot/firmware` so you can unplug power anytime without risking SD card corruption:

```bash
sudo raspi-config nonint enable_overlayfs
sudo raspi-config nonint enable_bootro
sudo systemctl reboot
```

After rebooting, verify both SD card partitions are read-only (`ro`):
```bash
mount | grep -E 'overlay|mmcblk0'
# /dev/mmcblk0p2 on /media/root-ro type ext4 (ro,...)
# overlayroot on / type overlay (rw,...)
# /dev/mmcblk0p1 on /boot/firmware type vfat (ro,...)
```

> **Making permanent changes later:** While OverlayFS is active, root filesystem edits only live in RAM until reboot (except Standby state, which syncs automatically to `/boot/firmware/zwift-shifter-state.json`). To permanently update code or `/etc/zwift-shifter/config.toml`, temporarily disable OverlayFS:
> ```bash
> sudo raspi-config nonint disable_overlayfs && sudo systemctl reboot
> # make your edits / run deploy/install.sh
> sudo raspi-config nonint enable_overlayfs && sudo systemctl reboot
> ```
