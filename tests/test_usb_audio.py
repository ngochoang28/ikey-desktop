"""Unit & loopback integration tests for low-latency USB Stereo PCM audio (IKAU port 9201)."""

from __future__ import annotations

import array
import ctypes
import math
import socket
import struct
import threading
import unittest
from typing import List, Optional, Tuple

from ikey_desktop.core.usb_audio import (
    AudioSink,
    AudioTelemetry,
    UsbAudioStreamReceiver,
    WAVEFORMATEX,
    WAVEHDR,
    apply_pcm_gain,
    compute_stereo_rms,
    pack_ikau_packet,
)


class _FakeAudioSink(AudioSink):
    def __init__(self) -> None:
        self.configured: List[Tuple[int, int, Optional[int]]] = []
        self.chunks: List[bytes] = []
        self.max_buffer_ms: float = 48.0
        self.closed = False

    def configure(self, sample_rate: int, channels: int, device_id: Optional[int] = None) -> None:
        self.configured.append((sample_rate, channels, device_id))

    def set_max_buffer_ms(self, max_ms: float) -> None:
        self.max_buffer_ms = max_ms

    def write(self, pcm_bytes: bytes) -> Tuple[float, bool]:
        self.chunks.append(pcm_bytes)
        return 21.3, False

    def close(self) -> None:
        self.closed = True


class TestUsbAudio(unittest.TestCase):
    def test_win32_wave_struct_abi_sizes(self) -> None:
        # WAVEFORMATEX is strictly 18 bytes on both 32-bit and 64-bit Windows
        self.assertEqual(ctypes.sizeof(WAVEFORMATEX), 18)
        # WAVEHDR is 48 bytes on 64-bit platforms (32 bytes on 32-bit)
        expected_hdr = 48 if ctypes.sizeof(ctypes.c_void_p) == 8 else 32
        self.assertEqual(ctypes.sizeof(WAVEHDR), expected_hdr)

    def test_pcm_gain_scaling_and_saturation_clamp(self) -> None:
        raw = array.array("h", [0, 10000, -10000, 30000, -30000]).tobytes()
        half = array.array("h")
        half.frombytes(apply_pcm_gain(raw, 0.5))
        self.assertEqual(list(half), [0, 5000, -5000, 15000, -15000])

        boost = array.array("h")
        boost.frombytes(apply_pcm_gain(raw, 2.0))
        self.assertEqual(list(boost), [0, 20000, -20000, 32767, -32768])

        muted = apply_pcm_gain(raw, 0.0)
        self.assertEqual(muted, b"\x00" * len(raw))

    def test_stereo_rms_separates_left_and_right_channels(self) -> None:
        # Left channel loud (16000), Right channel silent (0)
        samples = array.array("h", [16000, 0] * 256)
        l_lvl, r_lvl = compute_stereo_rms(samples.tobytes(), channels=2)
        self.assertGreater(l_lvl, 0.5)
        self.assertAlmostEqual(r_lvl, 0.0, places=5)

    def test_ikau_live_tcp_stream_receiver(self) -> None:
        tone = array.array(
            "h",
            [int(12000 * math.sin(2.0 * math.pi * 440.0 * i / 48000.0)) for i in range(512)]
            * 2,
        ).tobytes()
        packets = [
            pack_ikau_packet(44100, 2, tone[:1024]),
            pack_ikau_packet(48000, 2, tone[:1024]),
            pack_ikau_packet(48000, 2, tone[1024:2048]),
        ]

        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.listen(1)

        def _serve() -> None:
            conn, _ = srv.accept()
            try:
                for p in packets:
                    conn.sendall(p)
            finally:
                conn.close()

        t = threading.Thread(target=_serve, daemon=True)
        t.start()

        sink = _FakeAudioSink()
        done = threading.Event()
        orig_write = sink.write

        def _hook_write(data: bytes):
            res = orig_write(data)
            if len(sink.chunks) >= 3:
                done.set()
            return res

        sink.write = _hook_write  # type: ignore[method-assign]
        tels: List[AudioTelemetry] = []
        rx = UsbAudioStreamReceiver(
            host="127.0.0.1",
            port=port,
            sink=sink,
            on_telemetry=tels.append,
            reconnect_delay=0.2,
        )
        try:
            rx.start()
            self.assertTrue(done.wait(timeout=3.0))
            self.assertEqual(len(sink.chunks), 3)
            # Reconfigured cleanly when sample rate changed 44100 -> 48000
            self.assertEqual(sink.configured[0][:2], (44100, 2))
            self.assertEqual(sink.configured[1][:2], (48000, 2))
            self.assertTrue(any(tel.connected and tel.sample_rate in (44100, 48000) for tel in tels))
        finally:
            rx.stop()
            srv.close()


if __name__ == "__main__":
    unittest.main()
