"""Standalone ultra-low-latency USB Audio Receiver app (iPhone iKeyStream -> Windows 3.5mm Headphones).

Needs ZERO Windows Admin privileges, ZERO WebDriverAgent, ZERO Developer Disk Image — only:
1. iKeyStream installed on iPhone (1 app via Sideloadly)
2. Lightning-USB cable plugged into Windows 11 laptop
3. `pymobiledevice3 usbmux forward 9201 9201`
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import threading
import traceback
from pathlib import Path
from typing import List, Optional

from . import __version__
from .core.ios_bridge import IosDeviceInfo, IosDeviceManager
from .core.usb_audio import (
    AudioTelemetry,
    UsbAudioStreamReceiver,
    WAVE_MAPPER,
    list_windows_audio_devices,
)


def _start_usbmux_audio_forward(
    manager: IosDeviceManager, udid: str, port: int = 9201
) -> subprocess.Popen:
    """Launch `pymobiledevice3 usbmux forward <port> <port>` for the given iPhone UDID."""
    dev_args = manager._device_selector_args(udid)
    cmd = manager._pmd3_cmd("usbmux", "forward", *dev_args, str(port), str(port))
    kwargs = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "text": True, "errors": "replace"}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    env = dict(os.environ)
    env["NO_COLOR"] = "1"
    return subprocess.Popen(cmd, env=env, **kwargs)


def _run_cli(port: int, buffer_ms: float, volume_pct: int) -> int:
    manager = IosDeviceManager(log_callback=print)
    print(f"=== iKeyAudio USB v{__version__} (CLI mode · port {port}) ===")
    devices = manager.list_usb_devices()
    if not devices:
        print("[Lỗi] Không tìm thấy iPhone qua USB. Hãy cắm cáp Lightning và bấm 'Tin cậy'.")
        return 1
    dev = devices[0]
    print(f"[USB] Phát hiện: {dev.display_label}")
    fwd = _start_usbmux_audio_forward(manager, dev.udid, port=port)
    receiver = UsbAudioStreamReceiver(
        host="127.0.0.1",
        port=port,
        on_status=lambda _ok, msg: print(f"[Audio] {msg}"),
    )
    receiver.set_max_buffer_ms(buffer_ms)
    receiver.set_gain(volume_pct / 100.0)
    receiver.start()
    print("[Sẵn sàng] Hãy mở app iKeyStream trên iPhone -> bấm nút tròn xanh -> Bắt đầu phát sóng.")
    print("Nhấn Ctrl+C để dừng.")
    try:
        while True:
            fwd.wait(timeout=1.0)
            if fwd.poll() is not None:
                print("[USB] Tiến trình chuyển tiếp cổng 9201 đã dừng.")
                break
    except KeyboardInterrupt:
        pass
    finally:
        receiver.stop()
        try:
            fwd.terminate()
        except Exception:
            pass
    return 0


def _run_gui(port: int) -> int:
    from PySide6.QtCore import Qt, QTimer, Signal
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import (
        QApplication,
        QComboBox,
        QFormLayout,
        QGroupBox,
        QHBoxLayout,
        QLabel,
        QMainWindow,
        QPlainTextEdit,
        QProgressBar,
        QPushButton,
        QSlider,
        QVBoxLayout,
        QWidget,
    )
    from .ui.theme import DARK_STYLESHEET

    class AudioReceiverWindow(QMainWindow):
        _logSig = Signal(str)
        _statusSig = Signal(bool, str)
        _telSig = Signal(object)
        _devSig = Signal(list)

        def __init__(self) -> None:
            super().__init__()
            self.setWindowTitle(f"iKeyAudio v{__version__} — Truyền âm thanh iPhone qua USB (~20 ms)")
            self.resize(560, 490)
            self.setStyleSheet(DARK_STYLESHEET)

            self._port = port
            self._manager = IosDeviceManager(log_callback=self._logSig.emit)
            self._devices: List[IosDeviceInfo] = []
            self._fwd_proc: Optional[subprocess.Popen] = None
            self._running = False
            self._receiver = UsbAudioStreamReceiver(
                host="127.0.0.1",
                port=port,
                on_telemetry=lambda t: self._telSig.emit(t),
                on_status=lambda ok, msg: self._statusSig.emit(ok, msg),
            )

            self._logSig.connect(self._append_log)
            self._statusSig.connect(self._on_audio_status)
            self._telSig.connect(self._on_telemetry)
            self._devSig.connect(self._on_devices_scanned)

            self._build_ui()
            QTimer.singleShot(200, self._scan_usb)

        def _build_ui(self) -> None:
            root_w = QWidget()
            self.setCentralWidget(root_w)
            lay = QVBoxLayout(root_w)
            lay.setContentsMargins(14, 12, 14, 12)
            lay.setSpacing(10)

            title = QLabel("iKeyAudio USB — Nghe âm thanh iPhone trên tai nghe Laptop")
            title.setFont(QFont("Segoe UI", 13, QFont.Weight.Bold))
            lay.addWidget(title)

            sub = QLabel(
                "Chỉ truyền âm thanh Stereo PCM 44.1/48 kHz qua cáp Lightning (KHÔNG mã hóa video, "
                "KHÔNG cần quyền Admin, máy cực mát!)."
            )
            sub.setWordWrap(True)
            sub.setStyleSheet("color: #94a3b8;")
            lay.addWidget(sub)

            # Device & Connect row
            dev_box = QGroupBox("1. Kết nối USB iPhone")
            dlay = QHBoxLayout(dev_box)
            self._dev_combo = QComboBox()
            self._scan_btn = QPushButton("Quét USB")
            self._scan_btn.clicked.connect(self._scan_usb)
            self._toggle_btn = QPushButton("Bắt đầu nghe âm thanh")
            self._toggle_btn.setObjectName("PrimaryBtn")
            self._toggle_btn.clicked.connect(self._toggle_audio)
            dlay.addWidget(self._dev_combo, 1)
            dlay.addWidget(self._scan_btn)
            dlay.addWidget(self._toggle_btn)
            lay.addWidget(dev_box)

            # Audio settings box
            cfg_box = QGroupBox("2. Tai nghe đầu ra & Độ trễ")
            cform = QFormLayout(cfg_box)

            self._out_combo = QComboBox()
            for dev in list_windows_audio_devices():
                self._out_combo.addItem(dev.name, dev.device_id)
            self._out_combo.currentIndexChanged.connect(self._on_output_changed)

            self._buf_combo = QComboBox()
            self._buf_combo.addItem("Siêu thấp (~25 ms — Bắn Free Fire)", 32.0)
            self._buf_combo.addItem("Cân bằng (~45 ms — Khuyên dùng)", 48.0)
            self._buf_combo.addItem("Êm không rè (~75 ms — Nếu thấy lạo xạo)", 80.0)
            self._buf_combo.setCurrentIndex(1)
            self._buf_combo.currentIndexChanged.connect(self._on_buffer_changed)

            vol_row = QHBoxLayout()
            self._vol_slider = QSlider(Qt.Orientation.Horizontal)
            self._vol_slider.setRange(0, 200)
            self._vol_slider.setValue(100)
            self._vol_lbl = QLabel("100%")
            self._vol_lbl.setFixedWidth(44)
            self._vol_slider.valueChanged.connect(self._on_volume_changed)
            vol_row.addWidget(self._vol_slider, 1)
            vol_row.addWidget(self._vol_lbl)

            cform.addRow("Thiết bị phát:", self._out_combo)
            cform.addRow("Chế độ độ trễ:", self._buf_combo)
            cform.addRow("Âm lượng:", vol_row)
            lay.addWidget(cfg_box)

            # Live stereo meter box
            meter_box = QGroupBox("3. Tín hiệu âm thanh trực tiếp (Trái / Phải)")
            mlay = QVBoxLayout(meter_box)
            self._state_lbl = QLabel("Trạng thái: Chưa chạy — bấm [Bắt đầu nghe âm thanh]")
            self._state_lbl.setStyleSheet("font-weight: bold; color: #38bdf8;")
            mlay.addWidget(self._state_lbl)

            lrow = QHBoxLayout()
            lrow.addWidget(QLabel("Trái (L):"))
            self._bar_l = QProgressBar()
            self._bar_l.setRange(0, 100)
            self._bar_l.setTextVisible(False)
            self._bar_l.setFixedHeight(14)
            lrow.addWidget(self._bar_l, 1)
            mlay.addLayout(lrow)

            rrow = QHBoxLayout()
            rrow.addWidget(QLabel("Phải (R):"))
            self._bar_r = QProgressBar()
            self._bar_r.setRange(0, 100)
            self._bar_r.setTextVisible(False)
            self._bar_r.setFixedHeight(14)
            rrow.addWidget(self._bar_r, 1)
            mlay.addLayout(rrow)
            lay.addWidget(meter_box)

            # Log panel
            self._log = QPlainTextEdit()
            self._log.setReadOnly(True)
            self._log.setMaximumBlockCount(200)
            self._log.setMaximumHeight(115)
            lay.addWidget(self._log, 1)

            self._append_log(
                "Hướng dẫn nhanh: Cắm cáp USB + tai nghe 3.5mm vào laptop -> bấm [Bắt đầu nghe âm thanh] "
                "-> trên iPhone mở iKeyStream bấm nút tròn xanh -> chọn 'Bắt đầu phát sóng'!"
            )

        def _append_log(self, msg: str) -> None:
            self._log.appendPlainText(msg)

        def _scan_usb(self) -> None:
            self._scan_btn.setEnabled(False)
            self._append_log("[USB] Đang quét iPhone cắm cáp…")

            def _work() -> None:
                devs = self._manager.list_usb_devices()
                self._devSig.emit(devs)

            threading.Thread(target=_work, daemon=True).start()

        def _on_devices_scanned(self, devices: List[IosDeviceInfo]) -> None:
            self._scan_btn.setEnabled(True)
            self._devices = devices
            self._dev_combo.clear()
            if not devices:
                self._dev_combo.addItem("Không thấy iPhone (cắm cáp + bấm Tin cậy)", None)
                self._append_log("[USB] Chưa thấy iPhone. Cắm cáp Lightning rồi bấm [Quét USB] lại.")
                return
            for dev in devices:
                self._dev_combo.addItem(dev.display_label, dev)
            self._append_log(f"[USB] Đã phát hiện: {devices[0].display_label}")

        def _on_output_changed(self) -> None:
            dev_id = int(self._out_combo.currentData() if self._out_combo.currentData() is not None else WAVE_MAPPER)
            self._receiver.set_output_device(dev_id)

        def _on_buffer_changed(self) -> None:
            val = float(self._buf_combo.currentData() or 48.0)
            self._receiver.set_max_buffer_ms(val)

        def _on_volume_changed(self, value: int) -> None:
            self._vol_lbl.setText(f"{value}%")
            self._receiver.set_gain(value / 100.0)

        def _toggle_audio(self) -> None:
            if self._running:
                self._stop_audio()
            else:
                self._start_audio()

        def _start_audio(self) -> None:
            dev: Optional[IosDeviceInfo] = self._dev_combo.currentData()
            if dev is None:
                self._append_log("[Lỗi] Chưa có iPhone. Hãy cắm cáp USB rồi bấm [Quét USB].")
                return
            self._stop_forward()
            try:
                self._fwd_proc = _start_usbmux_audio_forward(self._manager, dev.udid, port=self._port)
                self._append_log(f"[USB] Đã mở cầu nối USB cổng {self._port} cho {dev.name}.")
            except Exception as exc:
                self._append_log(f"[Lỗi USB] Không mở được cổng {self._port}: {exc}")
                return

            self._on_output_changed()
            self._on_buffer_changed()
            self._receiver.set_gain(self._vol_slider.value() / 100.0)
            self._receiver.start()
            self._running = True
            self._toggle_btn.setText("Dừng nghe")
            self._toggle_btn.setObjectName("DangerBtn")
            self._toggle_btn.style().unpolish(self._toggle_btn)
            self._toggle_btn.style().polish(self._toggle_btn)
            self._state_lbl.setText("Đang chờ iKeyStream trên iPhone bấm 'Bắt đầu phát sóng'…")

        def _stop_forward(self) -> None:
            if self._fwd_proc is not None:
                try:
                    self._fwd_proc.terminate()
                    self._fwd_proc.wait(timeout=1.5)
                except Exception:
                    try:
                        self._fwd_proc.kill()
                    except Exception:
                        pass
                self._fwd_proc = None

        def _stop_audio(self) -> None:
            self._receiver.stop()
            self._stop_forward()
            self._running = False
            self._bar_l.setValue(0)
            self._bar_r.setValue(0)
            self._toggle_btn.setText("Bắt đầu nghe âm thanh")
            self._toggle_btn.setObjectName("PrimaryBtn")
            self._toggle_btn.style().unpolish(self._toggle_btn)
            self._toggle_btn.style().polish(self._toggle_btn)
            self._state_lbl.setText("Trạng thái: Đã dừng")
            self._append_log("[Audio] Đã dừng truyền âm thanh USB.")

        def _on_audio_status(self, connected: bool, msg: str) -> None:
            self._append_log(f"[Audio] {msg}")
            if connected:
                self._state_lbl.setStyleSheet("font-weight: bold; color: #22c55e;")
                self._state_lbl.setText(msg)
            else:
                self._state_lbl.setStyleSheet("font-weight: bold; color: #facc15;")
                self._state_lbl.setText(msg)
                self._bar_l.setValue(0)
                self._bar_r.setValue(0)

        def _on_telemetry(self, tel: AudioTelemetry) -> None:
            if not tel.connected:
                self._bar_l.setValue(0)
                self._bar_r.setValue(0)
                return
            self._bar_l.setValue(int(tel.left_level * 100))
            self._bar_r.setValue(int(tel.right_level * 100))
            ch_txt = "Stereo" if tel.channels >= 2 else "Mono"
            self._state_lbl.setText(
                f"Đang phát: {tel.sample_rate} Hz {ch_txt} · Bộ đệm: ~{tel.buffer_ms:.0f} ms"
            )

        def closeEvent(self, event) -> None:
            self._stop_audio()
            super().closeEvent(event)

    app = QApplication(sys.argv)
    win = AudioReceiverWindow()
    win.show()
    return app.exec()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ikey-audio",
        description="iKeyAudio USB — Truyền âm thanh Stereo độ trễ thấp từ iPhone sang laptop Windows",
    )
    parser.add_argument("--port", type=int, default=9201, help="Cổng USB audio (mặc định 9201)")
    parser.add_argument("--cli", action="store_true", help="Chạy chế độ dòng lệnh (không mở cửa sổ)")
    parser.add_argument("--buffer-ms", type=float, default=48.0, help="Giới hạn bộ đệm ms (chế độ CLI)")
    parser.add_argument("--volume", type=int, default=100, help="Âm lượng %% (0-200, chế độ CLI)")
    args = parser.parse_args(argv)

    try:
        if args.cli:
            return _run_cli(args.port, args.buffer_ms, args.volume)
        return _run_gui(args.port)
    except Exception:
        tb = traceback.format_exc()
        log_path = Path.cwd() / "ikey_audio_crash.log"
        try:
            log_path.write_text(tb, encoding="utf-8")
        except Exception:
            pass
        print(f"[LỖI KHỞI CHẠY iKeyAudio]\n{tb}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
