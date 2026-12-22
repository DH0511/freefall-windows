"""Auto-ROI: frame the foreground window, with a calm full-screen fallback."""

from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import dataclass

from ..types import Frame
from .viewport import crop_to_viewport


@dataclass(frozen=True)
class WindowRect:
    left: int
    top: int
    right: int
    bottom: int
    title: str = ""

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top


def _round_out(rect: tuple[int, int, int, int], full_w: int, full_h: int, step: int = 8) -> tuple[int, int, int, int]:
    x, y, w, h = rect
    left = max(0, (x // step) * step)
    top = max(0, (y // step) * step)
    right = min(full_w, ((x + w + step - 1) // step) * step)
    bottom = min(full_h, ((y + h + step - 1) // step) * step)
    return left, top, right - left, bottom - top


def choose_roi(
    frame_w: int,
    frame_h: int,
    foreground: tuple[int, int, int, int] | None,
    previous: tuple[int, int, int, int] | None = None,
    *,
    padding: int = 24,
    max_fraction: float = 0.66,
) -> tuple[int, int, int, int] | None:
    """Return a padded foreground crop, or None to keep the full screen.

    Tiny, maximised or invalid foreground rectangles fall back to the full
    frame. ``previous`` adds a little hysteresis when the same window is
    still active, avoiding a crop that jitters every frame.
    """
    if not foreground or frame_w <= 0 or frame_h <= 0:
        return None
    x, y, w, h = foreground
    if w < 64 or h < 48:
        return None
    if previous:
        px, py, pw, ph = previous
        # Only inherit the previous box while its centre is still inside the
        # new foreground (same window, slightly moved/resized).
        cx, cy = x + w / 2, y + h / 2
        if px <= cx < px + pw and py <= cy < py + ph:
            left, top = min(x, px), min(y, py)
            right, bottom = max(x + w, px + pw), max(y + h, py + ph)
            x, y, w, h = left, top, right - left, bottom - top
    left = max(0, x - padding)
    top = max(0, y - padding)
    right = min(frame_w, x + w + padding)
    bottom = min(frame_h, y + h + padding)
    rect = _round_out((left, top, right - left, bottom - top), frame_w, frame_h)
    if rect[2] * rect[3] >= frame_w * frame_h * max_fraction:
        return None
    if rect[2] < 160 or rect[3] < 120:
        return None
    return rect


def active_window_rect(*, exclude_pid: int | None = None) -> WindowRect | None:
    """Foreground top-level window rectangle, or None off Windows/for shell UI."""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        hwnd = user32.GetForegroundWindow()
        if not hwnd or user32.IsIconic(ctypes.c_void_p(hwnd)):
            return None
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
        if exclude_pid is not None and pid.value == exclude_pid:
            return None
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(ctypes.c_void_p(hwnd), buf, len(buf))
        title = buf.value.strip()
        if not title:
            return None
        cls = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(ctypes.c_void_p(hwnd), cls, len(cls))
        if cls.value in {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}:
            return None
        # Cloaked UWP apps are invisible: never crop the model to a ghost.
        try:
            cloaked = ctypes.c_int()
            dwmapi = ctypes.windll.dwmapi
            if dwmapi.DwmGetWindowAttribute(ctypes.c_void_p(hwnd), 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 and cloaked.value:
                return None
        except Exception:
            pass

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        rc = RECT()
        if not user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rc)):
            return None
        return WindowRect(rc.left, rc.top, rc.right, rc.bottom, title)
    except Exception:
        return None


def foreground_crop(
    frame: Frame,
    *,
    previous: tuple[int, int, int, int] | None = None,
    exclude_pid: int | None = None,
) -> tuple[Frame, dict | None, WindowRect | None]:
    """Crop ``frame`` around the foreground window; fail open to the full frame."""
    win = active_window_rect(exclude_pid=os.getpid() if exclude_pid is None else exclude_pid)
    if win is None or frame.display is None:
        return frame, None, win
    d = frame.display
    if not d.width_pt or not d.height_pt:
        return frame, None, win
    sx, sy = frame.width / float(d.width_pt), frame.height / float(d.height_pt)
    rect = (int((win.left - d.x) * sx), int((win.top - d.y) * sy), int(win.width * sx), int(win.height * sy))
    picked = choose_roi(frame.width, frame.height, rect, previous)
    if picked is None:
        return frame, None, win
    return crop_to_viewport(frame, picked), picked, win
