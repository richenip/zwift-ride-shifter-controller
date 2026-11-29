# Zwift Ride Shifter Controller (Raspberry Pi Zero W)

An always-on, headless, power-cut-proof Bluetooth Low Energy (BLE) controller written in lightweight Python for a **Raspberry Pi Zero W**. It listens to **Zwift Ride** handlebar shifters (`Zwift Ride` / `Zwift SF2`) and shifts your **Zwift Cog** virtual gears on any Zwift Ready smart trainer (verified live on a **Wahoo KICKR CORE** with Zwift Cog) — with automatic fallback to standard Bluetooth FTMS (`0x1826`) for non-Zwift-Ready trainers.

> **Hardware note:** The physical **Zwift Cog** is a fixed single-speed sprocket mounted on a smart trainer. Virtual shifting works by sending the target virtual gear ratio over BLE to the smart trainer (`0xFC82` / `00000001-19ca-...`, `HubCommand` `0x04` → `PhysicalParam.GearRatioX10000`), which instantaneously adjusts electromagnetic flywheel resistance across 24 virtual gears (`0.75` to `5.49`).

---

## Features

- **Zero-touch power-on operation:** Managed by `systemd` (`Type=notify` + `WatchdogSec=45` + `Restart=always`) with automatic Bluetooth RF-kill unblock and `hci0` boot preparation (`deploy/bt-prepare.sh`).
- **Raspberry Pi Zero W (ARMv6 / CYW43438) optimized:**
  - Only **one** external dependency (`bleak`) — zero C++/Rust compilation needed (built-in pure-Python Protobuf wire codec, TOML loader, async HTTP server, and `sd_notify` watchdog).
  - Coordinated BLE supervisor stops scanning completely once all required devices are connected, keeping the shared 2.4 GHz Wi-Fi/SSH + BLE radio rock solid (`wifi-powersave-off.service` included).
  - Volatile 16MB RAM `journald` config + read-only **OverlayFS** + read-only `/boot/firmware` protect your microSDHC card from wear and sudden power cuts.
- **Native Zwift BLE Protocol:**
  - **Zwift Ride Shifter (`Zwift Ride` / `Zwift SF2`):** Connects via `0xFC82` / `00000001-19ca-...`, completes the `"RideOn"` handshake, decodes `0x23` (`RideKeyPadStatus`) active-low 32-bit button bitmasks, supports debouncing, hold-to-repeat multi-shifting, and 3 shift styles (`sequential`, `up_down`, `shimano_2x`).
  - **Zwift Cog Smart Trainer:** Connects via `0xFC82` / `00000001-19ca-...`, completes the `"RideOn"` handshake, initializes optional standalone simulation mode (`0x04` `SimulationParam`), sends `0x04` `PhysicalParam` (`GearRatioX10000`, `BikeWeightx100`, `RiderWeightx100`) on every shift and reconnect, and parses live `0x03` (`HubRidingData`) telemetry (watts, cadence, speed, HR).
  - **FTMS Fallback (`0x1826`):** Automatically falls back to standard FTMS Target Resistance Level (`0x2AD9`) if the trainer does not expose Zwift's native virtual shifting service.
- **Standby Toggle for Wahoo X SYSTM / ERG Workouts (Persistent Across Reboots):**
  - Toggle **Standby** anytime by pressing the **`Y` button** on your Zwift Ride handlebars or tapping the button on the web dashboard (`POST /standby/toggle`).
  - **Standby ON:** Immediately disconnects the Pi from the smart trainer (releasing BLE control cleanly for apps like Wahoo X SYSTM ERG mode), ignores accidental shift paddle presses, and keeps the Zwift Ride handlebars connected so pressing **`Y`** resumes virtual shifting anytime.
  - **OverlayFS-safe persistence:** Standby state is synced via `zwift-shifter-state-sync.path` → `deploy/persist-state.sh` to `/boot/firmware/zwift-shifter-state.json` (briefly remounting `/boot/firmware` `rw`, atomically writing + `sync`, and immediately remounting back to `ro`), so your mode persists across power cuts and reboots even with read-only OverlayFS enabled.
- **Headless Web Dashboard & REST API:** Lightweight mobile-friendly UI at `http://zwift-shifter.local:8080/` plus JSON endpoints.
- **Offline Mock Mode:** Test the full controller, shifting logic, Standby mode, and dashboard without hardware using `--mock`.

---

## Architecture Overview

```text
┌────────────────────┐  BLE 0xFC82 / 0x23 (RideKeyPadStatus)   ┌───────────────────────────────┐
│   Zwift Ride       ├────────────────────────────────────────►│   Raspberry Pi Zero W         │
│   Handlebars       │   • Paddles -> Gear +/- (1..24)         │   zwift-shifter.service       │
│   (Zwift SF2)      │   • Y button -> Standby ON/OFF          │                               │
└────────────────────┘                                         │  • Pure-Python Protobuf codec │
                                                               │  • VirtualGearbox (0.75-5.49) │
┌────────────────────┐  BLE 0xFC82 / 0x04 (HubCommand)         │  • Coordinated BLE supervisor │
│   Smart Trainer    │◄────────────────────────────────────────┤  • Async HTTP UI (:8080)      │
│   + Zwift Cog      │   • PhysicalParam (GearRatioX10000)     │  • systemd watchdog           │
│   (e.g. KICKR CORE)│   • SimulationParam (standalone flat)   └──────────────┬────────────────┘
└────────────────────┘   • Released completely in Standby                     │ /run/zwift-shifter/state.json
                                                                              ▼
                                                               ┌───────────────────────────────┐
                                                               │ zwift-shifter-state-sync.path │
                                                               │ -> atomic sync to /boot/...   │
                                                               │    then immediate remount ro  │
                                                               └───────────────────────────────┘
```

---

## Quick Start

### 1. Deploy to Raspberry Pi Zero W
See the complete step-by-step SD card, headless Wi-Fi/SSH, MAC pinning, and read-only OverlayFS guide in [`deploy/PI_ZERO_W_SETUP.md`](deploy/PI_ZERO_W_SETUP.md), or run on your Pi Zero W:

```bash
scp -4 -r . pi@zwift-shifter.local:~/zwift-shifter-src
ssh -4 -t pi@zwift-shifter.local "cd ~/zwift-shifter-src && sudo bash deploy/install.sh"
```

### 2. Test Locally Without Hardware (`--mock`)

```bash
python3 -m zwift_shifter --mock
# Open http://localhost:8080/ in a browser, or:
curl http://localhost:8080/status
curl -X POST http://localhost:8080/shift/up
curl -X POST http://localhost:8080/standby/toggle
```

### 3. Scan for Your Zwift Ride & Trainer MAC Addresses

```bash
python3 -m zwift_shifter --scan
```

### 4. Run Automated Tests

```bash
python3 -m unittest discover -s tests -v
```

---

## HTTP Dashboard & REST API (`:8080`)

| Endpoint | Method | Description |
| :--- | :--- | :--- |
| `/` | `GET` | Mobile-friendly live gear & Standby dashboard |
| `/status` | `GET` | Full JSON status (gear, ratio, Standby state, shifter/trainer connections, telemetry) |
| `/health` | `GET` | Minimal liveness check (`{"status": "ok"}`) |
| `/shift/up` | `POST` | Shift +1 gear (harder); ignored while in Standby |
| `/shift/down` | `POST` | Shift -1 gear (easier); ignored while in Standby |
| `/gear/<n>` | `POST` | Jump directly to 1-based gear `n` (`1`–`24`) |
| `/reset` | `POST` | Reset to `initial_gear` |
| `/standby/toggle` | `POST` | Toggle Standby ON ↔ OFF (persisted to disk) |
| `/standby/on` | `POST` | Enter Standby (release trainer for Wahoo X / ERG apps) |
| `/standby/off` | `POST` | Exit Standby (reconnect trainer and resume virtual shifting) |

---

## Shift Styles & Controls (`config.toml`)

| `shift_style` | Right Paddles (`SHIFT_UP_R` / `SHIFT_DOWN_R`) | Left Paddles (`SHIFT_UP_L` / `SHIFT_DOWN_L`) |
| :--- | :--- | :--- |
| `sequential` *(default)* | **+1** harder gear (both paddles) | **-1** easier gear (both paddles) |
| `up_down` | Top = **+1**, Bottom = **-1** | Top = **+1**, Bottom = **-1** |
| `shimano_2x` | Top = **+1**, Bottom = **-1** | Top = **+4**, Bottom = **-4** (virtual front chainring) |

- **Standby Toggle Button:** Configurable via `standby_button` (default `"Y"`; set `"NONE"` to disable).

---

## Coexistence with Wahoo X (SYSTM) & Other Apps

- **ERG Mode Workouts (automatic power control):** Press **`Y`** on your Zwift Ride handlebars (or tap **Enter Standby** in the web dashboard). The Pi immediately disconnects from your trainer so Wahoo X SYSTM has exclusive BLE control with zero resistance conflicts.
- **Level Mode / Free Rides / Sprints (manual gearing):** Press **`Y`** again (or tap **Resume Virtual Shifting**) and disable Trainer Control in SYSTM's Devices panel (keep Power + Cadence on for workout recording). The Pi provides all 24 virtual gears on your Zwift Cog while SYSTM records your ride.

---

## Project Layout

```text
zwift_shifter/
  protobuf_wire.py  # Minimal zero-dependency protobuf wire encoder/decoder
  protocol.py       # Zwift Ride (0x23), HubCommand (0x04), HubRidingData (0x03), FTMS
  gears.py          # Official 24-speed Zwift virtual gear table (0.75 - 5.49)
  config.py         # TOML + env config loader (Python 3.9+ stdlib only)
  state.py          # Atomic Standby state loader/saver with OverlayFS sync support
  shifter.py        # Zwift Ride BLE client, debouncer, hold-to-repeat, Y standby toggle
  trainer.py        # Zwift Cog ZVS + FTMS fallback BLE client
  controller.py     # Always-on coordinated BLE supervisor + Standby state machine
  http_server.py    # Zero-dependency asyncio dashboard + JSON/REST control server
  watchdog.py       # Pure-Python systemd sd_notify + watchdog heartbeat
  mock.py           # In-memory mock shifter & trainer for offline testing
  cli.py            # CLI entry point (--scan, --mock, --debug-ble, --config)
deploy/
  install.sh                       # One-command Raspberry Pi Zero W installer
  uninstall.sh                     # Clean uninstaller
  bt-prepare.sh                    # Boot-time rfkill unblock & hci0 power-on helper
  persist-state.sh                 # OverlayFS-safe atomic sync to /boot/firmware
  zwift-shifter.service            # Always-on systemd unit with watchdog
  zwift-shifter-state-sync.path    # Watches /run/zwift-shifter/state.json
  zwift-shifter-state-sync.service # Oneshot sync service for Standby persistence
  wifi-powersave-off.service       # Disables Wi-Fi power saving for SSH+BLE stability
  PI_ZERO_W_SETUP.md               # Complete 64GB SD card headless Pi Zero W guide
tests/                             # 26-test unittest suite (protocol, gears, standby, HTTP)
```
