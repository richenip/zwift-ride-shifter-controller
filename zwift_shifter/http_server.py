"""Zero-dependency asyncio HTTP status & control server for headless Pi Zero W.

Endpoints:
  - GET  /               -> Mobile-friendly live dashboard with Standby toggle
  - GET  /status         -> Full JSON status snapshot
  - GET  /health         -> Minimal JSON liveness check
  - POST /shift/up       -> Shift +1 gear (harder)
  - POST /shift/down     -> Shift -1 gear (easier)
  - POST /gear/<n>       -> Jump directly to 1-based gear n
  - POST /reset          -> Reset to initial_gear
  - POST /standby/toggle -> Toggle Standby mode ON/OFF (persists across reboot)
  - POST /standby/on     -> Enter Standby mode (releases trainer for Wahoo X ERG)
  - POST /standby/off    -> Exit Standby mode (resumes virtual shifting)
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Optional, Tuple
from urllib.parse import urlparse

LOGGER = logging.getLogger(__name__)

DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>Zwift Shifter Controller</title>
  <style>
    :root { color-scheme: dark; }
    body {
      margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #0f1218; color: #f1f5f9; display: flex; justify-content: center; padding: 20px;
    }
    .card {
      width: 100%; max-width: 420px; background: #181e29; border-radius: 16px;
      padding: 22px; box-shadow: 0 12px 32px rgba(0,0,0,0.45);
    }
    .header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; }
    h1 { margin: 0; font-size: 1.05rem; color: #94a3b8; font-weight: 600; letter-spacing: 0.03em; text-transform: uppercase; }
    .gear-box {
      text-align: center; padding: 20px 0; background: #111620; border-radius: 12px; margin-bottom: 14px;
      transition: opacity 0.2s;
    }
    .gear-box.standby { opacity: 0.55; }
    .gear-num { font-size: 4.8rem; font-weight: 800; line-height: 1; color: #ff6b2b; }
    .gear-box.standby .gear-num { color: #60a5fa; font-size: 2.6rem; padding: 14px 0; }
    .gear-meta { margin-top: 8px; font-size: 0.95rem; color: #94a3b8; }
    .controls { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-bottom: 12px; }
    button {
      border: none; border-radius: 10px; padding: 14px; font-size: 1.02rem; font-weight: 700;
      cursor: pointer; background: #263143; color: #f8fafc; width: 100%;
    }
    button:active { transform: scale(0.98); }
    button:disabled { opacity: 0.4; cursor: not-allowed; }
    button.up { background: #ff6b2b; color: #0f1218; }
    button.standby-btn {
      margin-bottom: 16px; background: #1e3a5f; color: #bfdbfe; border: 1px solid #3b82f6;
    }
    button.standby-btn.resume {
      background: #14532d; color: #bbf7d0; border: 1px solid #22c55e;
    }
    .row { display: flex; justify-content: space-between; padding: 8px 0; border-top: 1px solid #242d3d; font-size: 0.9rem; }
    .badge { padding: 2px 9px; border-radius: 999px; font-size: 0.78rem; font-weight: 700; }
    .ok { background: #14532d; color: #86efac; }
    .wait { background: #451a03; color: #fdba74; }
    .stby { background: #1e3a8a; color: #93c5fd; }
    .sub { color: #94a3b8; font-size: 0.82rem; margin-top: 10px; text-align: center; }
  </style>
</head>
<body>
  <div class="card">
    <div class="header">
      <h1>Zwift Ride Controller</h1>
      <span id="modeBadge" class="badge ok">ACTIVE</span>
    </div>
    <div class="gear-box" id="gearBox">
      <div class="gear-num" id="gear">--</div>
      <div class="gear-meta" id="ratio">Ratio --</div>
    </div>
    <div class="controls">
      <button id="btnDown" onclick="post('/shift/down')">- Easier</button>
      <button id="btnUp" class="up" onclick="post('/shift/up')">+ Harder</button>
    </div>
    <button id="standbyBtn" class="standby-btn" onclick="post('/standby/toggle')">
      Enter Standby (Release Trainer for Wahoo X)
    </button>
    <div class="row"><span>Zwift Ride Shifter</span><span id="shifter" class="badge wait">Searching</span></div>
    <div class="row"><span>Zwift Cog Trainer</span><span id="trainer" class="badge wait">Searching</span></div>
    <div class="row"><span>Power / Cadence</span><span id="telemetry">--</span></div>
    <div class="row"><span>Total Shifts</span><span id="shifts">0</span></div>
    <div class="sub" id="meta">Connecting...</div>
  </div>
  <script>
    async function post(path) {
      await fetch(path, { method: 'POST' });
      await refresh();
    }
    async function refresh() {
      try {
        const res = await fetch('/status');
        const d = await res.json();
        const inStandby = !!d.standby;
        const gb = document.getElementById('gearBox');
        const modeBadge = document.getElementById('modeBadge');
        const standbyBtn = document.getElementById('standbyBtn');
        const btnDown = document.getElementById('btnDown');
        const btnUp = document.getElementById('btnUp');

        gb.className = 'gear-box' + (inStandby ? ' standby' : '');
        btnDown.disabled = inStandby;
        btnUp.disabled = inStandby;

        if (inStandby) {
          modeBadge.textContent = 'STANDBY';
          modeBadge.className = 'badge stby';
          document.getElementById('gear').textContent = 'STANDBY';
          document.getElementById('ratio').textContent =
            'Trainer released for Wahoo X (press ' + (d.standby_button || 'Y') + ' to resume)';
          standbyBtn.textContent = 'Resume Virtual Shifting';
          standbyBtn.className = 'standby-btn resume';
        } else {
          modeBadge.textContent = 'ACTIVE';
          modeBadge.className = 'badge ok';
          document.getElementById('gear').textContent = d.gear.current + ' / ' + d.gear.max;
          document.getElementById('ratio').textContent =
            'Ratio ' + d.gear.ratio.toFixed(2) + ' (' + d.gear.shift_style + ')';
          standbyBtn.textContent = 'Enter Standby (Release Trainer for Wahoo X)';
          standbyBtn.className = 'standby-btn';
        }

        const sh = document.getElementById('shifter');
        sh.textContent = d.shifter.connected ? (d.shifter.name || 'Connected') : 'Searching';
        sh.className = 'badge ' + (d.shifter.connected ? 'ok' : 'wait');

        const tr = document.getElementById('trainer');
        if (inStandby) {
          tr.textContent = 'Released (Standby)';
          tr.className = 'badge stby';
        } else {
          tr.textContent = d.trainer.connected
            ? ((d.trainer.name || 'Connected') + ' [' + d.trainer.protocol + ']')
            : 'Searching';
          tr.className = 'badge ' + (d.trainer.connected ? 'ok' : 'wait');
        }

        const t = d.trainer.telemetry;
        const p = (!inStandby && t.power_watts != null) ? (t.power_watts + ' W') : '--';
        const c = (!inStandby && t.cadence_rpm != null) ? (t.cadence_rpm + ' rpm') : '--';
        document.getElementById('telemetry').textContent = p + ' / ' + c;
        document.getElementById('shifts').textContent = d.gear.total_shifts;
        document.getElementById('meta').textContent =
          'Handlebar toggle: ' + (d.standby_button || 'Y') + ' button | Uptime: ' + Math.round(d.uptime_s) + 's';
      } catch (e) {
        document.getElementById('meta').textContent = 'Offline - retrying...';
      }
    }
    refresh();
    setInterval(refresh, 1000);
  </script>
</body>
</html>
"""


def _build_http_response(
    status_code: int,
    reason: str,
    body: bytes,
    content_type: str = "application/json; charset=utf-8",
) -> bytes:
    headers = (
        f"HTTP/1.1 {status_code} {reason}\r\n"
        f"Content-Type: {content_type}\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Cache-Control: no-store\r\n"
        f"Connection: close\r\n"
        f"\r\n"
    )
    return headers.encode("ascii") + body


class HeadlessHttpServer:
    """Minimal asyncio HTTP server exposing controller status, shifts, and Standby toggle."""

    def __init__(self, controller: Any, host: str = "0.0.0.0", port: int = 8080) -> None:
        self._controller = controller
        self._host = host
        self._port = port
        self._server: Optional[asyncio.AbstractServer] = None

    @property
    def bound_port(self) -> int:
        if self._server and self._server.sockets:
            return int(self._server.sockets[0].getsockname()[1])
        return self._port

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle_client, self._host, self._port
        )
        LOGGER.info(
            "Headless HTTP status server listening on http://%s:%d",
            self._host,
            self.bound_port,
        )

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _route(self, method: str, path: str) -> Tuple[int, str, bytes, str]:
        if method == "GET" and path == "/":
            return (
                200,
                "OK",
                DASHBOARD_HTML.encode("utf-8"),
                "text/html; charset=utf-8",
            )

        if method == "GET" and path == "/health":
            body = json.dumps({"status": "ok"}).encode("utf-8")
            return 200, "OK", body, "application/json; charset=utf-8"

        if method == "GET" and path == "/status":
            body = json.dumps(self._controller.snapshot(), indent=2).encode("utf-8")
            return 200, "OK", body, "application/json; charset=utf-8"

        if method == "POST" and path == "/standby/toggle":
            enabled = await self._controller.toggle_standby(reason="http:toggle")
            body = json.dumps({"standby": enabled}).encode("utf-8")
            return 200, "OK", body, "application/json; charset=utf-8"

        if method == "POST" and path == "/standby/on":
            enabled = await self._controller.set_standby(True, reason="http:on")
            body = json.dumps({"standby": enabled}).encode("utf-8")
            return 200, "OK", body, "application/json; charset=utf-8"

        if method == "POST" and path == "/standby/off":
            enabled = await self._controller.set_standby(False, reason="http:off")
            body = json.dumps({"standby": enabled}).encode("utf-8")
            return 200, "OK", body, "application/json; charset=utf-8"

        if method == "POST" and path == "/shift/up":
            change = await self._controller.shift(1, reason="http:up")
            body = json.dumps(
                {
                    "gear": change.current_gear,
                    "ratio": change.gear_ratio,
                    "changed": change.changed,
                    "standby": self._controller.standby,
                }
            ).encode("utf-8")
            return 200, "OK", body, "application/json; charset=utf-8"

        if method == "POST" and path == "/shift/down":
            change = await self._controller.shift(-1, reason="http:down")
            body = json.dumps(
                {
                    "gear": change.current_gear,
                    "ratio": change.gear_ratio,
                    "changed": change.changed,
                    "standby": self._controller.standby,
                }
            ).encode("utf-8")
            return 200, "OK", body, "application/json; charset=utf-8"

        if method == "POST" and path == "/reset":
            change = await self._controller.reset_gear(reason="http:reset")
            body = json.dumps(
                {
                    "gear": change.current_gear,
                    "ratio": change.gear_ratio,
                    "standby": self._controller.standby,
                }
            ).encode("utf-8")
            return 200, "OK", body, "application/json; charset=utf-8"

        if method == "POST" and path.startswith("/gear/"):
            raw_num = path[len("/gear/") :]
            try:
                gear_num = int(raw_num)
            except ValueError:
                err = json.dumps({"error": "Invalid gear integer"}).encode("utf-8")
                return 400, "Bad Request", err, "application/json; charset=utf-8"
            change = await self._controller.set_gear(gear_num, reason="http:set")
            body = json.dumps(
                {
                    "gear": change.current_gear,
                    "ratio": change.gear_ratio,
                    "changed": change.changed,
                    "standby": self._controller.standby,
                }
            ).encode("utf-8")
            return 200, "OK", body, "application/json; charset=utf-8"

        err = json.dumps({"error": f"Not found: {method} {path}"}).encode("utf-8")
        return 404, "Not Found", err, "application/json; charset=utf-8"

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            raw_req = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
            first_line = raw_req.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
            parts = first_line.split()
            if len(parts) < 2:
                resp = _build_http_response(400, "Bad Request", b'{"error":"Malformed request"}')
            else:
                method = parts[0].upper()
                path = urlparse(parts[1]).path
                status, reason, body, ctype = await self._route(method, path)
                resp = _build_http_response(status, reason, body, content_type=ctype)
            writer.write(resp)
            await writer.drain()
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError):
            pass
        except Exception as exc:
            LOGGER.debug("HTTP handler error: %s", exc)
            try:
                writer.write(
                    _build_http_response(
                        500, "Internal Server Error", b'{"error":"Internal error"}'
                    )
                )
                await writer.drain()
            except Exception:
                pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
