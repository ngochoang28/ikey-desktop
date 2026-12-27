"""Live localhost HTTP/MJPEG integration tests for WdaTouchBackend, MultiTouchEngine & MjpegStreamReader."""

from __future__ import annotations

import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import List

from ikey_desktop.core.coords import CoordinateMapper
from ikey_desktop.core.input_engine import MultiTouchEngine
from ikey_desktop.core.mjpeg_stream import MjpegStreamReader
from ikey_desktop.core.profile import create_free_fire_preset
from ikey_desktop.core.touch_backend import WdaTouchBackend, orientation_to_rotation_deg


class _FakeWdaState:
    def __init__(self) -> None:
        self.settings_calls: List[dict] = []
        self.action_calls: List[dict] = []


def _start_mock_wda_server(state: _FakeWdaState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args) -> None:
            return

        def _send_json(self, code: int, obj: dict) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/status":
                self._send_json(200, {"sessionId": "fake-sess-123", "value": {"state": "success"}})
            elif self.path == "/session/fake-sess-123/window/size":
                self._send_json(200, {"value": {"width": 844, "height": 390}})
            elif self.path == "/session/fake-sess-123/orientation":
                self._send_json(200, {"value": "LANDSCAPE"})
            else:
                self._send_json(404, {"value": {"error": "not found"}})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            if self.path.endswith("/appium/settings"):
                state.settings_calls.append(body)
                self._send_json(200, {"value": body.get("settings", {})})
            elif self.path.endswith("/actions"):
                state.action_calls.append(body)
                self._send_json(200, {"value": None})
            else:
                self._send_json(404, {"value": {"error": "not found"}})

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, port


def _start_mock_mjpeg_server(frames_to_send: List[bytes]):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args) -> None:
            return

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=--BoundaryString")
            self.end_headers()
            try:
                for jpeg in frames_to_send:
                    part = (
                        b"--BoundaryString\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        + f"Content-Length: {len(jpeg)}\r\n\r\n".encode("ascii")
                        + jpeg
                        + b"\r\n"
                    )
                    self.wfile.write(part)
                    self.wfile.flush()
                    time.sleep(0.02)
            except OSError:
                pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, port


class TestLiveWdaAndMjpeg(unittest.TestCase):
    def test_wda_connect_settings_and_simultaneous_multitouch(self) -> None:
        state = _FakeWdaState()
        server, port = _start_mock_wda_server(state)
        try:
            backend = WdaTouchBackend(f"http://127.0.0.1:{port}")
            w, h = backend.connect()
            self.assertEqual((w, h), (844.0, 390.0))
            self.assertEqual(backend.get_orientation(), "LANDSCAPE")
            self.assertEqual(orientation_to_rotation_deg("LANDSCAPE", w, h), 270)
            self.assertEqual(orientation_to_rotation_deg("UIA_DEVICE_ORIENTATION_LANDSCAPERIGHT", w, h), 90)
            self.assertEqual(orientation_to_rotation_deg("PORTRAIT", 390, 844), 0)
            self.assertTrue(backend.is_connected)
            self.assertEqual(len(state.settings_calls), 1)
            self.assertEqual(state.settings_calls[0]["settings"]["waitForIdleTimeout"], 0)
            self.assertFalse(state.settings_calls[0]["settings"]["shouldWaitForQuiescence"])

            profile = create_free_fire_preset()
            mapper = CoordinateMapper(w, h)
            engine = MultiTouchEngine(profile, mapper, backend)
            engine.set_play_enabled(True)
            engine.set_mouse_locked(True)

            # Simultaneously hold W (joystick), hold LMB (fire), tap Space (jump), and move mouse!
            self.assertTrue(engine.on_key_down("W"))
            self.assertTrue(engine.on_key_down("LMB"))
            self.assertTrue(engine.on_key_down("Space"))
            engine.on_mouse_delta(25.0, -8.0)

            active_fingers = engine.step_once()
            self.assertEqual(active_fingers, 4)
            self.assertEqual(len(state.action_calls), 1)

            pointer_ids = {a["id"] for a in state.action_calls[0]["actions"]}
            self.assertIn("wasd_stick", pointer_ids)
            self.assertIn("camera_aim", pointer_ids)
            self.assertIn("tap_jump", pointer_ids)
            self.assertIn("hold_fire", pointer_ids)

            # Next tick: tap_jump is consumed once, camera had no new delta, W + LMB remain held
            active_next = engine.step_once()
            self.assertEqual(active_next, 2)

            engine.release_all()
            self.assertEqual(engine.step_once(), 0)
            backend.disconnect()
        finally:
            server.shutdown()
            server.server_close()

    def test_mjpeg_stream_reader_extracts_frames(self) -> None:
        fake_jpegs = [
            b"\xff\xd8\xff\xe0FRAME_ONE_DATA\xff\xd9",
            b"\xff\xd8\xff\xe0FRAME_TWO_DATA\xff\xd9",
            b"\xff\xd8\xff\xe0FRAME_THREE_DATA\xff\xd9",
        ]
        server, port = _start_mock_mjpeg_server(fake_jpegs)
        received: List[bytes] = []
        done = threading.Event()

        def on_frame(data: bytes, _fps: float) -> None:
            received.append(data)
            if len(received) >= 3:
                done.set()

        reader = MjpegStreamReader(
            url=f"http://127.0.0.1:{port}",
            on_frame=on_frame,
            reconnect_delay=0.2,
        )
        try:
            reader.start()
            self.assertTrue(done.wait(timeout=3.0), f"Only got {len(received)} frames")
            self.assertEqual(received[:3], fake_jpegs)
        finally:
            reader.stop()
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
