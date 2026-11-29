"""Async integration tests for the zero-dependency headless HTTP status/control server."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from typing import Tuple

from zwift_shifter.config import AppConfig
from zwift_shifter.controller import ShifterController
from zwift_shifter.http_server import HeadlessHttpServer


class _FakeStreamWriter:
    """In-memory StreamWriter capture so HTTP wire tests work in any sandboxed CI."""

    def __init__(self) -> None:
        self.buffer = bytearray()
        self.closed = False

    def write(self, data: bytes) -> None:
        self.buffer.extend(data)

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None


async def _send_http(
    server: HeadlessHttpServer, method: str, path: str
) -> Tuple[int, dict, str]:
    reader = asyncio.StreamReader()
    raw_req = f"{method} {path} HTTP/1.1\r\nHost: zwift-shifter.local\r\n\r\n".encode(
        "ascii"
    )
    reader.feed_data(raw_req)
    reader.feed_eof()
    writer = _FakeStreamWriter()

    await server._handle_client(reader, writer)  # type: ignore[arg-type]

    header_block, _, body = bytes(writer.buffer).partition(b"\r\n\r\n")
    header_lines = header_block.decode("ascii").split("\r\n")
    status_code = int(header_lines[0].split()[1])
    headers = {}
    for line in header_lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return status_code, headers, body.decode("utf-8")


class TestHeadlessHttpServer(unittest.IsolatedAsyncioTestCase):
    async def test_endpoints_and_standby_toggle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig()
            cfg.shifting.initial_gear = 12
            state_path = str(Path(tmp) / "state.json")
            cfg.supervisor.state_file = state_path
            cfg.supervisor.persistent_state_read_paths = (state_path,)
            cfg.supervisor.runtime_state_sync_file = str(Path(tmp) / "runtime.json")

            controller = ShifterController(cfg, mock=True)
            run_task = asyncio.create_task(controller.run())
            server = HeadlessHttpServer(controller, host="127.0.0.1", port=8080)
            await asyncio.sleep(0.03)

            try:
                code, headers, html = await _send_http(server, "GET", "/")
                self.assertEqual(code, 200)
                self.assertIn("text/html", headers.get("content-type", ""))
                self.assertIn("Zwift Ride Controller", html)
                self.assertIn("/standby/toggle", html)

                code, _, health_body = await _send_http(server, "GET", "/health")
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(health_body)["status"], "ok")

                code, _, up_body = await _send_http(server, "POST", "/shift/up")
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(up_body)["gear"], 13)

                code, _, down_body = await _send_http(server, "POST", "/shift/down")
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(down_body)["gear"], 12)

                code, _, set_body = await _send_http(server, "POST", "/gear/20")
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(set_body)["gear"], 20)

                # Toggle Standby ON via HTTP
                code, _, stby_body = await _send_http(server, "POST", "/standby/toggle")
                self.assertEqual(code, 200)
                self.assertTrue(json.loads(stby_body)["standby"])

                code, _, status_body = await _send_http(server, "GET", "/status")
                self.assertEqual(code, 200)
                status = json.loads(status_body)
                self.assertTrue(status["standby"])
                self.assertTrue(status["trainer"]["released_for_standby"])
                self.assertFalse(status["trainer"]["connected"])
                self.assertTrue(status["shifter"]["connected"])

                # Shifting while in Standby is ignored
                code, _, ignored_up = await _send_http(server, "POST", "/shift/up")
                self.assertEqual(code, 200)
                self.assertFalse(json.loads(ignored_up)["changed"])
                self.assertEqual(json.loads(ignored_up)["gear"], 20)

                # Exit Standby via /standby/off
                code, _, off_body = await _send_http(server, "POST", "/standby/off")
                self.assertEqual(code, 200)
                self.assertFalse(json.loads(off_body)["standby"])
                self.assertTrue(controller.trainer.is_connected)

                code, _, reset_body = await _send_http(server, "POST", "/reset")
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(reset_body)["gear"], 12)

                code, _, _ = await _send_http(server, "POST", "/gear/notanumber")
                self.assertEqual(code, 400)

                code, _, _ = await _send_http(server, "GET", "/does-not-exist")
                self.assertEqual(code, 404)
            finally:
                controller.request_stop()
                await run_task


if __name__ == "__main__":
    unittest.main()
