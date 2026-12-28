"""Interactive mirrored iPhone screen widget with HUD Keymap Overlay Editor and FPS Mouse Lock."""

from __future__ import annotations

import math
from typing import Optional, Set, Tuple

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QFont,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QWheelEvent,
)
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QLineEdit, QMenu, QWidget

from ..core.coords import CoordinateMapper, ScreenRect, compute_fitted_rect
from ..core.input_engine import MultiTouchEngine
from ..core.profile import AimNode, JoystickNode, KeyNode, KeymapProfile
from .key_names import qt_key_to_name, qt_mouse_button_to_name, qt_wheel_to_name
from .win32_mouse import (
    clip_cursor_to_screen_rect,
    get_client_physical_rect,
    get_cursor_pos,
    is_key_physically_down,
    is_windows,
    poll_physical_keys,
    release_cursor_clip,
    set_cursor_pos,
)

_MOUSE_BUTTON_NAMES = frozenset({"LMB", "RMB", "MMB", "X1", "X2", "WheelUp", "WheelDown"})


class ScreenCanvas(QWidget):
    """Displays live iPhone frames + draggable HUD overlay nodes + Play Mode input capture."""

    nodeSelected = Signal(str)  # node_id or ""
    profileModified = Signal()
    mouseLockChanged = Signal(bool)
    directTouchRequested = Signal(float, float)  # normalized (nx, ny)
    directTouchStrokeRequested = Signal(float, float, float, float)  # nx1, ny1, nx2, ny2
    frameSizeChanged = Signal(int, int)

    def __init__(
        self,
        profile: KeymapProfile,
        mapper: CoordinateMapper,
        engine: MultiTouchEngine,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._profile = profile
        self._mapper = mapper
        self._engine = engine

        self._frame_image: Optional[QImage] = None
        self._rotation_deg: int = 270  # 0, 90, 180, 270 (270 = -90 CCW landscape for Free Fire!)
        self._demo_mode: bool = False
        self._demo_aim_offset = QPointF(0.0, 0.0)

        self._edit_mode: bool = True
        self._mouse_locked: bool = False
        self._ignoring_warp: bool = False

        self._selected_node_id: str = ""
        self._dragging_node_id: str = ""
        self._drag_offset_norm: Tuple[float, float] = (0.0, 0.0)
        self._direct_press_norm: Optional[Tuple[float, float]] = None
        self._tap_indicator_norm: Optional[Tuple[float, float]] = None
        self._video_rect = ScreenRect(0.0, 0.0, 844.0, 390.0)

        self._tap_clear_timer = QTimer(self)
        self._tap_clear_timer.setSingleShot(True)
        self._tap_clear_timer.setInterval(260)
        self._tap_clear_timer.timeout.connect(self._clear_tap_indicator)

        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        # Disable OS IME composition on the game canvas so Vietnamese Telex/VNI won't swallow WASD
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, False)
        self.setMinimumSize(560, 320)

        # Windows hardware key polling timer (prevents UniKey/EVKey & auto-repeat from dropping held WASD)
        self._phys_prev_down: Set[str] = set()
        self._phys_timer = QTimer(self)
        self._phys_timer.setInterval(16)
        self._phys_timer.timeout.connect(self._poll_physical_keyboard)

        # Windows physical-pixel FPS mouse delta poller (125 Hz, zero DPI scaling mismatch or warp loop!)
        self._lock_phys_cx: int = 0
        self._lock_phys_cy: int = 0
        self._using_win32_mouse_poll: bool = False
        self._mouse_poll_timer = QTimer(self)
        self._mouse_poll_timer.setInterval(8)
        self._mouse_poll_timer.timeout.connect(self._poll_locked_mouse_win32)

    @property
    def edit_mode(self) -> bool:
        return self._edit_mode

    @property
    def mouse_locked(self) -> bool:
        return self._mouse_locked

    @property
    def selected_node_id(self) -> str:
        return self._selected_node_id

    def set_profile(self, profile: KeymapProfile) -> None:
        self._profile = profile
        self._selected_node_id = ""
        self.nodeSelected.emit("")
        self.update()

    def set_demo_mode(self, enabled: bool) -> None:
        self._demo_mode = enabled
        if enabled:
            self._frame_image = None
            self._demo_aim_offset = QPointF(0.0, 0.0)
            self._mapper.update_wda_window_size(844.0, 390.0)
        self.update()

    def set_edit_mode(self, edit_mode: bool) -> None:
        if edit_mode and self._mouse_locked:
            self.set_mouse_locked(False)
        self._edit_mode = edit_mode
        self._engine.set_play_enabled(not edit_mode)
        self._dragging_node_id = ""
        self._phys_prev_down.clear()
        if not edit_mode:
            self.setFocus()
            self._phys_timer.start()
        else:
            self._phys_timer.stop()
        self.update()

    def _is_continuous_key(self, key_name: str) -> bool:
        if self._profile.joystick and key_name in self._profile.joystick.bound_keys():
            return True
        return any(n.mode == "hold" and n.key == key_name for n in self._profile.keys)

    def _poll_physical_keyboard(self) -> None:
        """Sync held physical keyboard state on Windows via GetAsyncKeyState.

        Immune to UniKey/EVKey Telex interception (W->ư, AA->â, DD->đ) and Qt auto-repeat
        synthetic WM_KEYUP events that otherwise stop WASD movement after ~500 ms.
        """
        if self._edit_mode:
            return
        win = self.window()
        if win is None or not win.isActiveWindow():
            if self._phys_prev_down or self._engine.get_pressed_keys_snapshot():
                self._phys_prev_down.clear()
                self._engine.release_all()
                self.update()
            return

        # Do not hijack typing when the user is actively editing a text field or spinbox
        fw = QApplication.focusWidget()
        if isinstance(fw, (QLineEdit, QAbstractSpinBox)):
            return

        monitored: Set[str] = set()
        continuous: Set[str] = set()
        if self._profile.joystick:
            jkeys = self._profile.joystick.bound_keys()
            monitored.update(jkeys)
            continuous.update(jkeys)
        for node in self._profile.keys:
            if not node.key:
                continue
            if node.key in _MOUSE_BUTTON_NAMES and not self._mouse_locked:
                continue
            monitored.add(node.key)
            if node.mode == "hold":
                continuous.add(node.key)

        if not monitored:
            return

        down_now = poll_physical_keys(monitored)
        if down_now is None:
            return

        before = self._engine.get_pressed_keys_snapshot()
        changed = False

        for k in down_now:
            if k in continuous:
                if k not in before:
                    if self._engine.on_key_down(k):
                        changed = True
            else:
                if k not in self._phys_prev_down and k not in before:
                    if self._engine.on_key_down(k):
                        changed = True

        for k in before:
            if k in monitored and k not in down_now:
                if self._engine.on_key_up(k):
                    changed = True

        self._phys_prev_down = down_now
        if changed:
            self.update()

    def set_mouse_locked(self, locked: bool) -> None:
        if self._edit_mode:
            locked = False
        if locked == self._mouse_locked:
            return
        self._mouse_locked = locked
        self._engine.set_mouse_locked(locked)
        if locked:
            self.setFocus()
            self.setCursor(Qt.CursorShape.BlankCursor)
            if is_windows():
                self._start_win32_mouse_lock()
            else:
                self._using_win32_mouse_poll = False
                self._apply_win32_clip()
                self._warp_cursor_to_center()
        else:
            self._mouse_poll_timer.stop()
            self._using_win32_mouse_poll = False
            release_cursor_clip()
            self.unsetCursor()
            self._engine.release_all()
        self.mouseLockChanged.emit(locked)
        self.update()

    def _start_win32_mouse_lock(self) -> None:
        """Lock & center cursor in exact Win32 physical pixels (immune to 125%/150% DPI scaling!)."""
        dpr = max(1.0, float(self.devicePixelRatioF()))
        top_win = self.window()
        win_rect = get_client_physical_rect(int(top_win.winId())) if top_win else None
        if win_rect is not None:
            wl, wt, wr, wb = win_rect
            rel_tl = self.mapTo(top_win, QPoint(0, 0))
            left = int(wl + rel_tl.x() * dpr)
            top = int(wt + rel_tl.y() * dpr)
            right = int(left + self.width() * dpr)
            bottom = int(top + self.height() * dpr)
            left = max(wl + 12, min(wr - 40, left + 12))
            top = max(wt + 12, min(wb - 40, top + 12))
            right = max(left + 40, min(wr - 12, right - 12))
            bottom = max(top + 40, min(wb - 12, bottom - 12))
        else:
            rect = self._compute_video_rect()
            tl = self.mapToGlobal(QPoint(int(rect.x), int(rect.y)))
            br = self.mapToGlobal(QPoint(int(rect.x + rect.width), int(rect.y + rect.height)))
            left = int(tl.x() * dpr) + 16
            top = int(tl.y() * dpr) + 16
            right = int(br.x() * dpr) - 16
            bottom = int(br.y() * dpr) - 16

        self._lock_phys_cx = (left + right) // 2
        self._lock_phys_cy = (top + bottom) // 2
        clip_cursor_to_screen_rect(left, top, right, bottom)
        set_cursor_pos(self._lock_phys_cx, self._lock_phys_cy)
        # Read back actual settled cursor pixel so DPI rounding / clip edge NEVER creates phantom drift!
        actual = get_cursor_pos()
        if actual is not None:
            self._lock_phys_cx, self._lock_phys_cy = actual
        self._using_win32_mouse_poll = True
        self._mouse_poll_timer.start()

    def _poll_locked_mouse_win32(self) -> None:
        """Read exact relative physical-pixel mouse movement at 125 Hz with zero warp feedback."""
        if not self._mouse_locked or self._edit_mode:
            self._mouse_poll_timer.stop()
            return
        win = self.window()
        if win is None or not win.isActiveWindow():
            self.set_mouse_locked(False)
            return
        cur = get_cursor_pos()
        if cur is None:
            return
        px, py = cur
        dx = px - self._lock_phys_cx
        dy = py - self._lock_phys_cy
        if dx != 0 or dy != 0:
            set_cursor_pos(self._lock_phys_cx, self._lock_phys_cy)
            # Guard against huge single-frame OS warp outliers
            dx = max(-90, min(90, dx))
            dy = max(-90, min(90, dy))
            self._engine.on_mouse_delta(float(dx), float(dy))
            if self._demo_mode and self._profile.aim:
                self._demo_aim_offset -= QPointF(
                    dx * 0.35 * self._profile.aim.sens_x,
                    dy * 0.35 * self._profile.aim.sens_y,
                )
                self.update()

    def select_node(self, node_id: str) -> None:
        self._selected_node_id = node_id
        self.nodeSelected.emit(node_id)
        self.update()

    @property
    def rotation_deg(self) -> int:
        return self._rotation_deg

    def raw_frame_size(self) -> Optional[Tuple[int, int]]:
        if self._frame_image is None or self._frame_image.isNull():
            return None
        return self._frame_image.width(), self._frame_image.height()

    def displayed_size(self) -> Tuple[float, float]:
        return self._rotated_frame_size()

    def set_rotation_deg(self, deg: int, sync_mapper: bool = True) -> None:
        self._rotation_deg = int(deg) % 360
        if sync_mapper and self._frame_image is not None and not self._frame_image.isNull():
            dw, dh = self._rotated_frame_size()
            self._mapper.sync_orientation_from_frame(int(dw), int(dh))
        self.update()

    def sync_rotation_for_device(
        self, device_w: float, device_h: float, raw_rot_deg: int = 270
    ) -> int:
        """Choose display rotation so the current frame matches the iPhone's logical orientation.

        Pre-rotated images (like WDA /screenshot PNGs whose width >= height in landscape) stay at 0°,
        while raw portrait framebuffers (like WDA MJPEG) rotate by ``raw_rot_deg`` (270° or 90°).
        """
        if self._frame_image is None or self._frame_image.isNull():
            self._rotation_deg = 0
            self.update()
            return 0

        img_landscape = self._frame_image.width() >= self._frame_image.height()
        dev_landscape = float(device_w) >= float(device_h)
        if img_landscape == dev_landscape:
            target = 0
        else:
            cand = int(raw_rot_deg) % 360
            target = cand if cand in (90, 270) else 270
        self._rotation_deg = target
        self.update()
        return target

    def rotate_cw_90(self) -> int:
        self.set_rotation_deg((self._rotation_deg + 90) % 360, sync_mapper=True)
        return self._rotation_deg

    def _rotated_frame_size(self) -> Tuple[float, float]:
        if self._frame_image is None or self._frame_image.isNull():
            lw, lh = self._mapper.logical_size
            if lw > 0 and lh > 0:
                return float(lw), float(lh)
            if self._profile.orientation == "portrait":
                return 390.0, 844.0
            return 844.0, 390.0
        fw, fh = float(self._frame_image.width()), float(self._frame_image.height())
        if self._rotation_deg in (90, 270):
            return fh, fw
        return fw, fh

    def update_qimage_frame(self, img: QImage, sync_mapper: bool = True) -> None:
        if img.isNull():
            return
        prev_size = self._rotated_frame_size() if self._frame_image is not None else (0.0, 0.0)
        self._frame_image = img
        cur_size = self._rotated_frame_size()
        if cur_size != prev_size:
            if sync_mapper:
                self._mapper.sync_orientation_from_frame(int(cur_size[0]), int(cur_size[1]))
            self.frameSizeChanged.emit(int(cur_size[0]), int(cur_size[1]))
        self.update()

    def _clear_tap_indicator(self) -> None:
        self._tap_indicator_norm = None
        self.update()

    def update_jpeg_frame(self, jpeg_bytes: bytes) -> None:
        img = QImage.fromData(jpeg_bytes, "JPG")
        if not img.isNull():
            self.update_qimage_frame(img)

    def clear_frame(self) -> None:
        self._frame_image = None
        self.update()

    def _compute_video_rect(self) -> ScreenRect:
        fw, fh = self._rotated_frame_size()
        self._video_rect = compute_fitted_rect(
            float(self.width()), float(self.height()), fw, fh
        )
        return self._video_rect

    def _apply_win32_clip(self) -> None:
        rect = self._compute_video_rect()
        top_left = self.mapToGlobal(QPoint(int(rect.x), int(rect.y)))
        bottom_right = self.mapToGlobal(
            QPoint(int(rect.x + rect.width), int(rect.y + rect.height))
        )
        clip_cursor_to_screen_rect(
            top_left.x(), top_left.y(), bottom_right.x(), bottom_right.y()
        )

    def _warp_cursor_to_center(self) -> None:
        rect = self._compute_video_rect()
        cx = int(rect.x + rect.width * 0.5)
        cy = int(rect.y + rect.height * 0.5)
        global_center = self.mapToGlobal(QPoint(cx, cy))
        self._ignoring_warp = True
        QCursor.setPos(global_center)

    # ------------------------------------------------------------------
    # Hit-testing & node CRUD helpers
    # ------------------------------------------------------------------
    def _hit_test(self, px: float, py: float) -> str:
        rect = self._compute_video_rect()
        short_side = min(rect.width, rect.height)

        # Check individual keys first (topmost)
        for node in reversed(self._profile.keys):
            nx_p, ny_p = rect.norm_to_pixel(node.x, node.y)
            r_px = max(16.0, node.radius * short_side)
            if math.hypot(px - nx_p, py - ny_p) <= r_px:
                return node.id

        # Check Aim anchor
        if self._profile.aim:
            ax, ay = rect.norm_to_pixel(self._profile.aim.x, self._profile.aim.y)
            if math.hypot(px - ax, py - ay) <= 26.0:
                return self._profile.aim.id

        # Check WASD Joystick
        if self._profile.joystick:
            jx, jy = rect.norm_to_pixel(self._profile.joystick.x, self._profile.joystick.y)
            jr = max(28.0, self._profile.joystick.radius * short_side)
            if math.hypot(px - jx, py - jy) <= jr:
                return self._profile.joystick.id

        return ""

    def add_key_at(self, nx: float, ny: float, key: str = "F") -> KeyNode:
        node = KeyNode(key=key, label=key, x=nx, y=ny, mode="tap")
        self._profile.keys.append(node)
        self.select_node(node.id)
        self.profileModified.emit()
        return node

    def ensure_joystick_at(self, nx: float, ny: float) -> JoystickNode:
        if self._profile.joystick is None:
            self._profile.joystick = JoystickNode(x=nx, y=ny)
        else:
            self._profile.joystick.x = nx
            self._profile.joystick.y = ny
        self.select_node(self._profile.joystick.id)
        self.profileModified.emit()
        return self._profile.joystick

    def ensure_aim_at(self, nx: float, ny: float) -> AimNode:
        if self._profile.aim is None:
            self._profile.aim = AimNode(x=nx, y=ny)
        else:
            self._profile.aim.x = nx
            self._profile.aim.y = ny
        self.select_node(self._profile.aim.id)
        self.profileModified.emit()
        return self._profile.aim

    # ------------------------------------------------------------------
    # Painting
    # ------------------------------------------------------------------
    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#070a0f"))

        rect = self._compute_video_rect()
        qrect = QRectF(rect.x, rect.y, rect.width, rect.height)

        # 1. Draw live iPhone video frame (rotated directly in QPainter — zero CPU copy!) or Demo/Standby
        if self._frame_image is not None and not self._frame_image.isNull():
            if self._rotation_deg == 0:
                painter.drawImage(qrect, self._frame_image)
            else:
                painter.save()
                cx, cy = qrect.center().x(), qrect.center().y()
                painter.translate(cx, cy)
                painter.rotate(float(self._rotation_deg))
                if self._rotation_deg in (90, 270):
                    target = QRectF(
                        -qrect.height() * 0.5,
                        -qrect.width() * 0.5,
                        qrect.height(),
                        qrect.width(),
                    )
                else:
                    target = QRectF(
                        -qrect.width() * 0.5,
                        -qrect.height() * 0.5,
                        qrect.width(),
                        qrect.height(),
                    )
                painter.drawImage(target, self._frame_image)
                painter.restore()
        elif self._demo_mode:
            self._paint_demo_background(painter, qrect)
        else:
            self._paint_standby_background(painter, qrect)

        # Screen bezel border
        border_color = QColor("#22c55e") if self._mouse_locked else QColor("#263042")
        painter.setPen(QPen(border_color, 2.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(qrect, 10.0, 10.0)

        # 2. Draw HUD Keymap overlay
        opacity = 1.0 if self._edit_mode else self._profile.tuning.overlay_opacity
        if opacity > 0.01:
            painter.save()
            painter.setOpacity(opacity)
            self._paint_hud_overlay(painter, rect)
            painter.restore()

        # 3. Mode badge banner in top-left of screen
        self._paint_mode_badge(painter, qrect)

        # 4. Direct mouse click feedback ripple (Play Mode, unlocked cursor)
        if not self._edit_mode and self._tap_indicator_norm is not None:
            tx, ty = rect.norm_to_pixel(*self._tap_indicator_norm)
            painter.setPen(QPen(QColor("#38bdf8"), 2.4))
            painter.setBrush(QColor(56, 189, 248, 70))
            painter.drawEllipse(QPointF(tx, ty), 14.0, 14.0)

    def _paint_standby_background(self, painter: QPainter, qrect: QRectF) -> None:
        painter.setBrush(QColor("#11161f"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(qrect, 10.0, 10.0)

        painter.setPen(QColor("#8b949e"))
        title_font = QFont("Segoe UI", 15, QFont.Weight.Bold)
        painter.setFont(title_font)
        painter.drawText(
            qrect.adjusted(20, -30, -20, 0),
            Qt.AlignmentFlag.AlignCenter,
            "Chưa kết nối màn hình iPhone",
        )
        sub_font = QFont("Segoe UI", 11)
        painter.setFont(sub_font)
        painter.setPen(QColor("#6e7681"))
        painter.drawText(
            qrect.adjusted(20, 32, -20, 0),
            Qt.AlignmentFlag.AlignCenter,
            "Cắm cáp USB iPhone 14 -> bấm [Kết nối & Điều khiển], hoặc bấm [Chế độ Demo] để thử chỉnh HUD",
        )

    def _paint_demo_background(self, painter: QPainter, qrect: QRectF) -> None:
        painter.setBrush(QColor("#101b29"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(qrect, 10.0, 10.0)

        # Subtle grid + moving camera horizon so user can visually verify WASD & mouse camera look
        painter.save()
        painter.setClipRect(qrect)
        grid_pen = QPen(QColor(56, 189, 248, 28), 1.0)
        painter.setPen(grid_pen)
        ox = self._demo_aim_offset.x() % 48.0
        oy = self._demo_aim_offset.y() % 48.0
        x = qrect.left() - 48.0 + ox
        while x < qrect.right() + 48.0:
            painter.drawLine(QPointF(x, qrect.top()), QPointF(x, qrect.bottom()))
            x += 48.0
        y = qrect.top() - 48.0 + oy
        while y < qrect.bottom() + 48.0:
            painter.drawLine(QPointF(qrect.left(), y), QPointF(qrect.right(), y))
            y += 48.0

        # Center FPS crosshair preview
        cx, cy = qrect.center().x(), qrect.center().y()
        painter.setPen(QPen(QColor("#38bdf8"), 1.5))
        painter.drawLine(QPointF(cx - 12, cy), QPointF(cx - 4, cy))
        painter.drawLine(QPointF(cx + 4, cy), QPointF(cx + 12, cy))
        painter.drawLine(QPointF(cx, cy - 12), QPointF(cx, cy - 4))
        painter.drawLine(QPointF(cx, cy + 4), QPointF(cx, cy + 12))

        painter.setPen(QColor(148, 163, 184, 150))
        painter.setFont(QFont("Segoe UI", 10))
        painter.drawText(
            qrect.adjusted(12, 8, -12, -8),
            Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter,
            "CHẾ ĐỘ DEMO iPhone 14 (844×390 pt) — Thử kéo nút HUD, nhấn F2 vào Chơi game, nhấn [ ` ] khóa chuột lia camera",
        )
        painter.restore()

    def _paint_hud_overlay(self, painter: QPainter, rect: ScreenRect) -> None:
        short_side = min(rect.width, rect.height)
        pressed = self._engine.get_pressed_keys_snapshot()

        # 1. WASD Joystick Node
        if self._profile.joystick:
            joy = self._profile.joystick
            jx, jy = rect.norm_to_pixel(joy.x, joy.y)
            jr = max(26.0, joy.radius * short_side)
            is_sel = self._edit_mode and self._selected_node_id == joy.id
            jvec = self._engine.last_joystick_vector

            ring_color = QColor("#facc15") if is_sel else QColor("#38bdf8")
            painter.setPen(QPen(ring_color, 2.2))
            painter.setBrush(QColor(14, 165, 233, 45))
            painter.drawEllipse(QPointF(jx, jy), jr, jr)

            # Directional labels W/A/S/D
            painter.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
            labels = [
                (joy.up_key, jx, jy - jr * 0.65),
                (joy.down_key, jx, jy + jr * 0.65),
                (joy.left_key, jx - jr * 0.65, jy),
                (joy.right_key, jx + jr * 0.65, jy),
            ]
            for text, lx, ly in labels:
                painter.setPen(QColor("#22c55e") if text in pressed else QColor("#e2e8f0"))
                painter.drawText(
                    QRectF(lx - 18, ly - 10, 36, 20),
                    Qt.AlignmentFlag.AlignCenter,
                    text,
                )

            # Live thumbstick nub
            if not self._edit_mode and jvec.active:
                tx, ty = rect.norm_to_pixel(jvec.target_x, jvec.target_y)
                painter.setPen(QPen(QColor("#22c55e"), 2.0))
                painter.setBrush(QColor(34, 197, 94, 180))
                painter.drawEllipse(QPointF(tx, ty), 11.0, 11.0)
            else:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(56, 189, 248, 130))
                painter.drawEllipse(QPointF(jx, jy), 7.0, 7.0)

        # 2. Mouse Camera Aim Node
        if self._profile.aim:
            aim = self._profile.aim
            ax, ay = rect.norm_to_pixel(aim.x, aim.y)
            is_sel = self._edit_mode and self._selected_node_id == aim.id

            # Draw safe camera drag box in Edit Mode
            if self._edit_mode:
                zx = aim.zone_radius_x * rect.width
                zy = aim.zone_radius_y * rect.height
                zone_pen = QPen(
                    QColor("#facc15") if is_sel else QColor(168, 85, 247, 170),
                    1.6,
                    Qt.PenStyle.DashLine,
                )
                painter.setPen(zone_pen)
                painter.setBrush(QColor(168, 85, 247, 25))
                painter.drawRoundedRect(
                    QRectF(ax - zx, ay - zy, zx * 2.0, zy * 2.0), 8.0, 8.0
                )

            aim_color = (
                QColor("#22c55e")
                if self._mouse_locked
                else (QColor("#facc15") if is_sel else QColor("#c084fc"))
            )
            painter.setPen(QPen(aim_color, 2.0))
            painter.setBrush(QColor(168, 85, 247, 65))
            painter.drawEllipse(QPointF(ax, ay), 20.0, 20.0)
            painter.drawLine(QPointF(ax - 10, ay), QPointF(ax + 10, ay))
            painter.drawLine(QPointF(ax, ay - 10), QPointF(ax, ay + 10))

            painter.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
            painter.setPen(QColor("#f8fafc"))
            painter.drawText(
                QRectF(ax - 44, ay + 22, 88, 16),
                Qt.AlignmentFlag.AlignCenter,
                f"Chuột [{aim.toggle_key}]",
            )

        # 3. Individual HUD Key Nodes
        for node in self._profile.keys:
            kx, ky = rect.norm_to_pixel(node.x, node.y)
            kr = max(16.0, node.radius * short_side)
            is_sel = self._edit_mode and self._selected_node_id == node.id
            is_active = (not self._edit_mode) and (node.key in pressed)

            if is_active:
                fill = QColor(34, 197, 94, 185)
                border = QColor("#86efac")
            elif is_sel:
                fill = QColor(250, 204, 21, 95)
                border = QColor("#facc15")
            else:
                fill = QColor(15, 23, 42, 165)
                border = QColor("#38bdf8") if node.mode == "hold" else QColor("#94a3b8")

            painter.setPen(QPen(border, 2.0))
            painter.setBrush(QBrush(fill))
            painter.drawEllipse(QPointF(kx, ky), kr, kr)

            painter.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
            painter.setPen(QColor("#ffffff"))
            painter.drawText(
                QRectF(kx - kr, ky - kr * 0.55, kr * 2, kr * 0.75),
                Qt.AlignmentFlag.AlignCenter,
                node.key,
            )
            if node.label and node.label != node.key:
                painter.setFont(QFont("Segoe UI", 7))
                painter.setPen(QColor("#cbd5e1"))
                painter.drawText(
                    QRectF(kx - kr, ky + kr * 0.1, kr * 2, kr * 0.65),
                    Qt.AlignmentFlag.AlignCenter,
                    node.label,
                )

    def _paint_mode_badge(self, painter: QPainter, qrect: QRectF) -> None:
        pressed = sorted(self._engine.get_pressed_keys_snapshot()) if not self._edit_mode else []
        held_suffix = f" · Đang giữ: {'+'.join(pressed)}" if pressed else ""
        if self._edit_mode:
            text = "CHỈNH HUD · Kéo thả nút · Chuột phải để thêm"
            bg = QColor(14, 116, 144, 210)
        elif self._mouse_locked:
            toggle = self._profile.aim.toggle_key if self._profile.aim else "`"
            text = f"ĐANG KHÓA CHUỘT · Nhấn [{toggle}] hoặc [Esc] để mở{held_suffix}"
            bg = QColor(21, 128, 61, 220)
        else:
            toggle = self._profile.aim.toggle_key if self._profile.aim else "`"
            text = f"CHẾ ĐỘ CHƠI · Nhấn [{toggle}] khóa chuột{held_suffix}"
            bg = QColor(30, 41, 59, 210)

        painter.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        fm = painter.fontMetrics()
        tw = fm.horizontalAdvance(text) + 20
        badge = QRectF(qrect.left() + 12, qrect.top() + 10, tw, 24)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bg)
        painter.drawRoundedRect(badge, 6.0, 6.0)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, text)

    # ------------------------------------------------------------------
    # Mouse & Keyboard events
    # ------------------------------------------------------------------
    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.setFocus()
        pos = event.position()

        if self._edit_mode:
            if event.button() == Qt.MouseButton.RightButton:
                self._show_edit_context_menu(event.globalPosition().toPoint(), pos.x(), pos.y())
                return
            if event.button() == Qt.MouseButton.LeftButton:
                hit_id = self._hit_test(pos.x(), pos.y())
                self.select_node(hit_id)
                if hit_id:
                    rect = self._compute_video_rect()
                    nx, ny = rect.pixel_to_norm(pos.x(), pos.y())
                    cur_x, cur_y = self._get_node_pos(hit_id)
                    self._dragging_node_id = hit_id
                    self._drag_offset_norm = (cur_x - nx, cur_y - ny)
                return
        else:
            # Play Mode
            btn_name = qt_mouse_button_to_name(event.button())
            if self._mouse_locked:
                if btn_name:
                    self._engine.on_key_down(btn_name)
                    self.update()
                event.accept()
                return
            # Not locked: allow direct click (tap) or click-drag (swipe) directly on iPhone screen!
            if event.button() == Qt.MouseButton.LeftButton:
                rect = self._compute_video_rect()
                if rect.contains(pos.x(), pos.y()):
                    nx, ny = rect.pixel_to_norm(pos.x(), pos.y())
                    self._direct_press_norm = (nx, ny)
                    self._tap_indicator_norm = (nx, ny)
                    self._tap_clear_timer.start()
                    self.update()
                    event.accept()
                    return

        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()

        if self._edit_mode and self._dragging_node_id:
            rect = self._compute_video_rect()
            nx, ny = rect.pixel_to_norm(pos.x(), pos.y())
            ox, oy = self._drag_offset_norm
            self._set_node_pos(
                self._dragging_node_id,
                max(0.01, min(0.99, nx + ox)),
                max(0.01, min(0.99, ny + oy)),
            )
            self.profileModified.emit()
            self.update()
            return

        if not self._edit_mode and self._mouse_locked:
            if self._using_win32_mouse_poll:
                # On Windows, _poll_locked_mouse_win32 reads exact physical pixels at 125 Hz!
                event.accept()
                return
            if self._ignoring_warp:
                self._ignoring_warp = False
                return
            rect = self._compute_video_rect()
            cx = int(rect.x + rect.width * 0.5)
            cy = int(rect.y + rect.height * 0.5)
            dx = pos.x() - cx
            dy = pos.y() - cy
            if abs(dx) >= 1.0 or abs(dy) >= 1.0:
                self._engine.on_mouse_delta(dx, dy)
                if self._demo_mode and self._profile.aim:
                    self._demo_aim_offset -= QPointF(
                        dx * 0.35 * self._profile.aim.sens_x,
                        dy * 0.35 * self._profile.aim.sens_y,
                    )
                    self.update()
                self._warp_cursor_to_center()
            return

        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._edit_mode:
            self._dragging_node_id = ""
            return
        if self._mouse_locked:
            btn_name = qt_mouse_button_to_name(event.button())
            if btn_name:
                self._engine.on_key_up(btn_name)
                self.update()
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._direct_press_norm is not None:
            nx1, ny1 = self._direct_press_norm
            self._direct_press_norm = None
            rect = self._compute_video_rect()
            pos = event.position()
            nx2, ny2 = rect.pixel_to_norm(pos.x(), pos.y())
            self._tap_indicator_norm = (nx2, ny2)
            self._tap_clear_timer.start()
            self.update()
            self.directTouchStrokeRequested.emit(nx1, ny1, nx2, ny2)
            if math.hypot(nx2 - nx1, ny2 - ny1) < 0.025:
                self.directTouchRequested.emit(nx2, ny2)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not self._edit_mode:
            wname = qt_wheel_to_name(event)
            if wname and self._engine.on_key_down(wname):
                self._engine.on_key_up(wname)
                event.accept()
                return
        super().wheelEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key_name = qt_key_to_name(event.key())

        if event.isAutoRepeat():
            # Never drop a held WASD/hold key if a prior synthetic release cleared it
            if (
                not self._edit_mode
                and key_name
                and self._is_continuous_key(key_name)
                and key_name not in self._engine.get_pressed_keys_snapshot()
            ):
                if self._engine.on_key_down(key_name):
                    self.update()
            event.accept()
            return

        if self._edit_mode:
            if event.key() == Qt.Key.Key_Delete and self._selected_node_id:
                if self._profile.remove_node(self._selected_node_id):
                    self.select_node("")
                    self.profileModified.emit()
                event.accept()
                return
            super().keyPressEvent(event)
            return

        # Play Mode
        if event.key() == Qt.Key.Key_Escape and self._mouse_locked:
            self.set_mouse_locked(False)
            event.accept()
            return

        toggle_key = self._profile.aim.toggle_key if self._profile.aim else "`"
        if key_name and key_name == toggle_key:
            self.set_mouse_locked(not self._mouse_locked)
            event.accept()
            return

        if key_name and self._engine.on_key_down(key_name):
            self.update()
            event.accept()
            return

        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if event.isAutoRepeat():
            event.accept()
            return
        if not self._edit_mode:
            key_name = qt_key_to_name(event.key())
            if key_name:
                # Ignore synthetic WM_KEYUP injected by UniKey/EVKey while physical key is still held!
                if self._is_continuous_key(key_name) and is_key_physically_down(key_name) is True:
                    event.accept()
                    return
                if self._engine.on_key_up(key_name):
                    self.update()
                    event.accept()
                    return
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event) -> None:
        if self._mouse_locked:
            self.set_mouse_locked(False)
        else:
            self._engine.release_all()
        super().focusOutEvent(event)

    def _show_edit_context_menu(self, global_pos: QPoint, px: float, py: float) -> None:
        rect = self._compute_video_rect()
        nx, ny = rect.pixel_to_norm(px, py)
        hit_id = self._hit_test(px, py)
        menu = QMenu(self)
        act_add_key = menu.addAction("+ Thêm nút phím tại đây")
        act_add_joy = menu.addAction("+ Đặt cụm WASD tại đây")
        act_add_aim = menu.addAction("+ Đặt tâm lia chuột tại đây")
        act_del = None
        if hit_id:
            menu.addSeparator()
            act_del = menu.addAction("Xóa nút này")

        chosen = menu.exec(global_pos)
        if chosen == act_add_key:
            self.add_key_at(nx, ny, key="V")
        elif chosen == act_add_joy:
            self.ensure_joystick_at(nx, ny)
        elif chosen == act_add_aim:
            self.ensure_aim_at(nx, ny)
        elif act_del is not None and chosen == act_del:
            self._profile.remove_node(hit_id)
            self.select_node("")
            self.profileModified.emit()

    def _get_node_pos(self, node_id: str) -> Tuple[float, float]:
        if self._profile.joystick and self._profile.joystick.id == node_id:
            return self._profile.joystick.x, self._profile.joystick.y
        if self._profile.aim and self._profile.aim.id == node_id:
            return self._profile.aim.x, self._profile.aim.y
        node = self._profile.find_key_node(node_id)
        if node:
            return node.x, node.y
        return 0.5, 0.5

    def _set_node_pos(self, node_id: str, nx: float, ny: float) -> None:
        if self._profile.joystick and self._profile.joystick.id == node_id:
            self._profile.joystick.x = nx
            self._profile.joystick.y = ny
            return
        if self._profile.aim and self._profile.aim.id == node_id:
            self._profile.aim.x = nx
            self._profile.aim.y = ny
            return
        node = self._profile.find_key_node(node_id)
        if node:
            node.x = nx
            node.y = ny
