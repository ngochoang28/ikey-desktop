"""Main application window connecting iOS 26.5.2 USB Bridge, WDA, MJPEG stream, and HUD Keymapper."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import List, Optional, Tuple

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QImage, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from .. import __app_name__, __version__
from ..core.coords import CoordinateMapper
from ..core.h264_stream import H264StreamReader, has_pyav
from ..core.input_engine import EngineTelemetry, MultiTouchEngine
from ..core.ios_bridge import IosDeviceInfo, IosDeviceManager, is_windows_admin
from ..core.mjpeg_stream import MjpegStreamReader
from ..core.profile import KeymapProfile, create_free_fire_preset
from ..core.socket_touch_backend import SocketTouchBackend
from ..core.touch_backend import (
    MockTouchBackend,
    TouchBackend,
    TouchStroke,
    WdaTouchBackend,
    orientation_to_rotation_deg,
)
from .inspector_panel import InspectorPanel
from .screen_canvas import ScreenCanvas
from .theme import DARK_STYLESHEET


class MainWindow(QMainWindow):
    """Top-level Windows desktop interface for iKeyDesktop."""

    _logSignal = Signal(str)
    _frameReadySignal = Signal()
    _streamStatusSignal = Signal(bool, str)
    _h264ActiveChangedSignal = Signal(bool, str)
    _telemetrySignal = Signal(float, int, str, str)
    _devicesScannedSignal = Signal(list)
    _connectFinishedSignal = Signal(bool, str, float, float, int, str)
    _syncOrientationSignal = Signal(float, float, int, str)

    def __init__(
        self,
        profiles_dir: Path,
        initial_profile_path: Optional[Path] = None,
        start_demo: bool = False,
    ) -> None:
        super().__init__()
        self.setWindowTitle(f"{__app_name__} v{__version__} — iPhone to Windows HUD Keymapper")
        self.resize(1280, 760)
        self.setStyleSheet(DARK_STYLESHEET)

        self._profiles_dir = profiles_dir
        self._profiles_dir.mkdir(parents=True, exist_ok=True)
        self._current_profile_path: Path = initial_profile_path or (
            self._profiles_dir / "free_fire_default.cfg"
        )
        self._profile = self._load_or_init_profile(self._current_profile_path)
        self._devices: List[IosDeviceInfo] = []
        self._connecting: bool = False
        self._h264_live: bool = False
        self._manual_rotation_override: bool = False
        # Zero-queue atomic latest-frame slot (decoded on background video thread!)
        self._frame_lock = threading.Lock()
        self._pending_qimage: Optional[QImage] = None
        self._pending_fps: float = 0.0
        self._pending_rot: Optional[int] = None
        self._repaint_pending: bool = False

        # Core services
        self._mapper = CoordinateMapper(844.0, 390.0)
        self._bridge = IosDeviceManager(log_callback=self._emit_log_threadsafe)
        self._backend: Optional[TouchBackend] = None
        self._engine = MultiTouchEngine(
            profile=self._profile,
            mapper=self._mapper,
            backend=None,
            on_telemetry=self._emit_telemetry_threadsafe,
        )
        self._mjpeg = MjpegStreamReader(
            url="http://127.0.0.1:9100",
            on_frame=self._emit_frame_threadsafe,
            on_status=self._emit_stream_status_threadsafe,
        )
        self._h264 = H264StreamReader(
            host="127.0.0.1",
            port=9200,
            on_rgb_frame=self._emit_h264_rgb_threadsafe,
            on_status=self._emit_h264_status_threadsafe,
            reconnect_delay=1.2,
        )

        # Connect thread-safe signals
        self._logSignal.connect(self._append_log)
        self._frameReadySignal.connect(self._consume_latest_frame)
        self._streamStatusSignal.connect(self._on_stream_status)
        self._h264ActiveChangedSignal.connect(self._on_h264_status)
        self._telemetrySignal.connect(self._on_telemetry)
        self._devicesScannedSignal.connect(self._on_devices_scanned)
        self._connectFinishedSignal.connect(self._on_connect_finished)
        self._syncOrientationSignal.connect(self._on_orientation_synced)

        self._build_ui()
        self._setup_shortcuts()

        self._engine.start()
        self._append_log(
            f"Chào mừng đến với {__app_name__} v{__version__}. "
            "Hỗ trợ iOS 17–26.5.2 qua USB (pymobiledevice3 + WebDriverAgent)."
        )
        if not is_windows_admin():
            self._append_log(
                "[Lưu ý] Bạn đang không chạy với quyền Administrator. "
                "Để mở tunnel iOS 26.5.2 tự động, hãy chạy bằng file run_windows.bat (Run as Administrator)."
            )

        if start_demo:
            QTimer.singleShot(150, self._start_demo_mode)
        else:
            QTimer.singleShot(250, self._scan_usb_devices)

    def _load_or_init_profile(self, path: Path) -> KeymapProfile:
        if path.exists():
            try:
                return KeymapProfile.load(path)
            except Exception:
                pass
        preset = create_free_fire_preset()
        try:
            preset.save(path)
        except Exception:
            pass
        return preset

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(8, 8, 8, 6)
        main_layout.setSpacing(8)

        # 1. Top connection & HUD toolbar
        main_layout.addWidget(self._build_top_bar())

        # 2. Main workspace splitter: (Screen + Log) on left, Inspector on right
        body_row = QHBoxLayout()
        body_row.setSpacing(8)

        left_splitter = QSplitter(Qt.Orientation.Vertical)
        self._canvas = ScreenCanvas(self._profile, self._mapper, self._engine)
        self._canvas.nodeSelected.connect(self._on_node_selected)
        self._canvas.profileModified.connect(self._on_canvas_profile_modified)
        self._canvas.mouseLockChanged.connect(self._on_mouse_lock_changed)
        self._canvas.directTouchRequested.connect(self._on_direct_touch)
        left_splitter.addWidget(self._canvas)

        # Collapsible log console
        log_frame = QFrame()
        log_frame.setObjectName("LogPanel")
        log_layout = QVBoxLayout(log_frame)
        log_layout.setContentsMargins(8, 6, 8, 6)
        log_layout.setSpacing(4)

        log_header = QHBoxLayout()
        log_header.addWidget(QLabel("Nhật ký kết nối USB / iOS 26.5.2"))
        log_header.addStretch(1)
        copy_log_btn = QPushButton("Chép log")
        copy_log_btn.clicked.connect(self._copy_logs)
        clear_log_btn = QPushButton("Xóa log")
        clear_log_btn.clicked.connect(lambda: self._log_edit.clear())
        log_header.addWidget(copy_log_btn)
        log_header.addWidget(clear_log_btn)
        log_layout.addLayout(log_header)

        self._log_edit = QPlainTextEdit()
        self._log_edit.setReadOnly(True)
        self._log_edit.setMaximumBlockCount(400)
        log_layout.addWidget(self._log_edit)
        left_splitter.addWidget(log_frame)
        left_splitter.setStretchFactor(0, 5)
        left_splitter.setStretchFactor(1, 1)
        left_splitter.setSizes([560, 125])

        body_row.addWidget(left_splitter, 1)

        self._inspector = InspectorPanel(self._profile, self._profiles_dir)
        self._inspector.refresh_profile_list(self._current_profile_path)
        self._inspector.profileChanged.connect(self._canvas.update)
        self._inspector.saveRequested.connect(self._save_profile)
        self._inspector.saveAsRequested.connect(self._save_profile_as)
        self._inspector.loadFileRequested.connect(self._open_profile_dialog)
        self._inspector.profileSelected.connect(self._load_profile_by_path)
        self._inspector.resetPresetRequested.connect(self._reset_free_fire_preset)
        self._inspector.applyStreamTuningRequested.connect(self._apply_stream_tuning)
        self._inspector.deleteSelectedRequested.connect(self._delete_selected_node)
        body_row.addWidget(self._inspector)

        main_layout.addLayout(body_row, 1)

        # 3. Bottom status bar & initial mode styling (after _canvas exists)
        self._build_status_bar()
        self._refresh_mode_buttons()

    def _build_top_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("TopBar")
        outer = QVBoxLayout(bar)
        outer.setContentsMargins(10, 8, 10, 8)
        outer.setSpacing(6)

        # Row 1: USB connection controls
        row1 = QHBoxLayout()
        row1.setSpacing(6)

        row1.addWidget(QLabel("iPhone:"))
        self._device_combo = QComboBox()
        self._device_combo.setMinimumWidth(220)
        row1.addWidget(self._device_combo)

        self._scan_btn = QPushButton("Quét USB")
        self._scan_btn.clicked.connect(self._scan_usb_devices)
        row1.addWidget(self._scan_btn)

        self._bundle_edit = QLineEdit()
        self._bundle_edit.setPlaceholderText("Bundle ID WDA (để trống = tự tìm)")
        self._bundle_edit.setMinimumWidth(200)
        row1.addWidget(self._bundle_edit)

        self._connect_btn = QPushButton("Kết nối && Điều khiển")
        self._connect_btn.setObjectName("PrimaryBtn")
        self._connect_btn.clicked.connect(self._start_auto_connect)
        row1.addWidget(self._connect_btn)

        self._attach_btn = QPushButton("Gắn cổng 8100/9100")
        self._attach_btn.setToolTip("Dùng khi bạn đã tự khởi chạy WDA và port-forward sẵn")
        self._attach_btn.clicked.connect(self._attach_existing_wda)
        row1.addWidget(self._attach_btn)

        self._demo_btn = QPushButton("Chế độ Demo")
        self._demo_btn.clicked.connect(self._start_demo_mode)
        row1.addWidget(self._demo_btn)

        self._disconnect_btn = QPushButton("Ngắt")
        self._disconnect_btn.setObjectName("DangerBtn")
        self._disconnect_btn.clicked.connect(self._disconnect_all)
        row1.addWidget(self._disconnect_btn)

        outer.addLayout(row1)

        # Row 2: Mode toggle & Quick HUD node tools
        row2 = QHBoxLayout()
        row2.setSpacing(6)

        self._edit_mode_btn = QPushButton("Chỉnh HUD (F2)")
        self._edit_mode_btn.clicked.connect(lambda: self._set_mode(edit=True))
        self._play_mode_btn = QPushButton("Chơi game (F2)")
        self._play_mode_btn.clicked.connect(lambda: self._set_mode(edit=False))
        row2.addWidget(self._edit_mode_btn)
        row2.addWidget(self._play_mode_btn)

        row2.addSpacing(12)
        btn_add_key = QPushButton("+ Phím bấm")
        btn_add_key.clicked.connect(lambda: self._canvas.add_key_at(0.5, 0.5, "V"))
        btn_add_wasd = QPushButton("+ Cụm WASD")
        btn_add_wasd.clicked.connect(lambda: self._canvas.ensure_joystick_at(0.15, 0.73))
        btn_add_aim = QPushButton("+ Tâm chuột Camera")
        btn_add_aim.clicked.connect(lambda: self._canvas.ensure_aim_at(0.66, 0.44))
        btn_rotate = QPushButton("Xoay 90°")
        btn_rotate.setToolTip("Xoay nhanh khung hình hiển thị 90° (khắc phục hình dọc khi game xoay ngang)")
        btn_rotate.clicked.connect(self._rotate_canvas_90)
        btn_sync_size = QPushButton("Đồng bộ xoay màn hình")
        btn_sync_size.clicked.connect(self._sync_window_size)

        self._video_source_combo = QComboBox()
        self._video_source_combo.addItem("Video: Tự động (H.264 60FPS)", "auto")
        self._video_source_combo.addItem("Video: H.264 60FPS (9200)", "h264")
        self._video_source_combo.addItem("Video: WDA MJPEG (9100)", "mjpeg")
        self._video_source_combo.currentIndexChanged.connect(self._on_video_source_changed)

        row2.addWidget(btn_add_key)
        row2.addWidget(btn_add_wasd)
        row2.addWidget(btn_add_aim)
        row2.addWidget(btn_rotate)
        row2.addWidget(btn_sync_size)
        row2.addWidget(self._video_source_combo)
        row2.addStretch(1)

        self._admin_badge = QLabel("Admin OK" if is_windows_admin() else "Chưa chạy Admin")
        self._admin_badge.setObjectName(
            "BadgeAdminOk" if is_windows_admin() else "BadgeAdminWarn"
        )
        row2.addWidget(self._admin_badge)

        outer.addLayout(row2)
        return bar

    def _build_status_bar(self) -> None:
        sb = self.statusBar()
        self._status_conn = QLabel("Trạng thái: Chưa kết nối")
        self._status_video = QLabel("Video: --")
        self._status_touch_mode = QLabel("Touch: --")
        self._status_fps = QLabel("FPS: 0")
        self._status_ping = QLabel("Độ trễ: -- ms")
        self._status_fingers = QLabel("Điểm chạm: 0")
        sb.addWidget(self._status_conn, 1)
        sb.addPermanentWidget(self._status_video)
        sb.addPermanentWidget(self._status_touch_mode)
        sb.addPermanentWidget(self._status_fps)
        sb.addPermanentWidget(self._status_ping)
        sb.addPermanentWidget(self._status_fingers)

    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence("F2"), self, activated=self._toggle_edit_play_mode)
        QShortcut(QKeySequence("Ctrl+S"), self, activated=self._save_profile)

    # ------------------------------------------------------------------
    # Thread-safe signal emitters
    # ------------------------------------------------------------------
    def _emit_log_threadsafe(self, msg: str) -> None:
        self._logSignal.emit(msg)

    def _emit_frame_threadsafe(self, data: bytes, fps: float) -> None:
        if self._h264_live:
            return
        # Decode JPEG on the MJPEG background thread and overwrite single latest-frame slot
        img = QImage.fromData(data, "JPG")
        if img.isNull():
            return
        should_signal = False
        with self._frame_lock:
            self._pending_qimage = img
            self._pending_fps = fps
            self._pending_rot = None
            if not self._repaint_pending:
                self._repaint_pending = True
                should_signal = True
        if should_signal:
            self._frameReadySignal.emit()

    def _emit_h264_rgb_threadsafe(
        self, rgb_bytes: bytes, w: int, h: int, stride: int, rot_deg: int, fps: float
    ) -> None:
        # Build owned QImage on the background H.264 decoder thread directly from PyAV RGB24 plane (zero numpy!)
        img = QImage(rgb_bytes, w, h, stride, QImage.Format.Format_RGB888).copy()
        if img.isNull():
            return
        should_signal = False
        with self._frame_lock:
            self._pending_qimage = img
            self._pending_fps = fps
            self._pending_rot = None if self._manual_rotation_override else rot_deg
            if not self._repaint_pending:
                self._repaint_pending = True
                should_signal = True
        if should_signal:
            self._frameReadySignal.emit()

    def _emit_stream_status_threadsafe(self, ok: bool, msg: str) -> None:
        self._streamStatusSignal.emit(ok, msg)

    def _emit_h264_status_threadsafe(self, ok: bool, msg: str) -> None:
        self._h264ActiveChangedSignal.emit(ok, msg)

    def _emit_telemetry_threadsafe(self, tel: EngineTelemetry) -> None:
        self._telemetrySignal.emit(
            tel.latency_ms, tel.active_fingers, tel.mode_label, tel.last_error
        )

    # ------------------------------------------------------------------
    # Device connection & modes
    # ------------------------------------------------------------------
    def _scan_usb_devices(self) -> None:
        self._scan_btn.setEnabled(False)
        self._append_log("[USB] Đang quét iPhone cắm cáp…")

        def _work() -> None:
            devices = self._bridge.list_usb_devices()
            self._devicesScannedSignal.emit(devices)

        threading.Thread(target=_work, daemon=True).start()

    def _on_devices_scanned(self, devices: List[IosDeviceInfo]) -> None:
        self._scan_btn.setEnabled(True)
        self._devices = devices
        self._device_combo.clear()
        if not devices:
            self._device_combo.addItem("Không thấy iPhone (cắm cáp + bấm Tin cậy)", None)
            self._append_log(
                "[USB] Chưa phát hiện iPhone. Kiểm tra cáp Lightning, 3uTools/iTunes và bấm 'Tin cậy'."
            )
            return
        for dev in devices:
            self._device_combo.addItem(dev.display_label, dev)
        self._append_log(f"[USB] Đã phát hiện {len(devices)} thiết bị: {devices[0].display_label}")

    def _connect_best_touch_backend(self) -> Tuple[TouchBackend, float, float, int, str]:
        """Prefer IKTouchSocketServer (port 8200) for continuous stateful multi-touch; fallback to WDA 8100."""
        try:
            sock_backend = SocketTouchBackend(
                host="127.0.0.1",
                socket_port=8200,
                wda_url="http://127.0.0.1:8100",
                timeout=2.5,
            )
            w, h = sock_backend.connect()
            ori = sock_backend.get_orientation()
            rot = orientation_to_rotation_deg(ori, w, h)
            t = self._profile.tuning
            sock_backend.apply_stream_settings(t.mjpeg_fps, t.mjpeg_quality, t.mjpeg_scale)
            mode_str = (
                "Socket 8200 (Giữ liên tục)"
                if sock_backend.supports_stateful
                else "Socket 8200 (Batch)"
            )
            return sock_backend, w, h, rot, mode_str
        except Exception as exc:
            self._emit_log_threadsafe(
                f"[Touch] Cổng 8200 chưa khả dụng ({exc}) -> dùng WDA HTTP 8100. "
                "(Cài bản WebDriverAgent Pro mới để bật giữ WASD liên tục không nhấp nhả!)"
            )

        backend = WdaTouchBackend("http://127.0.0.1:8100")
        w, h = backend.connect()
        ori = backend.get_orientation()
        rot = orientation_to_rotation_deg(ori, w, h)
        t = self._profile.tuning
        backend.apply_stream_settings(t.mjpeg_fps, t.mjpeg_quality, t.mjpeg_scale)
        return backend, w, h, rot, "WDA HTTP 8100"

    def _start_auto_connect(self) -> None:
        if self._connecting:
            return
        dev: Optional[IosDeviceInfo] = self._device_combo.currentData()
        if dev is None:
            QMessageBox.warning(
                self,
                "Chưa có iPhone",
                "Chưa phát hiện iPhone qua USB.\n\n"
                "Hãy cắm cáp Lightning, mở khóa màn hình iPhone, bấm 'Tin cậy máy tính này', "
                "rồi bấm [Quét USB] lại (hoặc dùng [Chế độ Demo] để thử trước).",
            )
            return

        self._connecting = True
        self._connect_btn.setEnabled(False)
        self._canvas.set_demo_mode(False)
        self._manual_rotation_override = False
        self._status_conn.setText("Trạng thái: Đang kết nối iOS 26.5.2…")
        custom_bundle = self._bundle_edit.text().strip()

        def _work() -> None:
            ok, msg = self._bridge.full_auto_connect(dev, bundle_id=custom_bundle)
            if not ok:
                self._connectFinishedSignal.emit(False, msg, 844.0, 390.0, 270, "--")
                return
            try:
                backend, w, h, rot, touch_mode = self._connect_best_touch_backend()
                self._backend = backend
                self._engine.set_backend(backend)
                self._connectFinishedSignal.emit(True, msg, w, h, rot, touch_mode)
            except Exception as exc:
                self._connectFinishedSignal.emit(
                    False, f"Lỗi tạo phiên WDA: {exc}", 844.0, 390.0, 270, "--"
                )

        threading.Thread(target=_work, daemon=True).start()

    def _attach_existing_wda(self) -> None:
        if self._connecting:
            return
        self._connecting = True
        self._connect_btn.setEnabled(False)
        self._canvas.set_demo_mode(False)
        self._manual_rotation_override = False
        self._append_log("[WDA] Đang gắn trực tiếp vào cổng 8200/8100 và 9200/9100…")

        def _work() -> None:
            try:
                backend, w, h, rot, touch_mode = self._connect_best_touch_backend()
                self._backend = backend
                self._engine.set_backend(backend)
                self._connectFinishedSignal.emit(
                    True, "Đã gắn trực tiếp vào thiết bị", w, h, rot, touch_mode
                )
            except Exception as exc:
                self._connectFinishedSignal.emit(
                    False, f"Không kết nối được cổng 8100/8200: {exc}", 844.0, 390.0, 270, "--"
                )

        threading.Thread(target=_work, daemon=True).start()

    def _on_connect_finished(
        self, ok: bool, msg: str, w: float, h: float, rot: int, touch_mode: str
    ) -> None:
        self._connecting = False
        self._connect_btn.setEnabled(True)
        if not ok:
            self._status_conn.setText("Trạng thái: Kết nối thất bại")
            self._append_log(f"[Lỗi] {msg}")
            QMessageBox.warning(self, "Không thể kết nối", msg)
            return

        self._mapper.update_wda_window_size(w, h)
        self._canvas.set_rotation_deg(rot)
        self._status_touch_mode.setText(f"Touch: {touch_mode}")
        self._append_log(
            f"[OK] {msg} · {int(w)}×{int(h)} pt · Góc xoay: {rot}° · Điều khiển: {touch_mode}"
        )
        self._status_conn.setText(f"Trạng thái: Đã kết nối ({int(w)}×{int(h)} pt)")
        self._start_selected_video_streams()

    def _start_selected_video_streams(self) -> None:
        mode = str(self._video_source_combo.currentData() or "auto")
        self._h264.stop()
        self._mjpeg.stop()
        self._h264_live = False

        if mode == "h264":
            if not has_pyav():
                self._append_log("[Video] Chưa cài PyAV (av). Chạy lại setup_windows.bat để dùng H.264 60FPS.")
            self._status_video.setText("Video: Chờ H.264 (9200)…")
            self._h264.start()
        elif mode == "mjpeg":
            self._status_video.setText("Video: WDA MJPEG")
            self._mjpeg.start()
        else:
            # Auto: start MJPEG immediately for instant picture, and listen on H.264 port 9200.
            # The instant iKeyStream broadcast starts on iPhone, MJPEG stops so WDA CPU is 100% free!
            self._status_video.setText("Video: MJPEG (chờ H.264)")
            self._mjpeg.start()
            if has_pyav():
                self._h264.start()
            else:
                self._append_log(
                    "[Gợi ý] Cài thêm thư viện 'av' (chạy setup_windows.bat) + app iKeyStream "
                    "để tự nâng cấp hình ảnh lên H.264 60 FPS qua USB!"
                )

    def _on_video_source_changed(self, _index: int) -> None:
        if self._backend is not None and not isinstance(self._backend, MockTouchBackend):
            self._start_selected_video_streams()

    def _on_h264_status(self, connected: bool, msg: str) -> None:
        if connected:
            self._h264_live = True
            # Stop MJPEG client so WDA FBMjpegServer stops taking screenshots on iPhone CPU!
            self._mjpeg.stop()
            self._status_video.setText("Video: H.264 60FPS (USB)")
            self._append_log(f"[H.264 60FPS] {msg} (Đã tắt MJPEG để giải phóng CPU cho cảm ứng!)")
        else:
            was_live = self._h264_live
            self._h264_live = False
            mode = str(self._video_source_combo.currentData() or "auto")
            if was_live:
                self._append_log(f"[H.264] {msg}")
                if mode == "auto" and self._backend is not None:
                    self._status_video.setText("Video: WDA MJPEG")
                    self._mjpeg.start()
            elif mode == "h264":
                self._status_video.setText("Video: Chờ H.264 (9200)…")

    def _start_demo_mode(self) -> None:
        self._h264.stop()
        self._mjpeg.stop()
        self._h264_live = False
        if self._backend:
            self._backend.disconnect()
        mock = MockTouchBackend(844.0, 390.0)
        w, h = mock.connect()
        self._backend = mock
        self._engine.set_backend(mock)
        self._mapper.update_wda_window_size(w, h)
        self._canvas.set_demo_mode(True)
        self._status_conn.setText("Trạng thái: Chế độ Demo (iPhone 14 giả lập 844×390 pt)")
        self._status_video.setText("Video: Demo")
        self._status_touch_mode.setText("Touch: Demo")
        self._status_fps.setText("FPS: Demo")
        self._append_log(
            "[Demo] Đã bật chế độ Demo. Bạn có thể kéo thả nút HUD, bấm F2 vào Chơi game "
            "và nhấn phím [ ` ] để thử khóa chuột lia camera."
        )

    def _disconnect_all(self) -> None:
        self._canvas.set_mouse_locked(False)
        self._canvas.set_demo_mode(False)
        self._canvas.clear_frame()
        self._h264.stop()
        self._mjpeg.stop()
        self._h264_live = False
        self._engine.release_all()
        if self._backend:
            self._backend.disconnect()
            self._backend = None
        self._engine.set_backend(None)
        self._bridge.stop_all()
        self._status_conn.setText("Trạng thái: Đã ngắt kết nối")
        self._status_video.setText("Video: --")
        self._status_touch_mode.setText("Touch: --")
        self._status_fps.setText("FPS: 0")
        self._status_ping.setText("Độ trễ: -- ms")
        self._append_log("[USB] Đã ngắt kết nối và dừng các tiến trình nền.")

    # ------------------------------------------------------------------
    # Mode, HUD & Profile handlers
    # ------------------------------------------------------------------
    def _set_mode(self, edit: bool) -> None:
        self._canvas.set_edit_mode(edit)
        self._refresh_mode_buttons()

    def _toggle_edit_play_mode(self) -> None:
        self._set_mode(edit=not self._canvas.edit_mode)

    def _refresh_mode_buttons(self) -> None:
        is_edit = self._canvas.edit_mode
        self._edit_mode_btn.setObjectName("ModeActiveBtn" if is_edit else "")
        self._play_mode_btn.setObjectName("" if is_edit else "PlayActiveBtn")
        for btn in (self._edit_mode_btn, self._play_mode_btn):
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _on_node_selected(self, node_id: str) -> None:
        self._inspector.show_node(node_id)

    def _on_canvas_profile_modified(self) -> None:
        self._inspector.show_node(self._canvas.selected_node_id)
        self._inspector.load_profile_values()

    def _on_mouse_lock_changed(self, locked: bool) -> None:
        self._append_log(
            "[Chuột] Đã KHÓA chuột lia camera." if locked else "[Chuột] Đã mở khóa chuột."
        )

    def _on_direct_touch(self, nx: float, ny: float) -> None:
        if self._backend is None or not self._backend.is_connected:
            return
        ix, iy = self._mapper.norm_to_ios(nx, ny)
        stroke = TouchStroke("direct_tap", ix, iy, ix, iy, duration_ms=25)

        def _tap() -> None:
            try:
                if self._backend:
                    self._backend.dispatch_strokes([stroke])
            except Exception as exc:
                self._emit_log_threadsafe(f"[Touch] Lỗi chạm trực tiếp: {exc}")

        threading.Thread(target=_tap, daemon=True).start()

    def _rotate_canvas_90(self) -> None:
        self._manual_rotation_override = True
        deg = self._canvas.rotate_cw_90()
        self._append_log(f"[Hiển thị] Đã xoay khung hình thủ công: {deg}°")

    def _sync_window_size(self) -> None:
        if self._backend is None or not self._backend.is_connected:
            self._append_log("[WDA] Chưa kết nối nên chưa thể đồng bộ kích thước.")
            return

        def _work() -> None:
            if not self._backend:
                return
            w, h = self._backend.get_window_size()
            ori = self._backend.get_orientation()
            rot = orientation_to_rotation_deg(ori, w, h)
            self._syncOrientationSignal.emit(w, h, rot, ori)

        threading.Thread(target=_work, daemon=True).start()

    def _on_orientation_synced(self, w: float, h: float, rot: int, ori: str) -> None:
        self._manual_rotation_override = False
        self._mapper.update_wda_window_size(w, h)
        self._canvas.set_rotation_deg(rot)
        self._append_log(
            f"[WDA] Đã đồng bộ: {int(w)}×{int(h)} pt · Hướng: {ori} · Xoay khung hình: {rot}°"
        )

    def _apply_stream_tuning(self) -> None:
        t = self._profile.tuning
        if self._backend and self._backend.is_connected:
            threading.Thread(
                target=self._backend.apply_stream_settings,
                args=(t.mjpeg_fps, t.mjpeg_quality, t.mjpeg_scale),
                daemon=True,
            ).start()
            self._append_log(
                f"[Stream] Đã gửi cấu hình mới: {t.mjpeg_fps} FPS · JPEG {t.mjpeg_quality}% · Scale {t.mjpeg_scale}%"
            )
        else:
            self._append_log("[Stream] Đã lưu thông số vào hồ sơ (sẽ áp dụng khi kết nối iPhone).")

    def _delete_selected_node(self) -> None:
        sid = self._canvas.selected_node_id
        if sid and self._profile.remove_node(sid):
            self._canvas.select_node("")
            self._canvas.update()

    def _save_profile(self) -> None:
        try:
            saved = self._profile.save(self._current_profile_path)
            self._inspector.refresh_profile_list(saved)
            self._append_log(f"[Hồ sơ] Đã lưu: {saved.name}")
        except Exception as exc:
            QMessageBox.critical(self, "Lỗi lưu hồ sơ", str(exc))

    def _save_profile_as(self) -> None:
        file_str, _ = QFileDialog.getSaveFileName(
            self,
            "Lưu hồ sơ phím (.cfg)",
            str(self._profiles_dir / "custom_profile.cfg"),
            "Keymap Profile (*.cfg);;All Files (*)",
        )
        if not file_str:
            return
        path = Path(file_str)
        if path.suffix.lower() != ".cfg":
            path = path.with_suffix(".cfg")
        self._current_profile_path = path
        self._save_profile()

    def _open_profile_dialog(self) -> None:
        file_str, _ = QFileDialog.getOpenFileName(
            self,
            "Mở hồ sơ phím (.cfg)",
            str(self._profiles_dir),
            "Keymap Profile (*.cfg);;All Files (*)",
        )
        if file_str:
            self._load_profile_by_path(file_str)

    def _load_profile_by_path(self, path_str: str) -> None:
        path = Path(path_str)
        try:
            loaded = KeymapProfile.load(path)
        except Exception as exc:
            QMessageBox.critical(self, "Không đọc được file .cfg", str(exc))
            return
        self._current_profile_path = path
        self._profile = loaded
        self._engine.set_profile(loaded)
        self._canvas.set_profile(loaded)
        self._inspector.set_profile(loaded)
        self._inspector.refresh_profile_list(path)
        self._append_log(f"[Hồ sơ] Đã nạp: {path.name} ({len(loaded.keys)} nút phím)")

    def _reset_free_fire_preset(self) -> None:
        preset = create_free_fire_preset()
        self._profile = preset
        self._engine.set_profile(preset)
        self._canvas.set_profile(preset)
        self._inspector.set_profile(preset)
        self._append_log("[Hồ sơ] Đã khôi phục bố cục Free Fire mặc định cho iPhone 14.")

    # ------------------------------------------------------------------
    # Telemetry & Logs
    # ------------------------------------------------------------------
    def _consume_latest_frame(self) -> None:
        with self._frame_lock:
            img = self._pending_qimage
            fps = self._pending_fps
            rot = self._pending_rot
            self._pending_qimage = None
            self._pending_rot = None
            self._repaint_pending = False
        if rot is not None and rot != self._canvas.rotation_deg:
            self._canvas.set_rotation_deg(rot)
        if img is not None:
            self._canvas.update_qimage_frame(img)
        if fps > 0:
            self._status_fps.setText(f"FPS: {fps:.1f}")

    def _on_stream_status(self, ok: bool, msg: str) -> None:
        if not self._h264_live:
            self._append_log(f"[Video] {msg}")

    def _on_telemetry(self, latency_ms: float, fingers: int, mode_label: str, err: str) -> None:
        self._status_ping.setText(f"Độ trễ: {latency_ms:.1f} ms")
        self._status_fingers.setText(f"Điểm chạm: {fingers}")
        if mode_label:
            self._status_touch_mode.setText(f"Touch: {mode_label}")
        if err:
            self._append_log(f"[Cảnh báo Touch] {err}")

    def _append_log(self, text: str) -> None:
        self._log_edit.appendPlainText(text)

    def _copy_logs(self) -> None:
        cb = QApplication.clipboard()
        if cb:
            cb.setText(self._log_edit.toPlainText())

    def closeEvent(self, event) -> None:
        self._disconnect_all()
        self._engine.stop()
        super().closeEvent(event)
