"""Windows 11 Win32 cursor clipping helper for reliable FPS mouse-look locking."""

from __future__ import annotations

import ctypes
import platform


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


def clip_cursor_to_screen_rect(left: int, top: int, right: int, bottom: int) -> bool:
    """Confine OS cursor to a global screen rectangle on Windows so clicks never escape the canvas."""
    if platform.system() != "Windows":
        return False
    try:
        rect = _RECT(int(left), int(top), int(right), int(bottom))
        return bool(ctypes.windll.user32.ClipCursor(ctypes.byref(rect)))
    except Exception:
        return False


def release_cursor_clip() -> bool:
    """Release OS cursor confinement on Windows."""
    if platform.system() != "Windows":
        return False
    try:
        return bool(ctypes.windll.user32.ClipCursor(None))
    except Exception:
        return False
