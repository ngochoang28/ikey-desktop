"""Live TCP integration tests for Phase 2: H.264 IKH4 stream, IKTouchSocketServer, stateful hold & WDA patcher."""

from __future__ import annotations

import socket
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import List, Tuple

from ikey_desktop.core.coords import CoordinateMapper
from ikey_desktop.core.h264_stream import (
    H264Packet,
    H264StreamReader,
    cg_orientation_to_rotation_deg,
    pack_ikh4_packet,
)
from ikey_desktop.core.input_engine import MultiTouchEngine
from ikey_desktop.core.profile import create_free_fire_preset
from ikey_desktop.core.socket_touch_backend import (
    CMD_BATCH,
    CMD_PING,
    CMD_RELEASE_ALL,
    CMD_SET_ORIENTATION,
    CMD_STATEFUL,
    PHASE_DOWN,
    PHASE_MOVE,
    PHASE_UP,
    SocketTouchBackend,
)


def _recv_exact(conn: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return b""
        buf.extend(chunk)
    return bytes(buf)


class _MockIKTouchServer:
    """In-process TCP mock matching ios/wda_patch/IKTouchSocketServer.inc.m wire format."""

    def __init__(self, reject_stateful: bool = False) -> None:
        self.reject_stateful = reject_stateful
        self.received_stateful: List[List[Tuple[int, int, float, float]]] = []
        self.received_batch: List[List[Tuple[int, float, float, float, float, int]]] = []
        self.release_all_count: int = 0
        self.orientations: List[int] = []

        self._stop = threading.Event()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self.port = self._sock.getsockname()[1]
        self._sock.listen(4)
        self._sock.settimeout(0.3)
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _send_ack(self, conn: socket.socket, ok: bool, mode: int, err: str = "") -> None:
        err_bytes = err.encode("utf-8")
        hdr = struct.pack(">2sBBI", b"OK" if ok else b"ER", mode, len(err_bytes), 420)
        conn.sendall(hdr + err_bytes)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conn.settimeout(1.0)
            try:
                while not self._stop.is_set():
                    hdr = _recv_exact(conn, 4)
                    if len(hdr) < 4:
                        break
                    magic, cmd, count = struct.unpack(">2sBB", hdr)
                    if magic != b"IK":
                        break
                    if cmd == CMD_PING:
                        self._send_ack(conn, True, 2 if self.reject_stateful else 1)
                    elif cmd == CMD_SET_ORIENTATION:
                        self.orientations.append(count)
                        self._send_ack(conn, True, 2 if self.reject_stateful else 1)
                    elif cmd == CMD_RELEASE_ALL:
                        self.release_all_count += 1
                        self._send_ack(conn, True, 2 if self.reject_stateful else 1)
                    elif cmd == CMD_STATEFUL:
                        body = _recv_exact(conn, count * 12)
                        entries = []
                        for i in range(count):
                            fid, phase, x, y, _dur = struct.unpack(
                                ">BBffH", body[i * 12 : (i + 1) * 12]
                            )
                            entries.append((fid, phase, x, y))
                        self.received_stateful.append(entries)
                        if self.reject_stateful:
                            self._send_ack(conn, False, 2, "open path rejected")
                        else:
                            self._send_ack(conn, True, 1)
                    elif cmd == CMD_BATCH:
                        body = _recv_exact(conn, count * 20)
                        entries = []
                        for i in range(count):
                            fid, _fl, sx, sy, ex, ey, dur = struct.unpack(
                                ">BBffffH", body[i * 20 : (i + 1) * 20]
                            )
                            entries.append((fid, sx, sy, ex, ey, dur))
                        self.received_batch.append(entries)
                        self._send_ack(conn, True, 2 if self.reject_stateful else 1)
            except OSError:
                pass
            finally:
                conn.close()

    def close(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except Exception:
            pass
        self._thread.join(timeout=1.5)


class TestPhase2H264AndStatefulTouch(unittest.TestCase):
    def test_h264_ikh4_live_tcp_framing_and_orientation(self) -> None:
        self.assertEqual(cg_orientation_to_rotation_deg(6, 592, 1280), 270)
        self.assertEqual(cg_orientation_to_rotation_deg(8, 592, 1280), 90)
        self.assertEqual(cg_orientation_to_rotation_deg(1, 592, 1280), 0)
        self.assertEqual(cg_orientation_to_rotation_deg(6, 1280, 592), 0)

        sample_packets = [
            pack_ikh4_packet(592, 1280, 6, True, b"\x00\x00\x00\x01\x67SPS\x00\x00\x00\x01\x68PPS"),
            pack_ikh4_packet(592, 1280, 6, False, b"\x00\x00\x00\x01\x41SLICE_DATA"),
        ]

        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.listen(1)

        def _serve() -> None:
            conn, _ = srv.accept()
            try:
                for p in sample_packets:
                    conn.sendall(p)
            finally:
                conn.close()

        t = threading.Thread(target=_serve, daemon=True)
        t.start()

        received: List[H264Packet] = []
        done = threading.Event()

        def on_pkt(pkt: H264Packet, _fps: float) -> None:
            received.append(pkt)
            if len(received) >= 2:
                done.set()

        reader = H264StreamReader(
            host="127.0.0.1",
            port=port,
            on_raw_packet=on_pkt,
            reconnect_delay=0.2,
        )
        try:
            reader.start()
            self.assertTrue(done.wait(timeout=3.0))
            self.assertEqual(received[0].width, 592)
            self.assertEqual(received[0].height, 1280)
            self.assertEqual(received[0].cg_orientation, 6)
            self.assertTrue(received[0].is_keyframe)
            self.assertFalse(received[1].is_keyframe)
            self.assertIn(b"SLICE_DATA", received[1].payload)
        finally:
            reader.stop()
            srv.close()

    def test_stateful_continuous_wasd_hold_zero_flicker_and_multitouch(self) -> None:
        mock_srv = _MockIKTouchServer(reject_stateful=False)
        backend = SocketTouchBackend(
            host="127.0.0.1",
            socket_port=mock_srv.port,
            wda_url="http://127.0.0.1:1",  # intentionally unreachable to test fallback metadata
            timeout=1.5,
        )
        try:
            w, h = backend.connect()
            self.assertEqual((w, h), (844.0, 390.0))
            self.assertTrue(backend.supports_stateful)

            profile = create_free_fire_preset()
            mapper = CoordinateMapper(w, h)
            engine = MultiTouchEngine(profile, mapper, backend)
            engine.set_play_enabled(True)
            engine.set_mouse_locked(True)

            # 1. Press and hold W -> emits DOWN(1, center) then MOVE(1, up)
            engine.on_key_down("W")
            self.assertEqual(engine.step_once(), 1)
            self.assertEqual(len(mock_srv.received_stateful), 2)
            self.assertEqual(mock_srv.received_stateful[0][0][:2], (1, PHASE_DOWN))
            self.assertEqual(mock_srv.received_stateful[1][0][:2], (1, PHASE_MOVE))

            # 2. Keep holding W for 5 ticks -> ZERO new packets (no lift / no "nhấp nhả"!)
            for _ in range(5):
                self.assertEqual(engine.step_once(), 1)
            self.assertEqual(len(mock_srv.received_stateful), 2)

            # 3. Add D while holding W -> single MOVE(1, diag) WITHOUT lifting!
            engine.on_key_down("D")
            self.assertEqual(engine.step_once(), 1)
            self.assertEqual(len(mock_srv.received_stateful), 3)
            self.assertEqual(mock_srv.received_stateful[2], [(1, PHASE_MOVE, mock_srv.received_stateful[2][0][2], mock_srv.received_stateful[2][0][3])])

            # 4. Simultaneously hold LMB (Fire) + tap Space (Jump) + move Mouse Aim!
            engine.on_key_down("LMB")
            engine.on_key_down("Space")
            engine.on_mouse_delta(20.0, -5.0)
            active = engine.step_once()
            # Fingers 1 (WASD), 2 (Aim), 3 (LMB) remain held; Finger 9 (Space) tapped down & up
            self.assertEqual(active, 3)

            # 5. Release W and D while keeping LMB held -> ONLY finger 1 lifts!
            prev_len = len(mock_srv.received_stateful)
            engine.on_key_up("W")
            engine.on_key_up("D")
            self.assertEqual(engine.step_once(), 2)  # Aim + LMB still down
            lifted = mock_srv.received_stateful[prev_len]
            self.assertEqual(len(lifted), 1)
            self.assertEqual(lifted[0][:2], (1, PHASE_UP))

            backend.disconnect()
            self.assertGreaterEqual(mock_srv.release_all_count, 1)
        finally:
            mock_srv.close()

    def test_automatic_fallback_to_binary_batch_when_stateful_rejected(self) -> None:
        mock_srv = _MockIKTouchServer(reject_stateful=True)
        backend = SocketTouchBackend(
            host="127.0.0.1",
            socket_port=mock_srv.port,
            wda_url="http://127.0.0.1:1",
            timeout=1.5,
        )
        try:
            w, h = backend.connect()
            self.assertFalse(backend.supports_stateful)

            profile = create_free_fire_preset()
            mapper = CoordinateMapper(w, h)
            engine = MultiTouchEngine(profile, mapper, backend)
            engine.set_play_enabled(True)
            engine.on_key_down("W")
            self.assertEqual(engine.step_once(), 1)
            self.assertEqual(len(mock_srv.received_batch), 1)
            backend.disconnect()
        finally:
            mock_srv.close()

    def test_wda_patch_script_injects_cleanly(self) -> None:
        patch_dir = Path(__file__).resolve().parents[1] / "ios" / "wda_patch"
        sys.path.insert(0, str(patch_dir))
        try:
            import apply_wda_patch

            with tempfile.TemporaryDirectory() as tmp:
                wda_root = Path(tmp) / "WebDriverAgent"
                runner = wda_root / "WebDriverAgentRunner"
                runner.mkdir(parents=True)
                uitests = runner / "UITestingUITests.m"
                uitests.write_text(
                    "#import <XCTest/XCTest.h>\n"
                    "@implementation UITestingUITests\n"
                    "- (void)testRunner {\n"
                    "  FBWebServer *webServer = [[FBWebServer alloc] init];\n"
                    "  [webServer startServing];\n"
                    "}\n"
                    "@end\n",
                    encoding="utf-8",
                )
                apply_wda_patch.patch_wda_source(wda_root, patch_dir)
                # Running a second time must remain idempotent
                apply_wda_patch.patch_wda_source(wda_root, patch_dir)

                patched = uitests.read_text(encoding="utf-8")
                self.assertEqual(patched.count('#import "IKTouchSocketServer.inc.m"'), 1)
                self.assertEqual(
                    patched.count("[IKTouchSocketServer startSharedServerOnPort:8200];"), 1
                )
                self.assertTrue((runner / "IKTouchSocketServer.inc.m").exists())
        finally:
            sys.path.remove(str(patch_dir))

    def test_batch_wasd_hold_duration_direct_rim_and_snap_hold(self) -> None:
        from ikey_desktop.core.socket_touch_backend import encode_batch_packet

        profile = create_free_fire_preset()
        profile.tuning.joy_hold_ms = 340
        profile.tuning.joy_direct_rim = False
        mapper = CoordinateMapper(844.0, 390.0)
        engine = MultiTouchEngine(profile, mapper, backend=None)
        engine.set_play_enabled(True)
        engine.set_mouse_locked(True)

        # Steady WASD hold -> uses full joy_hold_ms and snap_hold=True (flags=1)
        engine.on_key_down("W")
        strokes, _ = engine.build_tick_strokes()
        self.assertEqual(len(strokes), 1)
        self.assertEqual(strokes[0].duration_ms, 340)
        self.assertTrue(strokes[0].snap_hold)
        pkt = encode_batch_packet(strokes)
        self.assertEqual(len(pkt), 24)
        self.assertEqual(pkt[5], 1)  # flags bit 0 = snap_hold

        # Simultaneous mouse aim -> shrinks WASD slice for snappy camera response
        engine.on_mouse_delta(18.0, 0.0)
        strokes_aim, _ = engine.build_tick_strokes()
        self.assertEqual(len(strokes_aim), 2)
        self.assertLessEqual(strokes_aim[0].duration_ms, 90)

        # Direct-rim mode -> start == end on rim, snap_hold=False (flags=0)
        profile.tuning.joy_direct_rim = True
        strokes_rim, _ = engine.build_tick_strokes()
        self.assertEqual(len(strokes_rim), 1)
        self.assertEqual(strokes_rim[0].start_x, strokes_rim[0].end_x)
        self.assertEqual(strokes_rim[0].start_y, strokes_rim[0].end_y)
        self.assertFalse(strokes_rim[0].snap_hold)
        pkt_rim = encode_batch_packet(strokes_rim)
        self.assertEqual(pkt_rim[5], 0)

    def test_win32_vk_key_mapping_covers_wasd_and_controls(self) -> None:
        from ikey_desktop.ui.win32_mouse import key_name_to_vk

        self.assertEqual(key_name_to_vk("W"), 0x57)
        self.assertEqual(key_name_to_vk("A"), 0x41)
        self.assertEqual(key_name_to_vk("S"), 0x53)
        self.assertEqual(key_name_to_vk("D"), 0x44)
        self.assertEqual(key_name_to_vk("Shift"), 0x10)
        self.assertEqual(key_name_to_vk("Space"), 0x20)
        self.assertEqual(key_name_to_vk("LMB"), 0x01)
        self.assertEqual(key_name_to_vk("RMB"), 0x02)
        self.assertEqual(key_name_to_vk("F2"), 0x71)
        self.assertEqual(key_name_to_vk("`"), 0xC0)

    def test_socket_touch_landscape_to_physical_portrait_mapping(self) -> None:
        backend = SocketTouchBackend(host="127.0.0.1", socket_port=8200)
        backend.set_logical_size(844.0, 390.0)

        # Standard Free Fire landscape (Notch on LEFT, ori=3): (x_l, y_l) -> (390 - y_l, x_l)
        backend.set_ui_orientation(3)
        self.assertEqual(backend.to_device_point(422.0, 195.0), (195.0, 422.0))
        self.assertEqual(backend.to_device_point(700.0, 340.0), (50.0, 700.0))
        self.assertEqual(backend.to_device_point(90.0, 140.0), (250.0, 90.0))

        # Flipped landscape (Notch on RIGHT, ori=4): (x_l, y_l) -> (y_l, 844 - x_l)
        backend.set_ui_orientation(4)
        self.assertEqual(backend.to_device_point(422.0, 195.0), (195.0, 422.0))
        self.assertEqual(backend.to_device_point(700.0, 340.0), (340.0, 144.0))

        # Portrait (ori=1): pass-through inside 390x844
        backend.set_logical_size(390.0, 844.0)
        backend.set_ui_orientation(1)
        self.assertEqual(backend.to_device_point(120.0, 600.0), (120.0, 600.0))


if __name__ == "__main__":
    unittest.main()
