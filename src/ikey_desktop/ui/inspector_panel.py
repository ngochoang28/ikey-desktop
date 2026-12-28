"""Right-side inspector panel for .cfg profiles, node properties, mouse X/Y sensitivity, and stream tuning."""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.profile import AimNode, JoystickNode, KeyNode, KeymapProfile
from .key_names import KeyCaptureButton


class InspectorPanel(QFrame):
    """Sidebar for editing HUD bindings, camera X/Y sensitivity, stream tuning, and .cfg profiles."""

    profileChanged = Signal()
    saveRequested = Signal()
    saveAsRequested = Signal()
    loadFileRequested = Signal()
    profileSelected = Signal(str)  # path string
    resetPresetRequested = Signal()
    applyStreamTuningRequested = Signal()
    deleteSelectedRequested = Signal()

    touchModeChanged = Signal(str)  # "socket_stateful" | "socket_batch" | "wda_http"
    iosOrientationOverrideChanged = Signal(int)  # 0=auto, 1=portrait, 3=land_left, 4=land_right
    testTouchRequested = Signal()

    def __init__(self, profile: KeymapProfile, profiles_dir: Path, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("SidePanel")
        self.setFixedWidth(310)
        self._profile = profile
        self._profiles_dir = profiles_dir
        self._selected_id: str = ""
        self._syncing = False

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        # Profile selector box
        root.addWidget(self._build_profile_group())

        # Tabs: Node Properties | Camera & Stream Tuning
        self._tabs = QTabWidget()
        self._tabs.addTab(self._build_node_tab(), "Nút HUD")
        self._tabs.addTab(self._build_tuning_tab(), "Chuột & Stream")
        root.addWidget(self._tabs, 1)

        self.refresh_profile_list()
        self.load_profile_values()

    def _build_profile_group(self) -> QGroupBox:
        box = QGroupBox("Hồ sơ phím (.cfg)")
        layout = QVBoxLayout(box)
        layout.setSpacing(6)

        self._profile_combo = QComboBox()
        self._profile_combo.activated.connect(self._on_combo_selected)
        layout.addWidget(self._profile_combo)

        name_row = QHBoxLayout()
        name_row.addWidget(QLabel("Tên:"))
        self._name_edit = QLineEdit()
        self._name_edit.textEdited.connect(self._on_name_edited)
        name_row.addWidget(self._name_edit, 1)
        layout.addLayout(name_row)

        btn_row1 = QHBoxLayout()
        btn_save = QPushButton("Lưu .cfg")
        btn_save.setObjectName("PrimaryBtn")
        btn_save.clicked.connect(self.saveRequested.emit)
        btn_save_as = QPushButton("Lưu mới…")
        btn_save_as.clicked.connect(self.saveAsRequested.emit)
        btn_row1.addWidget(btn_save)
        btn_row1.addWidget(btn_save_as)
        layout.addLayout(btn_row1)

        btn_row2 = QHBoxLayout()
        btn_open = QPushButton("Mở .cfg…")
        btn_open.clicked.connect(self.loadFileRequested.emit)
        btn_reset = QPushButton("Free Fire mẫu")
        btn_reset.clicked.connect(self.resetPresetRequested.emit)
        btn_row2.addWidget(btn_open)
        btn_row2.addWidget(btn_reset)
        layout.addLayout(btn_row2)
        return box

    def _build_node_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        container = QWidget()
        self._node_layout = QVBoxLayout(container)
        self._node_layout.setContentsMargins(6, 6, 6, 6)
        self._node_layout.setSpacing(8)

        self._hint_label = QLabel(
            "Chọn một nút trên màn hình (ở chế độ Chỉnh HUD) để đổi phím, "
            "chỉnh bán kính hoặc độ nhạy chuột."
        )
        self._hint_label.setWordWrap(True)
        self._hint_label.setStyleSheet("color: #8b949e; padding: 6px;")
        self._node_layout.addWidget(self._hint_label)

        # KeyNode editor group
        self._key_group = QGroupBox("Thuộc tính phím bấm")
        kform = QFormLayout(self._key_group)
        self._key_capture = KeyCaptureButton("")
        self._key_capture.keyCaptured.connect(self._on_key_node_edited)
        self._key_label_edit = QLineEdit()
        self._key_label_edit.textEdited.connect(self._on_key_node_edited)
        self._key_mode_combo = QComboBox()
        self._key_mode_combo.addItem("Giữ liên tục (Hold - nút bắn)", "hold")
        self._key_mode_combo.addItem("Chạm nhanh (Tap - nhảy/ngồi)", "tap")
        self._key_mode_combo.currentIndexChanged.connect(self._on_key_node_edited)
        self._key_radius_spin = QDoubleSpinBox()
        self._key_radius_spin.setRange(0.015, 0.12)
        self._key_radius_spin.setSingleStep(0.004)
        self._key_radius_spin.setDecimals(3)
        self._key_radius_spin.valueChanged.connect(self._on_key_node_edited)
        kform.addRow("Phím gán:", self._key_capture)
        kform.addRow("Nhãn hiển thị:", self._key_label_edit)
        kform.addRow("Kiểu chạm:", self._key_mode_combo)
        kform.addRow("Kích thước nút:", self._key_radius_spin)
        self._node_layout.addWidget(self._key_group)

        # JoystickNode editor group
        self._joy_group = QGroupBox("Cụm di chuyển WASD")
        jform = QFormLayout(self._joy_group)
        self._joy_up = KeyCaptureButton("W")
        self._joy_down = KeyCaptureButton("S")
        self._joy_left = KeyCaptureButton("A")
        self._joy_right = KeyCaptureButton("D")
        self._joy_sprint = KeyCaptureButton("Shift")
        for cap in (
            self._joy_up,
            self._joy_down,
            self._joy_left,
            self._joy_right,
            self._joy_sprint,
        ):
            cap.keyCaptured.connect(self._on_joy_node_edited)
        self._joy_radius_spin = QDoubleSpinBox()
        self._joy_radius_spin.setRange(0.04, 0.28)
        self._joy_radius_spin.setSingleStep(0.01)
        self._joy_radius_spin.setDecimals(3)
        self._joy_radius_spin.valueChanged.connect(self._on_joy_node_edited)
        self._joy_sprint_mult = QDoubleSpinBox()
        self._joy_sprint_mult.setRange(1.0, 2.0)
        self._joy_sprint_mult.setSingleStep(0.05)
        self._joy_sprint_mult.valueChanged.connect(self._on_joy_node_edited)
        jform.addRow("Lên:", self._joy_up)
        jform.addRow("Xuống:", self._joy_down)
        jform.addRow("Trái:", self._joy_left)
        jform.addRow("Phải:", self._joy_right)
        jform.addRow("Phím chạy nhanh:", self._joy_sprint)
        jform.addRow("Bán kính vòng:", self._joy_radius_spin)
        jform.addRow("Hệ số chạy nhanh:", self._joy_sprint_mult)
        self._node_layout.addWidget(self._joy_group)

        # AimNode editor group
        self._aim_group = QGroupBox("Tâm lia camera bằng chuột")
        aform = QFormLayout(self._aim_group)
        self._aim_toggle_btn = KeyCaptureButton("`")
        self._aim_toggle_btn.keyCaptured.connect(self._on_aim_node_edited)
        self._aim_sens_x = QDoubleSpinBox()
        self._aim_sens_x.setRange(0.1, 8.0)
        self._aim_sens_x.setSingleStep(0.05)
        self._aim_sens_x.setDecimals(2)
        self._aim_sens_x.valueChanged.connect(self._on_aim_node_edited)
        self._aim_sens_y = QDoubleSpinBox()
        self._aim_sens_y.setRange(0.1, 8.0)
        self._aim_sens_y.setSingleStep(0.05)
        self._aim_sens_y.setDecimals(2)
        self._aim_sens_y.valueChanged.connect(self._on_aim_node_edited)
        self._aim_invert_y = QCheckBox("Đảo ngược trục dọc (Invert Y)")
        self._aim_invert_y.stateChanged.connect(self._on_aim_node_edited)
        self._aim_zone_x = QDoubleSpinBox()
        self._aim_zone_x.setRange(0.08, 0.42)
        self._aim_zone_x.setSingleStep(0.02)
        self._aim_zone_x.valueChanged.connect(self._on_aim_node_edited)
        self._aim_zone_y = QDoubleSpinBox()
        self._aim_zone_y.setRange(0.08, 0.42)
        self._aim_zone_y.setSingleStep(0.02)
        self._aim_zone_y.valueChanged.connect(self._on_aim_node_edited)
        aform.addRow("Phím khóa chuột:", self._aim_toggle_btn)
        aform.addRow("Độ nhạy ngang (X):", self._aim_sens_x)
        aform.addRow("Độ nhạy dọc (Y):", self._aim_sens_y)
        aform.addRow("", self._aim_invert_y)
        aform.addRow("Vùng lia ngang:", self._aim_zone_x)
        aform.addRow("Vùng lia dọc:", self._aim_zone_y)
        self._node_layout.addWidget(self._aim_group)

        self._delete_btn = QPushButton("Xóa nút đang chọn (Delete)")
        self._delete_btn.setObjectName("DangerBtn")
        self._delete_btn.clicked.connect(self.deleteSelectedRequested.emit)
        self._node_layout.addWidget(self._delete_btn)
        self._node_layout.addStretch(1)

        self._key_group.hide()
        self._joy_group.hide()
        self._aim_group.hide()
        self._delete_btn.hide()

        scroll.setWidget(container)
        return scroll

    def _build_tuning_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(8)

        # Quick Mouse Sensitivity sliders (always accessible!)
        sens_box = QGroupBox("Chỉnh nhanh độ nhạy chuột")
        sform = QFormLayout(sens_box)
        self._quick_sens_x = QDoubleSpinBox()
        self._quick_sens_x.setRange(0.1, 8.0)
        self._quick_sens_x.setSingleStep(0.05)
        self._quick_sens_x.valueChanged.connect(self._on_quick_sens_changed)
        self._quick_sens_y = QDoubleSpinBox()
        self._quick_sens_y.setRange(0.1, 8.0)
        self._quick_sens_y.setSingleStep(0.05)
        self._quick_sens_y.valueChanged.connect(self._on_quick_sens_changed)
        sform.addRow("Nhạy ngang (X):", self._quick_sens_x)
        sform.addRow("Nhạy dọc (Y):", self._quick_sens_y)
        layout.addWidget(sens_box)

        # Touch transport & iOS orientation control box
        touch_box = QGroupBox("Bộ gửi cảm ứng (iOS 26.5.2)")
        tcform = QFormLayout(touch_box)
        self._touch_mode_combo = QComboBox()
        self._touch_mode_combo.addItem("Socket 8200 — Batch nhanh (Khuyên dùng)", "socket_batch")
        self._touch_mode_combo.addItem("WDA HTTP 8100 (Dự phòng)", "wda_http")
        self._touch_mode_combo.addItem("Socket 8200 — Stateful (iOS 26 không hỗ trợ)", "socket_stateful")
        self._touch_mode_combo.currentIndexChanged.connect(
            lambda _: self.touchModeChanged.emit(str(self._touch_mode_combo.currentData()))
        )
        self._joy_hold_spin = QSpinBox()
        self._joy_hold_spin.setRange(60, 1200)
        self._joy_hold_spin.setSingleStep(30)
        self._joy_hold_spin.setSuffix(" ms")
        self._joy_hold_spin.setToolTip(
            "Chỉ dùng ở chế độ Batch: tăng 400–700 ms để giảm nhịp nghỉ; hoặc thử chuyển sang 'Giữ liên tục' ở trên!"
        )
        self._joy_hold_spin.valueChanged.connect(self._on_tuning_edited)
        self._joy_direct_rim_chk = QCheckBox("Giữ thẳng trên vành WASD (mượt hơn nếu bật Joystick cố định)")
        self._joy_direct_rim_chk.stateChanged.connect(self._on_tuning_edited)
        self._ios_ori_combo = QComboBox()
        self._ios_ori_combo.addItem("Tự động theo khung hình", 0)
        self._ios_ori_combo.addItem("Ngang chuẩn — Tai thỏ trái (3)", 3)
        self._ios_ori_combo.addItem("Ngang ngược — Tai thỏ phải (4)", 4)
        self._ios_ori_combo.addItem("Dọc (1)", 1)
        self._ios_ori_combo.currentIndexChanged.connect(
            lambda _: self.iosOrientationOverrideChanged.emit(int(self._ios_ori_combo.currentData() or 0))
        )
        btn_test_tap = QPushButton("Test chạm thử vào tâm màn hình")
        btn_test_tap.clicked.connect(self.testTouchRequested.emit)
        tcform.addRow("Chế độ chạm:", self._touch_mode_combo)
        tcform.addRow("Nhịp giữ WASD:", self._joy_hold_spin)
        tcform.addRow(self._joy_direct_rim_chk)
        tcform.addRow("Hướng tọa độ iOS:", self._ios_ori_combo)
        tcform.addRow(btn_test_tap)
        layout.addWidget(touch_box)

        # Stream & Touch Engine box
        stream_box = QGroupBox("Hình ảnh USB (WDA) & Độ trễ")
        tform = QFormLayout(stream_box)

        preset_row = QHBoxLayout()
        btn_fast = QPushButton("Siêu mượt")
        btn_fast.clicked.connect(lambda: self._apply_stream_preset(60, 22, 32, 24))
        btn_bal = QPushButton("Cân bằng")
        btn_bal.clicked.connect(lambda: self._apply_stream_preset(60, 32, 42, 32))
        btn_hd = QPushButton("Sắc nét")
        btn_hd.clicked.connect(lambda: self._apply_stream_preset(45, 55, 60, 40))
        preset_row.addWidget(btn_fast)
        preset_row.addWidget(btn_bal)
        preset_row.addWidget(btn_hd)
        tform.addRow("Chế độ nhanh:", preset_row)

        self._fps_spin = QSpinBox()
        self._fps_spin.setRange(15, 60)
        self._fps_spin.valueChanged.connect(self._on_tuning_edited)
        self._qual_spin = QSpinBox()
        self._qual_spin.setRange(10, 95)
        self._qual_spin.setSuffix(" %")
        self._qual_spin.valueChanged.connect(self._on_tuning_edited)
        self._scale_spin = QSpinBox()
        self._scale_spin.setRange(20, 100)
        self._scale_spin.setSuffix(" %")
        self._scale_spin.valueChanged.connect(self._on_tuning_edited)
        self._tick_spin = QSpinBox()
        self._tick_spin.setRange(15, 150)
        self._tick_spin.setSuffix(" ms")
        self._tick_spin.valueChanged.connect(self._on_tuning_edited)
        self._opacity_slider = QSlider(Qt.Orientation.Horizontal)
        self._opacity_slider.setRange(0, 100)
        self._opacity_slider.valueChanged.connect(self._on_tuning_edited)

        tform.addRow("FPS mục tiêu:", self._fps_spin)
        tform.addRow("Chất lượng JPEG:", self._qual_spin)
        tform.addRow("Tỉ lệ thu phóng:", self._scale_spin)
        tform.addRow("Nhịp gửi đa điểm:", self._tick_spin)
        tform.addRow("Độ rõ HUD khi chơi:", self._opacity_slider)

        apply_btn = QPushButton("Áp dụng cấu hình Stream tới iPhone")
        apply_btn.setObjectName("PrimaryBtn")
        apply_btn.clicked.connect(self.applyStreamTuningRequested.emit)
        layout.addWidget(stream_box)
        layout.addWidget(apply_btn)
        layout.addStretch(1)

        scroll.setWidget(container)
        return scroll

    # ------------------------------------------------------------------
    # State synchronization
    # ------------------------------------------------------------------
    def set_profile(self, profile: KeymapProfile) -> None:
        self._profile = profile
        self._selected_id = ""
        self.load_profile_values()
        self.show_node("")

    def refresh_profile_list(self, select_path: Optional[Path] = None) -> None:
        self._syncing = True
        self._profile_combo.clear()
        self._profiles_dir.mkdir(parents=True, exist_ok=True)
        files: List[Path] = sorted(self._profiles_dir.glob("*.cfg"))
        selected_idx = 0
        for idx, fpath in enumerate(files):
            self._profile_combo.addItem(fpath.name, str(fpath))
            if select_path and fpath.resolve() == select_path.resolve():
                selected_idx = idx
        if files:
            self._profile_combo.setCurrentIndex(selected_idx)
        self._syncing = False

    def load_profile_values(self) -> None:
        self._syncing = True
        self._name_edit.setText(self._profile.name)
        t = self._profile.tuning
        self._fps_spin.setValue(t.mjpeg_fps)
        self._qual_spin.setValue(t.mjpeg_quality)
        self._scale_spin.setValue(t.mjpeg_scale)
        self._tick_spin.setValue(t.tick_ms)
        self._joy_hold_spin.setValue(t.joy_hold_ms)
        self._joy_direct_rim_chk.setChecked(t.joy_direct_rim)
        self._opacity_slider.setValue(int(round(t.overlay_opacity * 100)))
        if self._profile.aim:
            self._quick_sens_x.setEnabled(True)
            self._quick_sens_y.setEnabled(True)
            self._quick_sens_x.setValue(self._profile.aim.sens_x)
            self._quick_sens_y.setValue(self._profile.aim.sens_y)
        else:
            self._quick_sens_x.setEnabled(False)
            self._quick_sens_y.setEnabled(False)
        self._syncing = False

    def show_node(self, node_id: str) -> None:
        self._selected_id = node_id
        self._syncing = True
        self._key_group.hide()
        self._joy_group.hide()
        self._aim_group.hide()
        self._delete_btn.hide()
        self._hint_label.show()

        if not node_id:
            self._syncing = False
            return

        if self._profile.joystick and self._profile.joystick.id == node_id:
            j = self._profile.joystick
            self._joy_up.set_key_name(j.up_key)
            self._joy_down.set_key_name(j.down_key)
            self._joy_left.set_key_name(j.left_key)
            self._joy_right.set_key_name(j.right_key)
            self._joy_sprint.set_key_name(j.sprint_key)
            self._joy_radius_spin.setValue(j.radius)
            self._joy_sprint_mult.setValue(j.sprint_multiplier)
            self._hint_label.hide()
            self._joy_group.show()
            self._delete_btn.show()
            self._tabs.setCurrentIndex(0)
        elif self._profile.aim and self._profile.aim.id == node_id:
            a = self._profile.aim
            self._aim_toggle_btn.set_key_name(a.toggle_key)
            self._aim_sens_x.setValue(a.sens_x)
            self._aim_sens_y.setValue(a.sens_y)
            self._aim_invert_y.setChecked(a.invert_y)
            self._aim_zone_x.setValue(a.zone_radius_x)
            self._aim_zone_y.setValue(a.zone_radius_y)
            self._hint_label.hide()
            self._aim_group.show()
            self._delete_btn.show()
            self._tabs.setCurrentIndex(0)
        else:
            node = self._profile.find_key_node(node_id)
            if node:
                self._key_capture.set_key_name(node.key)
                self._key_label_edit.setText(node.label)
                idx = self._key_mode_combo.findData(node.mode)
                self._key_mode_combo.setCurrentIndex(max(0, idx))
                self._key_radius_spin.setValue(node.radius)
                self._hint_label.hide()
                self._key_group.show()
                self._delete_btn.show()
                self._tabs.setCurrentIndex(0)

        self._syncing = False

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------
    def _on_combo_selected(self, index: int) -> None:
        if self._syncing:
            return
        path_str = self._profile_combo.itemData(index)
        if path_str:
            self.profileSelected.emit(str(path_str))

    def _on_name_edited(self, text: str) -> None:
        if self._syncing:
            return
        self._profile.name = text

    def _on_key_node_edited(self, *_args) -> None:
        if self._syncing or not self._selected_id:
            return
        node = self._profile.find_key_node(self._selected_id)
        if not node:
            return
        node.key = self._key_capture.key_name or node.key
        node.label = self._key_label_edit.text().strip() or node.key
        node.mode = str(self._key_mode_combo.currentData() or "hold")
        node.radius = float(self._key_radius_spin.value())
        self.profileChanged.emit()

    def _on_joy_node_edited(self, *_args) -> None:
        if self._syncing or not self._profile.joystick:
            return
        j = self._profile.joystick
        j.up_key = self._joy_up.key_name or "W"
        j.down_key = self._joy_down.key_name or "S"
        j.left_key = self._joy_left.key_name or "A"
        j.right_key = self._joy_right.key_name or "D"
        j.sprint_key = self._joy_sprint.key_name
        j.radius = float(self._joy_radius_spin.value())
        j.sprint_multiplier = float(self._joy_sprint_mult.value())
        self.profileChanged.emit()

    def _on_aim_node_edited(self, *_args) -> None:
        if self._syncing or not self._profile.aim:
            return
        a = self._profile.aim
        a.toggle_key = self._aim_toggle_btn.key_name or "`"
        a.sens_x = float(self._aim_sens_x.value())
        a.sens_y = float(self._aim_sens_y.value())
        a.invert_y = self._aim_invert_y.isChecked()
        a.zone_radius_x = float(self._aim_zone_x.value())
        a.zone_radius_y = float(self._aim_zone_y.value())
        self._syncing = True
        self._quick_sens_x.setValue(a.sens_x)
        self._quick_sens_y.setValue(a.sens_y)
        self._syncing = False
        self.profileChanged.emit()

    def _on_quick_sens_changed(self, *_args) -> None:
        if self._syncing or not self._profile.aim:
            return
        self._profile.aim.sens_x = float(self._quick_sens_x.value())
        self._profile.aim.sens_y = float(self._quick_sens_y.value())
        self._syncing = True
        self._aim_sens_x.setValue(self._profile.aim.sens_x)
        self._aim_sens_y.setValue(self._profile.aim.sens_y)
        self._syncing = False
        self.profileChanged.emit()

    def _apply_stream_preset(self, fps: int, quality: int, scale: int, tick_ms: int) -> None:
        self._syncing = True
        self._fps_spin.setValue(fps)
        self._qual_spin.setValue(quality)
        self._scale_spin.setValue(scale)
        self._tick_spin.setValue(tick_ms)
        self._syncing = False
        self._on_tuning_edited()
        self.applyStreamTuningRequested.emit()

    def _on_tuning_edited(self, *_args) -> None:
        if self._syncing:
            return
        t = self._profile.tuning
        t.mjpeg_fps = int(self._fps_spin.value())
        t.mjpeg_quality = int(self._qual_spin.value())
        t.mjpeg_scale = int(self._scale_spin.value())
        t.tick_ms = int(self._tick_spin.value())
        t.joy_hold_ms = int(self._joy_hold_spin.value())
        t.joy_direct_rim = self._joy_direct_rim_chk.isChecked()
        t.overlay_opacity = self._opacity_slider.value() / 100.0
        self.profileChanged.emit()
