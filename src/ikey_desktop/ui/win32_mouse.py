"""Windows 11 Win32 cursor clipping and hardware keyboard polling helpers.

Using ``GetAsyncKeyState`` on Windows avoids Vietnamese IME (UniKey / EVKey / Telex)
and OS auto-repeat injecting synthetic WM_KEYUP events that cut off held WASD keys
after ~500 ms!
"""

from __future__ import annotations

import ctypes
import platform
from typing import Dict, Iterable, Optional, Set, Tuple


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_long),
        ("y", ctypes.c_long),
    ]


_WIN32_VK_MAP: Dict[str, int] = {
    "LMB": 0x01,
    "RMB": 0x02,
    "MMB": 0x04,
    "X1": 0x05,
    "X2": 0x06,
    "Backspace": 0x08,
    "Tab": 0x09,
    "Enter": 0x0D,
    "Shift": 0x10,
    "Ctrl": 0x11,
    "Alt": 0x12,
    "RightAlt": 0xA5,
    "CapsLock": 0x14,
    "Esc": 0x1B,
    "Space": 0x20,
    "Left": 0x25,
    "Up": 0x26,
    "Right": 0x27,
    "Down": 0x28,
    "Delete": 0x2E,
    "`": 0xC0,
    "-": 0xBD,
    "=": 0xBB,
    "[": 0xDB,
    "]": 0xDD,
    "\\": 0xDC,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
}

for _ch in range(ord("A"), ord("Z") + 1):
    _WIN32_VK_MAP[chr(_ch)] = _ch
for _ch in range(ord("0"), ord("9") + 1):
    _WIN32_VK_MAP[chr(_ch)] = _ch
for _fn in range(1, 13):
    _WIN32_VK_MAP[f"F{_fn}"] = 0x6F + _fn

_IS_WINDOWS = platform.system() == "Windows"


def key_name_to_vk(key_name: str) -> Optional[int]:
    """Map canonical iKeyDesktop key name to Win32 Virtual-Key code."""
    return _WIN32_VK_MAP.get(key_name)


def is_key_physically_down(key_name: str) -> Optional[bool]:
    """Return physical key state via Win32 GetAsyncKeyState, or None on non-Windows/unknown key."""
    if not _IS_WINDOWS:
        return None
    vk = _WIN32_VK_MAP.get(key_name)
    if vk is None:
        return None
    try:
        return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)
    except Exception:
        return None


def poll_physical_keys(key_names: Iterable[str]) -> Optional[Set[str]]:
    """Poll hardware down state for a set of canonical key names on Windows.

    Returns ``None`` on non-Windows platforms so callers fall back to Qt key events.
    """
    if not _IS_WINDOWS:
        return None
    try:
        get_state = ctypes.windll.user32.GetAsyncKeyState
    except Exception:
        return None
    down: Set[str] = set()
    for name in key_names:
        vk = _WIN32_VK_MAP.get(name)
        if vk is not None and (get_state(vk) & 0x8000):
            down.add(name)
    return down


def is_windows() -> bool:
    return _IS_WINDOWS


def get_cursor_pos() -> Optional[Tuple[int, int]]:
    """Read physical screen cursor coordinates via Win32 GetCursorPos (immune to DPI mismatch)."""
    if not _IS_WINDOWS:
        return None
    try:
        pt = _POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            return int(pt.x), int(pt.y)
    except Exception:
        pass
    return None


def set_cursor_pos(x: int, y: int) -> bool:
    """Move cursor to exact physical screen coordinates via Win32 SetCursorPos."""
    if not _IS_WINDOWS:
        return False
    try:
        return bool(ctypes.windll.user32.SetCursorPos(int(x), int(y)))
    except Exception:
        return False


def get_window_physical_rect(hwnd: int) -> Optional[Tuple[int, int, int, int]]:
    """Return physical screen bounds (left, top, right, bottom) for a native HWND."""
    if not _IS_WINDOWS or not hwnd:
        return None
    try:
        rect = _RECT()
        if ctypes.windll.user32.GetWindowRect(ctypes.c_void_p(int(hwnd)), ctypes.byref(rect)):
            return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    except Exception:
        pass
    return None


def get_client_physical_rect(hwnd: int) -> Optional[Tuple[int, int, int, int]]:
    """Return exact physical screen bounds of a window's client area via GetClientRect + ClientToScreen."""
    if not _IS_WINDOWS or not hwnd:
        return None
    try:
        h = ctypes.c_void_p(int(hwnd))
        crect = _RECT()
        if not ctypes.windll.user32.GetClientRect(h, ctypes.byref(crect)):
            return None
        tl = _POINT(crect.left, crect.top)
        br = _POINT(crect.right, crect.bottom)
        if not ctypes.windll.user32.ClientToScreen(h, ctypes.byref(tl)):
            return None
        if not ctypes.windll.user32.ClientToScreen(h, ctypes.byref(br)):
            return None
        return int(tl.x), int(tl.y), int(br.x), int(br.y)
    except Exception:
        pass
    return None


def clip_cursor_to_screen_rect(left: int, top: int, right: int, bottom: int) -> bool:
    """Confine OS cursor to a global screen rectangle on Windows so clicks never escape the canvas."""
    if not _IS_WINDOWS:
        return False
    try:
        rect = _RECT(int(left), int(top), int(right), int(bottom))
        return bool(ctypes.windll.user32.ClipCursor(ctypes.byref(rect)))
    except Exception:
        return False


def release_cursor_clip() -> bool:
    """Release OS cursor confinement on Windows."""
    if not _IS_WINDOWS:
        return False
    try:
        return bool(ctypes.windll.user32.ClipCursor(None))
    except Exception:
        return False
