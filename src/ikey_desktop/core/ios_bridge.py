"""iOS 17–26 USB device management, RemoteXPC tunnel, DDI mount, WDA launch, and USB port forwarding.

Designed around ``pymobiledevice3`` for Windows 11 + iPhone (iOS 26.5.2) with zero
driver conflicts against 3uTools / iTunes Apple Mobile Device Support.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import platform
import re
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

import requests

logger = logging.getLogger(__name__)

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def strip_ansi(text: str) -> str:
    """Remove ANSI color/styling escape sequences from CLI output."""
    return _ANSI_ESCAPE_RE.sub("", text)


def _clean_env() -> Dict[str, str]:
    env = os.environ.copy()
    env["NO_COLOR"] = "1"
    env["TERM"] = "dumb"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


@dataclass
class IosDeviceInfo:
    """Metadata for a USB-connected iOS device."""

    udid: str
    name: str = "iPhone"
    product_type: str = ""
    product_version: str = ""
    connection_type: str = "USB"

    @property
    def display_label(self) -> str:
        parts = [self.name]
        if self.product_version:
            parts.append(f"iOS {self.product_version}")
        short_udid = self.udid[:10] + "…" if len(self.udid) > 12 else self.udid
        parts.append(short_udid)
        return " · ".join(parts)


@dataclass
class BridgeStatus:
    """Snapshot of managed background USB services."""

    is_admin: bool = False
    tunneld_running: bool = False
    tunnel_active_for_device: bool = False
    ddi_mounted: bool = False
    wda_running: bool = False
    wda_bundle_id: str = ""
    forward_wda_port: int = 8100
    forward_touch_port: int = 8200
    forward_mjpeg_port: int = 9100
    forward_h264_port: int = 9200
    device: Optional[IosDeviceInfo] = None


def is_windows_admin() -> bool:
    """Return True if running with elevated Administrator privileges on Windows (or root on POSIX)."""
    if platform.system() == "Windows":
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    if hasattr(os, "geteuid"):
        return os.geteuid() == 0
    return False


def resolve_pymobiledevice3_cmd() -> List[str]:
    """Return the safest command prefix to invoke pymobiledevice3 on this host."""
    if getattr(sys, "frozen", False):
        # Self-dispatch through frozen PyInstaller executable so bundled pymobiledevice3 works standalone
        return [sys.executable, "--run-pmd3"]
    return [sys.executable, "-m", "pymobiledevice3"]


def _subprocess_creationflags() -> int:
    """Prevent flashing console windows on Windows 11 when spawning background tools."""
    if platform.system() == "Windows":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return 0


def parse_usbmux_list_output(raw_text: str) -> List[IosDeviceInfo]:
    """Parse JSON output from `pymobiledevice3 usbmux list` (tolerant of ANSI color codes)."""
    raw_text = strip_ansi(raw_text).strip()
    if not raw_text:
        return []
    # Sometimes pymobiledevice3 prints warnings before the JSON array.
    start = raw_text.find("[")
    end = raw_text.rfind("]")
    if start == -1 or end == -1 or end < start:
        return []
    try:
        items = json.loads(raw_text[start : end + 1])
    except json.JSONDecodeError:
        return []

    devices: List[IosDeviceInfo] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        udid = str(item.get("UniqueDeviceID") or item.get("Identifier") or "").strip()
        if not udid:
            continue
        devices.append(
            IosDeviceInfo(
                udid=udid,
                name=str(item.get("DeviceName") or "iPhone"),
                product_type=str(item.get("ProductType") or ""),
                product_version=str(item.get("ProductVersion") or ""),
                connection_type=str(item.get("ConnectionType") or "USB"),
            )
        )
    return devices


def parse_wda_bundle_ids(raw_text: str) -> List[str]:
    """Extract likely WebDriverAgent / XCTest runner bundle IDs from `pymobiledevice3 apps list`."""
    raw_text = strip_ansi(raw_text).strip()
    if not raw_text:
        return []
    start = raw_text.find("{")
    end = raw_text.rfind("}")
    candidates: List[str] = []
    if start != -1 and end > start:
        try:
            data = json.loads(raw_text[start : end + 1])
            if isinstance(data, dict):
                for bundle_id in data.keys():
                    lowered = str(bundle_id).lower()
                    if (
                        "webdriveragent" in lowered
                        or "xctrunner" in lowered
                        or "wda" in lowered
                    ):
                        candidates.append(str(bundle_id))
        except json.JSONDecodeError:
            pass

    # Prefer exact WebDriverAgentRunner bundles first (including Sideloadly Free Apple ID suffixes).
    candidates.sort(
        key=lambda b: (
            0 if "webdriveragentrunner" in b.lower() else 1,
            0 if "xctrunner" in b.lower() else 1,
            len(b),
        )
    )
    return candidates


def is_port_open(host: str, port: int, timeout: float = 0.35) -> bool:
    """Quick TCP connectivity probe."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def build_xcuitest_command(
    base_cmd: List[str],
    bundle_id: str,
    udid: Optional[str] = None,
    use_tunnel: bool = True,
    rsd_host: Optional[str] = None,
    rsd_port: Optional[int] = None,
) -> List[str]:
    """Build the pymobiledevice3 command to start WebDriverAgent XCTest on iOS 17–26."""
    cmd = list(base_cmd) + ["developer", "dvt", "xcuitest"]
    if rsd_host and rsd_port:
        cmd.extend(["--rsd", rsd_host, str(rsd_port)])
    elif use_tunnel and udid:
        cmd.extend(["--tunnel", udid])
    elif udid:
        cmd.extend(["--udid", udid])
    cmd.append(bundle_id)
    return cmd


class IosDeviceManager:
    """Orchestrates pymobiledevice3 background services for iOS 17–26.5.2 over USB."""

    TUNNELD_PORT = 49151

    def __init__(
        self,
        log_callback: Optional[Callable[[str], None]] = None,
        wda_port: int = 8100,
        touch_port: int = 8200,
        mjpeg_port: int = 9100,
        h264_port: int = 9200,
        base_cmd: Optional[List[str]] = None,
    ) -> None:
        self._log_cb = log_callback
        self.wda_port = wda_port
        self.touch_port = touch_port
        self.mjpeg_port = mjpeg_port
        self.h264_port = h264_port
        self.base_cmd = base_cmd or resolve_pymobiledevice3_cmd()
        self.status = BridgeStatus(
            is_admin=is_windows_admin(),
            forward_wda_port=wda_port,
            forward_touch_port=touch_port,
            forward_mjpeg_port=mjpeg_port,
            forward_h264_port=h264_port,
        )
        self._procs: dict[str, subprocess.Popen] = {}
        self._help_cache: dict[Tuple[str, ...], str] = {}
        self._lock = threading.Lock()

    def _log(self, msg: str) -> None:
        logger.info(msg)
        if self._log_cb:
            try:
                self._log_cb(msg)
            except Exception:
                pass

    def _run_short(self, args: List[str], timeout: float = 15.0) -> Tuple[int, str, str]:
        cmd = self.base_cmd + args
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_clean_env(),
                timeout=timeout,
                creationflags=_subprocess_creationflags(),
            )
            return proc.returncode, proc.stdout, proc.stderr
        except FileNotFoundError as exc:
            return 127, "", f"Không tìm thấy pymobiledevice3: {exc}"
        except subprocess.TimeoutExpired:
            return 124, "", f"Hết thời gian chờ lệnh: {' '.join(args)}"
        except Exception as exc:
            return 1, "", str(exc)

    def _get_subcommand_help(self, subcmd: Tuple[str, ...]) -> str:
        if subcmd not in self._help_cache:
            _rc, out, err = self._run_short(list(subcmd) + ["--help"], timeout=8.0)
            self._help_cache[subcmd] = strip_ansi((out or "") + "\n" + (err or ""))
        return self._help_cache[subcmd]

    def _device_selector_args(self, subcmd: Tuple[str, ...], udid: str) -> List[str]:
        """Auto-pick --serial vs --udid according to the installed pymobiledevice3 version."""
        help_text = self._get_subcommand_help(subcmd)
        if "--serial" in help_text:
            return ["--serial", udid]
        if "--udid" in help_text:
            return ["--udid", udid]
        return []

    def _spawn_managed(self, name: str, cmd: List[str]) -> subprocess.Popen:
        self._stop_proc(name)
        self._log(f"[USB] Chạy {name}: {' '.join(cmd)}")
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_clean_env(),
            bufsize=1,
            creationflags=_subprocess_creationflags(),
        )
        with self._lock:
            self._procs[name] = proc

        def _pump_output() -> None:
            if not proc.stdout:
                return
            for line in proc.stdout:
                line = line.strip()
                if line:
                    self._log(f"[{name}] {line}")

        t = threading.Thread(target=_pump_output, daemon=True, name=f"log-{name}")
        t.start()
        return proc

    def _stop_proc(self, name: str) -> None:
        with self._lock:
            proc = self._procs.pop(name, None)
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def stop_all(self) -> None:
        """Cleanly terminate all spawned forwards, xcuitest, and tunneld processes."""
        for name in (
            "xcuitest",
            "forward_wda",
            "forward_touch",
            "forward_mjpeg",
            "forward_h264",
            "tunneld",
        ):
            self._stop_proc(name)
        self.status.wda_running = False
        self.status.tunneld_running = False
        self.status.tunnel_active_for_device = False

    def list_usb_devices(self) -> List[IosDeviceInfo]:
        """Return USB-connected iPhones via `pymobiledevice3 usbmux list`."""
        rc, out, err = self._run_short(["usbmux", "list"], timeout=10.0)
        if rc != 0:
            self._log(f"[USB] Lỗi quét thiết bị: {strip_ansi(err or out).strip()}")
            return []
        devices = parse_usbmux_list_output(out)
        # Prefer USB entries over Network entries
        usb_only = [d for d in devices if d.connection_type.upper() == "USB"]
        return usb_only or devices

    def detect_wda_bundles(self, udid: str) -> List[str]:
        """Inspect installed apps on device to auto-find Sideloadly-signed WDA runner."""
        sel = self._device_selector_args(("apps", "list"), udid)
        rc, out, err = self._run_short(["apps", "list"] + sel, timeout=15.0)
        if rc != 0:
            self._log(f"[USB] Không đọc được danh sách app: {strip_ansi(err or out).strip()}")
            return []
        bundles = parse_wda_bundle_ids(out)
        if bundles:
            self._log(f"[USB] Tìm thấy WDA Bundle ID: {', '.join(bundles)}")
        return bundles

    def query_tunneld(self) -> Optional[dict]:
        """Query local pymobiledevice3 tunneld HTTP API on port 49151."""
        try:
            resp = requests.get(f"http://127.0.0.1:{self.TUNNELD_PORT}/", timeout=1.0)
            if resp.ok:
                data = resp.json()
                return data if isinstance(data, dict) else {}
        except Exception:
            return None
        return None

    def get_rsd_endpoint(self, udid: str) -> Optional[Tuple[str, int]]:
        """Extract (rsd_address, rsd_port) for a UDID from active tunneld response if available."""
        info = self.query_tunneld()
        if not info:
            return None
        entries = info.get(udid)
        if isinstance(entries, list) and entries:
            first = entries[0]
            addr = first.get("tunnel-address")
            port = first.get("tunnel-port")
            if addr and port:
                return str(addr), int(port)
        elif isinstance(entries, dict):
            addr = entries.get("tunnel-address")
            port = entries.get("tunnel-port")
            if addr and port:
                return str(addr), int(port)
        return None

    def ensure_tunneld(self, udid: str, wait_timeout: float = 12.0) -> bool:
        """Ensure pymobiledevice3 remote tunneld is running and has an active tunnel for udid."""
        if self.get_rsd_endpoint(udid):
            self.status.tunneld_running = True
            self.status.tunnel_active_for_device = True
            self._log("[Tunnel] Đã có RemoteXPC tunnel sẵn sàng trên cổng 49151.")
            return True

        if not self.query_tunneld():
            if not is_windows_admin():
                self._log(
                    "[Cảnh báo] Đang KHÔNG chạy với quyền Administrator! "
                    "Trên Windows 11 + iOS 26.5.2, cần chạy bằng quyền Admin (run_windows.bat) "
                    "để mở RemoteXPC tunnel."
                )
            self._spawn_managed("tunneld", self.base_cmd + ["remote", "tunneld"])

        deadline = time.monotonic() + wait_timeout
        while time.monotonic() < deadline:
            data = self.query_tunneld()
            if data is not None:
                self.status.tunneld_running = True
                if self.get_rsd_endpoint(udid):
                    self.status.tunnel_active_for_device = True
                    self._log(f"[Tunnel] RemoteXPC tunnel đã kết nối cho {udid[:10]}…")
                    return True
            time.sleep(0.6)

        self._log(
            "[Tunnel] Chưa thấy tunnel cho iPhone sau thời gian chờ. "
            "Kiểm tra: đã chạy Admin chưa, đã bấm 'Tin cậy máy tính này' trên iPhone chưa."
        )
        return False

    def mount_developer_image(self, udid: str) -> bool:
        """Auto-mount Developer Disk Image / Personalized Cryptex (required for iOS 17–26)."""
        self._log("[DDI] Đang kiểm tra / nạp Developer Disk Image cho iOS…")
        sel = self._device_selector_args(("mounter", "auto-mount"), udid)
        rc, out, err = self._run_short(["mounter", "auto-mount"] + sel, timeout=40.0)
        combined = strip_ansi((out + "\n" + err)).strip()
        if rc == 0 or "already mounted" in combined.lower():
            self.status.ddi_mounted = True
            self._log("[DDI] Developer Disk Image đã sẵn sàng.")
            return True
        self._log(f"[DDI] Cảnh báo auto-mount (mã {rc}): {combined[:300]}")
        return False

    def start_port_forwards(self, udid: str) -> None:
        """Forward USB ports: 8100 (WDA), 8200 (Fast Touch Socket), 9100 (MJPEG), 9200 (H.264 60FPS)."""
        sel = self._device_selector_args(("usbmux", "forward"), udid)
        port_specs = [
            ("forward_wda", self.wda_port),
            ("forward_touch", self.touch_port),
            ("forward_mjpeg", self.mjpeg_port),
            ("forward_h264", self.h264_port),
        ]
        for proc_name, port in port_specs:
            if not is_port_open("127.0.0.1", port):
                self._spawn_managed(
                    proc_name,
                    self.base_cmd + ["usbmux", "forward"] + sel + [str(port), str(port)],
                )

    def launch_wda(self, udid: str, bundle_id: str, wait_timeout: float = 20.0) -> bool:
        """Launch WebDriverAgent XCTest runner over the iOS 26 RemoteXPC tunnel and wait for HTTP 8100."""
        self.status.wda_bundle_id = bundle_id
        rsd = self.get_rsd_endpoint(udid)
        if rsd:
            cmd = build_xcuitest_command(
                self.base_cmd, bundle_id, udid=udid, rsd_host=rsd[0], rsd_port=rsd[1]
            )
        else:
            cmd = build_xcuitest_command(self.base_cmd, bundle_id, udid=udid, use_tunnel=True)

        self._spawn_managed("xcuitest", cmd)
        self.start_port_forwards(udid)

        deadline = time.monotonic() + wait_timeout
        while time.monotonic() < deadline:
            try:
                resp = requests.get(f"http://127.0.0.1:{self.wda_port}/status", timeout=1.0)
                if resp.ok:
                    self.status.wda_running = True
                    self._log(f"[WDA] WebDriverAgent đã phản hồi trên cổng {self.wda_port}!")
                    return True
            except Exception:
                pass
            # If xcuitest exited early, abort wait immediately so user sees the error
            with self._lock:
                proc = self._procs.get("xcuitest")
            if proc is not None and proc.poll() is not None:
                self._log(
                    f"[WDA] Tiến trình xcuitest dừng sớm (exit code {proc.returncode}). "
                    "Hãy kiểm tra: đã Tin cậy chứng chỉ Sideloadly trên iPhone chưa, "
                    "hoặc Bundle ID có đúng không."
                )
                return False
            time.sleep(0.5)

        self._log("[WDA] Quá thời gian chờ WDA phản hồi cổng 8100.")
        return False

    def full_auto_connect(
        self,
        device: IosDeviceInfo,
        bundle_id: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """Execute full iOS 26.5.2 USB connect sequence: DDI -> Tunnel -> WDA -> Port Forward."""
        self.status.device = device
        self._log(f"=== Bắt đầu kết nối {device.display_label} ===")

        # 1. Mount DDI
        self.mount_developer_image(device.udid)

        # 2. RemoteXPC tunnel (required on iOS 17–26)
        tunnel_ok = self.ensure_tunneld(device.udid)
        if not tunnel_ok:
            self._log("[USB] Tiếp tục thử khởi chạy WDA dù tunnel chưa phản hồi rõ…")

        # 3. Auto-detect Sideloadly bundle ID if not provided
        chosen_bundle = (bundle_id or "").strip()
        if not chosen_bundle:
            found = self.detect_wda_bundles(device.udid)
            if not found:
                return (
                    False,
                    "Không tìm thấy app WebDriverAgent trên iPhone. "
                    "Hãy cài file WebDriverAgentRunner-iOS.ipa bằng Sideloadly trước, "
                    "hoặc nhập thủ công Bundle ID.",
                )
            chosen_bundle = found[0]

        # 4. Launch WDA + USB port forwards 8100 & 9100
        if not self.launch_wda(device.udid, chosen_bundle):
            return (
                False,
                f"Không khởi chạy được WDA ({chosen_bundle}). Xem chi tiết trong khung Nhật ký.",
            )

        return True, f"Kết nối thành công ({chosen_bundle})"
