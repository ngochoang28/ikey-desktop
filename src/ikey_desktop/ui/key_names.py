"""Canonical keyboard/mouse binding names and interactive Qt6 KeyCaptureButton."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeyEvent, QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QPushButton


_SPECIAL_KEY_NAMES = {
    Qt.Key.Key_Space: "Space",
    Qt.Key.Key_Tab: "Tab",
    Qt.Key.Key_Backtab: "Tab",
    Qt.Key.Key_Return: "Enter",
    Qt.Key.Key_Enter: "Enter",
    Qt.Key.Key_Escape: "Esc",
    Qt.Key.Key_Backspace: "Backspace",
    Qt.Key.Key_Delete: "Delete",
    Qt.Key.Key_Shift: "Shift",
    Qt.Key.Key_Control: "Ctrl",
    Qt.Key.Key_Alt: "Alt",
    Qt.Key.Key_AltGr: "RightAlt",
    Qt.Key.Key_CapsLock: "CapsLock",
    Qt.Key.Key_QuoteLeft: "`",
    Qt.Key.Key_AsciiTilde: "`",
    Qt.Key.Key_Up: "Up",
    Qt.Key.Key_Down: "Down",
    Qt.Key.Key_Left: "Left",
    Qt.Key.Key_Right: "Right",
    Qt.Key.Key_Minus: "-",
    Qt.Key.Key_Equal: "=",
    Qt.Key.Key_BracketLeft: "[",
    Qt.Key.Key_BracketRight: "]",
    Qt.Key.Key_Backslash: "\\",
    Qt.Key.Key_Semicolon: ";",
    Qt.Key.Key_Apostrophe: "'",
    Qt.Key.Key_Comma: ",",
    Qt.Key.Key_Period: ".",
    Qt.Key.Key_Slash: "/",
}

for _i in range(1, 13):
    _key_enum = getattr(Qt.Key, f"Key_F{_i}", None)
    if _key_enum is not None:
        _SPECIAL_KEY_NAMES[_key_enum] = f"F{_i}"


def qt_key_to_name(key: int) -> Optional[str]:
    """Convert a Qt.Key integer code into a short canonical key string."""
    if key in _SPECIAL_KEY_NAMES:
        return _SPECIAL_KEY_NAMES[key]
    if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
        return chr(ord("A") + (key - Qt.Key.Key_A))
    if Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
        return chr(ord("0") + (key - Qt.Key.Key_0))
    return None


def qt_mouse_button_to_name(button: Qt.MouseButton) -> Optional[str]:
    """Convert a Qt mouse button into canonical binding strings (LMB, RMB, MMB, X1, X2)."""
    mapping = {
        Qt.MouseButton.LeftButton: "LMB",
        Qt.MouseButton.RightButton: "RMB",
        Qt.MouseButton.MiddleButton: "MMB",
        Qt.MouseButton.XButton1: "X1",
        Qt.MouseButton.XButton2: "X2",
    }
    return mapping.get(button)


def qt_wheel_to_name(event: QWheelEvent) -> Optional[str]:
    delta = event.angleDelta().y()
    if delta > 0:
        return "WheelUp"
    if delta < 0:
        return "WheelDown"
    return None


class KeyCaptureButton(QPushButton):
    """Button that captures the next keyboard key or mouse button when clicked."""

    keyCaptured = Signal(str)

    def __init__(self, initial_key: str = "", parent=None) -> None:
        super().__init__(initial_key or "Nhấn để gán phím…", parent)
        self._key_name = initial_key
        self._capturing = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clicked.connect(self._begin_capture)

    @property
    def key_name(self) -> str:
        return self._key_name

    def set_key_name(self, name: str) -> None:
        self._key_name = name
        self._capturing = False
        self.setText(name or "(Chưa gán)")

    def _begin_capture(self) -> None:
        self._capturing = True
        self.setText("Nhấn phím / nút chuột…")
        self.setFocus()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not self._capturing:
            super().keyPressEvent(event)
            return
        if event.key() == Qt.Key.Key_Escape:
            self.set_key_name(self._key_name)
            event.accept()
            return
        name = qt_key_to_name(event.key())
        if name:
            self.set_key_name(name)
            self.keyCaptured.emit(name)
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._capturing:
            name = qt_mouse_button_to_name(event.button())
            if name:
                self.set_key_name(name)
                self.keyCaptured.emit(name)
                event.accept()
                return
        super().mousePressEvent(event)

    def focusOutEvent(self, event) -> None:
        if self._capturing:
            self.set_key_name(self._key_name)
        super().focusOutEvent(event)
