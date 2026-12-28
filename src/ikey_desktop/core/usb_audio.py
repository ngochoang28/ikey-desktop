"""Ultra-low-latency USB PCM audio receiver (IKAU protocol on port 9201) + Win32 waveOut player.

Streams uncompressed 16-bit Little-Endian Stereo PCM directly from iPhone's iKeyStream
ReplayKit Broadcast Extension over USB (`pymobiledevice3 usbmux forward 9201 9201`)
straight to Windows 11 3.5mm headphones using built-in `winmm.dll` (zero extra pip deps!).
"""

from __future__ import annotations

import array
import ctypes
import logging
import math
import platform
import socket
import struct
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Deque, List, Optional, Tuple

logger = logging.getLogger(__name__)

IKAU_MAGIC = b"IKAU"
IKAU_HEADER_SIZE = 12  # >4sIBBH (magic, sample_rate, channels, bits_per_sample, payload_len)

WAVE_MAPPER = 0xFFFFFFFF
WAVE_FORMAT_PCM = 1
WHDR_DONE = 0x00000001
MMSYSERR_NOERROR = 0

_IS_WINDOWS = platform.system() == "Windows"


@dataclass(frozen=True)
class AudioPacket:
    """Single framed IKAU PCM audio chunk."""

    sample_rate: int
    channels: int
    bits_per_sample: int
    pcm_bytes: bytes


@dataclass(frozen=True)
class AudioOutputDevice:
    """Windows multimedia audio output device entry."""

    device_id: int
    name: str


@dataclass(frozen=True)
class AudioTelemetry:
    """Live audio stream status snapshot."""

    connected: bool
    sample_rate: int
    channels: int
    buffer_ms: float
    left_level: float
    right_level: float
    dropped_chunks: int
    total_chunks: int


def pack_ikau_packet(
    sample_rate: int,
    channels: int,
    pcm_bytes: bytes,
    bits_per_sample: int = 16,
) -> bytes:
    """Encode an IKAU binary packet matching TcpStreamServer.swift."""
    hdr = struct.pack(
        ">4sIBBH",
        IKAU_MAGIC,
        int(sample_rate),
        int(channels),
        int(bits_per_sample),
        len(pcm_bytes),
    )
    return hdr + pcm_bytes


def apply_pcm_gain(pcm_bytes: bytes, gain: float) -> bytes:
    """Scale 16-bit signed Little-Endian PCM samples safely with saturation clamping."""
    if not pcm_bytes:
        return pcm_bytes
    if abs(gain - 1.0) < 0.01:
        return pcm_bytes
    if gain <= 0.001:
        return b"\x00" * len(pcm_bytes)

    samples = array.array("h")
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    samples.frombytes(pcm_bytes[:usable])
    if sys.byteorder != "little":
        samples.byteswap()

    g = float(gain)
    for i in range(len(samples)):
        val = int(samples[i] * g)
        if val > 32767:
            val = 32767
        elif val < -32768:
            val = -32768
        samples[i] = val

    if sys.byteorder != "little":
        samples.byteswap()
    return samples.tobytes()


def compute_stereo_rms(pcm_bytes: bytes, channels: int) -> Tuple[float, float]:
    """Compute normalized [0.0..1.0] Left & Right RMS audio levels for UI level meters."""
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable < 2:
        return 0.0, 0.0

    samples = array.array("h")
    samples.frombytes(pcm_bytes[:usable])
    if sys.byteorder != "little":
        samples.byteswap()

    n = len(samples)
    if channels <= 1:
        step = max(1, n // 128)
        acc = 0.0
        cnt = 0
        for i in range(0, n, step):
            v = samples[i] / 32768.0
            acc += v * v
            cnt += 1
        lvl = min(1.0, math.sqrt(acc / max(1, cnt)) * 2.2)
        return lvl, lvl

    frames = n // 2
    step = max(1, frames // 128)
    acc_l = 0.0
    acc_r = 0.0
    cnt = 0
    for f in range(0, frames, step):
        vl = samples[f * 2] / 32768.0
        vr = samples[f * 2 + 1] / 32768.0
        acc_l += vl * vl
        acc_r += vr * vr
        cnt += 1
    l_lvl = min(1.0, math.sqrt(acc_l / max(1, cnt)) * 2.2)
    r_lvl = min(1.0, math.sqrt(acc_r / max(1, cnt)) * 2.2)
    return l_lvl, r_lvl


# ---------------------------------------------------------------------------
# Win32 winmm.dll ABI-exact structures (Windows x64 & x86 safe)
# ---------------------------------------------------------------------------
class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 2
    _fields_ = [
        ("wFormatTag", ctypes.c_uint16),
        ("nChannels", ctypes.c_uint16),
        ("nSamplesPerSec", ctypes.c_uint32),
        ("nAvgBytesPerSec", ctypes.c_uint32),
        ("nBlockAlign", ctypes.c_uint16),
        ("wBitsPerSample", ctypes.c_uint16),
        ("cbSize", ctypes.c_uint16),
    ]


class WAVEHDR(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", ctypes.c_uint32),
        ("dwBytesRecorded", ctypes.c_uint32),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", ctypes.c_uint32),
        ("dwLoops", ctypes.c_uint32),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


class WAVEOUTCAPSW(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("wMid", ctypes.c_uint16),
        ("wPid", ctypes.c_uint16),
        ("vDriverVersion", ctypes.c_uint32),
        ("szPname", ctypes.c_wchar * 32),
        ("dwFormats", ctypes.c_uint32),
        ("wChannels", ctypes.c_uint16),
        ("wReserved1", ctypes.c_uint16),
        ("dwSupport", ctypes.c_uint32),
    ]


def _get_winmm():
    if not _IS_WINDOWS:
        return None
    winmm = ctypes.WinDLL("winmm")
    winmm.waveOutGetNumDevs.argtypes = []
    winmm.waveOutGetNumDevs.restype = ctypes.c_uint32

    winmm.waveOutGetDevCapsW.argtypes = [ctypes.c_size_t, ctypes.POINTER(WAVEOUTCAPSW), ctypes.c_uint32]
    winmm.waveOutGetDevCapsW.restype = ctypes.c_uint32

    winmm.waveOutOpen.argtypes = [
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_uint32,
        ctypes.POINTER(WAVEFORMATEX),
        ctypes.c_size_t,
        ctypes.c_size_t,
        ctypes.c_uint32,
    ]
    winmm.waveOutOpen.restype = ctypes.c_uint32

    winmm.waveOutPrepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR), ctypes.c_uint32]
    winmm.waveOutPrepareHeader.restype = ctypes.c_uint32

    winmm.waveOutWrite.argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR), ctypes.c_uint32]
    winmm.waveOutWrite.restype = ctypes.c_uint32

    winmm.waveOutUnprepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR), ctypes.c_uint32]
    winmm.waveOutUnprepareHeader.restype = ctypes.c_uint32

    winmm.waveOutReset.argtypes = [ctypes.c_void_p]
    winmm.waveOutReset.restype = ctypes.c_uint32

    winmm.waveOutClose.argtypes = [ctypes.c_void_p]
    winmm.waveOutClose.restype = ctypes.c_uint32
    return winmm


def list_windows_audio_devices() -> List[AudioOutputDevice]:
    """Enumerate Windows audio output devices (default mapper first)."""
    devices = [AudioOutputDevice(WAVE_MAPPER, "Mặc định Windows (Tai nghe đang cắm)")]
    winmm = _get_winmm()
    if winmm is None:
        return devices
    try:
        count = int(winmm.waveOutGetNumDevs())
        for idx in range(count):
            caps = WAVEOUTCAPSW()
            if winmm.waveOutGetDevCapsW(idx, ctypes.byref(caps), ctypes.sizeof(caps)) == MMSYSERR_NOERROR:
                name = str(caps.szPname).strip() or f"Audio Device #{idx}"
                devices.append(AudioOutputDevice(idx, name))
    except Exception as exc:
        logger.warning("Không liệt kê được thiết bị âm thanh Windows: %s", exc)
    return devices


class AudioSink:
    """Abstract PCM audio output sink (Win32WaveOutPlayer on Windows, mock in tests)."""

    def configure(self, sample_rate: int, channels: int, device_id: Optional[int] = None) -> None:
        raise NotImplementedError

    def set_max_buffer_ms(self, max_ms: float) -> None:
        raise NotImplementedError

    def write(self, pcm_bytes: bytes) -> Tuple[float, bool]:
        """Queue PCM bytes; returns (estimated_queued_ms, dropped_due_to_overflow)."""
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


class Win32WaveOutPlayer(AudioSink):
    """Low-latency streaming Int16 LE PCM player using built-in Windows winmm.dll."""

    def __init__(self, device_id: int = WAVE_MAPPER, max_buffer_ms: float = 45.0) -> None:
        self._lock = threading.Lock()
        self._winmm = _get_winmm()
        self._hwo: Optional[ctypes.c_void_p] = None
        self._device_id: int = int(device_id)
        self._sample_rate: int = 0
        self._channels: int = 0
        self._max_buffer_ms: float = max(18.0, float(max_buffer_ms))
        self._in_flight: Deque[Tuple[WAVEHDR, ctypes.Array, float]] = deque()
        self._queued_ms: float = 0.0

    def set_max_buffer_ms(self, max_ms: float) -> None:
        with self._lock:
            self._max_buffer_ms = max(18.0, min(250.0, float(max_ms)))

    def configure(self, sample_rate: int, channels: int, device_id: Optional[int] = None) -> None:
        with self._lock:
            target_dev = self._device_id if device_id is None else int(device_id)
            if (
                self._hwo is not None
                and self._sample_rate == sample_rate
                and self._channels == channels
                and self._device_id == target_dev
            ):
                return
            self._close_locked()
            self._device_id = target_dev
            self._sample_rate = int(sample_rate)
            self._channels = max(1, min(2, int(channels)))
            if self._winmm is None:
                return

            block_align = self._channels * 2
            wfx = WAVEFORMATEX(
                wFormatTag=WAVE_FORMAT_PCM,
                nChannels=self._channels,
                nSamplesPerSec=self._sample_rate,
                nAvgBytesPerSec=self._sample_rate * block_align,
                nBlockAlign=block_align,
                wBitsPerSample=16,
                cbSize=0,
            )
            handle = ctypes.c_void_p()
            res = self._winmm.waveOutOpen(
                ctypes.byref(handle),
                ctypes.c_uint32(self._device_id),
                ctypes.byref(wfx),
                0,
                0,
                0,
            )
            if res != MMSYSERR_NOERROR:
                raise RuntimeError(f"waveOutOpen thất bại (mã lỗi {res}) trên thiết bị {self._device_id}")
            self._hwo = handle

    def _reclaim_done_locked(self) -> None:
        if self._hwo is None or self._winmm is None:
            return
        while self._in_flight:
            hdr, _buf, dur_ms = self._in_flight[0]
            if (hdr.dwFlags & WHDR_DONE) == 0:
                break
            self._winmm.waveOutUnprepareHeader(
                self._hwo, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR)
            )
            self._in_flight.popleft()
            self._queued_ms = max(0.0, self._queued_ms - dur_ms)

    def write(self, pcm_bytes: bytes) -> Tuple[float, bool]:
        with self._lock:
            if not pcm_bytes or self._sample_rate <= 0 or self._channels <= 0:
                return 0.0, False
            chunk_ms = (len(pcm_bytes) / float(self._sample_rate * self._channels * 2)) * 1000.0
            if self._winmm is None or self._hwo is None:
                return chunk_ms, False

            self._reclaim_done_locked()

            # Anti-drift latency cap: drop stale excess packet if audio backlog exceeds target ceiling
            if self._queued_ms >= self._max_buffer_ms and len(self._in_flight) >= 2:
                return self._queued_ms, True

            buf = ctypes.create_string_buffer(pcm_bytes, len(pcm_bytes))
            hdr = WAVEHDR()
            hdr.lpData = ctypes.addressof(buf)
            hdr.dwBufferLength = len(pcm_bytes)
            hdr.dwFlags = 0

            res = self._winmm.waveOutPrepareHeader(
                self._hwo, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR)
            )
            if res != MMSYSERR_NOERROR:
                return self._queued_ms, True

            res = self._winmm.waveOutWrite(
                self._hwo, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR)
            )
            if res != MMSYSERR_NOERROR:
                self._winmm.waveOutUnprepareHeader(
                    self._hwo, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR)
                )
                return self._queued_ms, True

            self._in_flight.append((hdr, buf, chunk_ms))
            self._queued_ms += chunk_ms
            return self._queued_ms, False

    def _close_locked(self) -> None:
        if self._hwo is not None and self._winmm is not None:
            try:
                self._winmm.waveOutReset(self._hwo)
                while self._in_flight:
                    hdr, _buf, _dur = self._in_flight.popleft()
                    self._winmm.waveOutUnprepareHeader(
                        self._hwo, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR)
                    )
                self._winmm.waveOutClose(self._hwo)
            except Exception:
                pass
        self._hwo = None
        self._in_flight.clear()
        self._queued_ms = 0.0

    def close(self) -> None:
        with self._lock:
            self._close_locked()


def _recv_exact(sock: socket.socket, n: int, stop_event: threading.Event) -> Optional[bytes]:
    buf = bytearray()
    while len(buf) < n:
        if stop_event.is_set():
            return None
        try:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        except socket.timeout:
            continue
        except OSError:
            return None
    return bytes(buf)


class UsbAudioStreamReceiver:
    """Background TCP receiver for IKAU PCM stereo audio over USB port 9201."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 9201,
        sink: Optional[AudioSink] = None,
        on_telemetry: Optional[Callable[[AudioTelemetry], None]] = None,
        on_status: Optional[Callable[[bool, str], None]] = None,
        reconnect_delay: float = 0.8,
    ) -> None:
        self.host = host
        self.port = int(port)
        self._sink: AudioSink = sink if sink is not None else Win32WaveOutPlayer()
        self._on_telemetry = on_telemetry
        self._on_status = on_status
        self.reconnect_delay = reconnect_delay

        self._gain: float = 1.0
        self._device_id: int = WAVE_MAPPER
        self._device_dirty: bool = False
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def set_gain(self, gain: float) -> None:
        with self._lock:
            self._gain = max(0.0, min(2.0, float(gain)))

    def set_max_buffer_ms(self, max_ms: float) -> None:
        self._sink.set_max_buffer_ms(max_ms)

    def set_output_device(self, device_id: int) -> None:
        with self._lock:
            self._device_id = int(device_id)
            self._device_dirty = True

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop, daemon=True, name="usb-audio-9201"
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        self._sink.close()

    def _emit_status(self, connected: bool, msg: str) -> None:
        if self._on_status:
            try:
                self._on_status(connected, msg)
            except Exception:
                pass

    def _emit_telemetry(self, tel: AudioTelemetry) -> None:
        if self._on_telemetry:
            try:
                self._on_telemetry(tel)
            except Exception:
                pass

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            sock: Optional[socket.socket] = None
            got_audio = False
            try:
                sock = socket.create_connection((self.host, self.port), timeout=1.5)
                sock.settimeout(0.6)
                try:
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass

                cur_sr = 0
                cur_ch = 0
                dropped = 0
                total = 0
                last_tel_ts = 0.0

                while not self._stop_event.is_set():
                    hdr = _recv_exact(sock, IKAU_HEADER_SIZE, self._stop_event)
                    if hdr is None:
                        break
                    magic, sr, ch, bits, payload_len = struct.unpack(">4sIBBH", hdr)
                    if magic != IKAU_MAGIC or payload_len == 0 or payload_len > 65535:
                        break
                    payload = _recv_exact(sock, payload_len, self._stop_event)
                    if payload is None:
                        break

                    if not got_audio:
                        got_audio = True
                        ch_label = "Stereo" if ch >= 2 else "Mono"
                        self._emit_status(
                            True,
                            f"Đang phát âm thanh USB ({sr} Hz · {ch_label} · {bits}-bit PCM)",
                        )

                    with self._lock:
                        gain = self._gain
                        dev_id = self._device_id
                        dev_dirty = self._device_dirty
                        self._device_dirty = False

                    if sr != cur_sr or ch != cur_ch or dev_dirty:
                        self._sink.configure(sr, ch, device_id=dev_id)
                        cur_sr, cur_ch = sr, ch

                    processed = apply_pcm_gain(payload, gain)
                    buf_ms, was_dropped = self._sink.write(processed)
                    total += 1
                    if was_dropped:
                        dropped += 1

                    now = time.monotonic()
                    if now - last_tel_ts >= 0.05:  # 20 Hz smooth UI meter updates
                        last_tel_ts = now
                        l_lvl, r_lvl = compute_stereo_rms(processed, ch)
                        self._emit_telemetry(
                            AudioTelemetry(
                                connected=True,
                                sample_rate=sr,
                                channels=ch,
                                buffer_ms=buf_ms,
                                left_level=l_lvl,
                                right_level=r_lvl,
                                dropped_chunks=dropped,
                                total_chunks=total,
                            )
                        )
            except Exception as exc:
                if got_audio:
                    self._emit_status(False, f"Mất luồng âm thanh ({exc}), đang kết nối lại…")
            finally:
                if sock is not None:
                    try:
                        sock.close()
                    except Exception:
                        pass
                self._sink.close()
                if got_audio:
                    self._emit_status(False, "iKeyStream đã dừng phát âm thanh — đang chờ phát sóng lại…")
                    self._emit_telemetry(AudioTelemetry(False, 0, 0, 0.0, 0.0, 0.0, 0, 0))

            if not self._stop_event.is_set():
                self._stop_event.wait(self.reconnect_delay)
