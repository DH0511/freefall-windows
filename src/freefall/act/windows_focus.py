"""Leave the Freefall console or desktop UI before screen capture / actions.

The launcher is a console (often Windows Terminal), and ``freefall app`` is a
Chromium ``--app`` window ("Freefall 桌面").  After the user presses Enter or
clicks Allow, Freefall's own window would otherwise still be foreground, so
the next frame or keyboard/click injection would hit Freefall itself instead
of the app the user is working in.
"""

from __future__ import annotations

import os
import sys
import time

GW_HWNDNEXT = 2
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
SW_HIDE = 0
SW_SHOW = 5
SW_MINIMIZE = 6
SW_RESTORE = 9
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010

_SHELL_CLASSES = frozenset(
    {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
)
_CONSOLE_CLASSES = frozenset(
    {"ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS"}
)


def _user32():
    import ctypes
    from ctypes import wintypes

    u = ctypes.WinDLL("user32", use_last_error=True)
    u.GetForegroundWindow.restype = wintypes.HWND
    u.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    u.GetWindow.restype = wintypes.HWND
    u.IsWindow.argtypes = [wintypes.HWND]
    u.IsWindow.restype = wintypes.BOOL
    u.IsWindowVisible.argtypes = [wintypes.HWND]
    u.IsWindowVisible.restype = wintypes.BOOL
    u.IsIconic.argtypes = [wintypes.HWND]
    u.IsIconic.restype = wintypes.BOOL
    u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.GetClassNameW.restype = ctypes.c_int
    u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    u.GetWindowTextLengthW.restype = ctypes.c_int
    u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.GetWindowTextW.restype = ctypes.c_int
    u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    u.GetWindowLongW.restype = wintypes.LONG
    u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    u.ShowWindow.restype = wintypes.BOOL
    u.SetForegroundWindow.argtypes = [wintypes.HWND]
    u.SetForegroundWindow.restype = wintypes.BOOL
    u.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    u.SetWindowPos.restype = wintypes.BOOL
    return ctypes, wintypes, u


def _class_name(ctypes_mod, u, hwnd) -> str:
    buf = ctypes_mod.create_unicode_buffer(128)
    u.GetClassNameW(hwnd, buf, 128)
    return buf.value


def _window_title(ctypes_mod, u, hwnd) -> str:
    length = u.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes_mod.create_unicode_buffer(length + 1)
    u.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _is_candidate_target(ctypes_mod, u, hwnd, exclude_title: str = "") -> bool:
    if not hwnd or not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd):
        return False
    cls = _class_name(ctypes_mod, u, hwnd)
    if cls in _SHELL_CLASSES:
        return False
    exstyle = int(u.GetWindowLongW(hwnd, GWL_EXSTYLE))
    if exstyle & (WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE):
        return False
    title = _window_title(ctypes_mod, u, hwnd)
    if not title:
        return False
    if exclude_title and exclude_title in title:
        return False
    return True


def _next_target_window(ctypes_mod, u, start_hwnd, exclude_title: str = "") -> int | None:
    nxt = u.GetWindow(start_hwnd, GW_HWNDNEXT)
    while nxt:
        if _is_candidate_target(ctypes_mod, u, nxt, exclude_title=exclude_title):
            return int(nxt)
        nxt = u.GetWindow(nxt, GW_HWNDNEXT)
    return None


def release_console() -> bool:
    """Minimise the console that is in front; return whether we did it.

    This is intentionally conservative: it only acts for a Windows console or
    Windows Terminal class, and only when that window is actually foreground.
    Maximised underlying windows are activated directly without SW_RESTORE so
    they are never shrunk out of their maximised state.
    Set FREEFALL_NO_FOCUS_RELEASE=1 to disable it for scripted use.
    """
    if sys.platform != "win32" or os.environ.get("FREEFALL_NO_FOCUS_RELEASE") == "1":
        return False
    try:
        ctypes_mod, _wintypes, u = _user32()
        hwnd = u.GetForegroundWindow()
        if not hwnd:
            return False
        if _class_name(ctypes_mod, u, hwnd) not in _CONSOLE_CLASSES:
            return False
        nxt = _next_target_window(ctypes_mod, u, hwnd)
        u.ShowWindow(hwnd, SW_MINIMIZE)
        time.sleep(0.06)
        if nxt:
            # nxt is guaranteed non-iconic; never call SW_RESTORE (9) on a
            # maximised window or Windows will un-maximise it.
            u.SetForegroundWindow(nxt)
        return True
    except Exception:
        # Focus is a convenience; it must never stop a task from starting.
        return False


def capture_target_window(desktop_title: str = "Freefall 桌面") -> int | None:
    """Record the real target HWND before Freefall's desktop UI takes focus."""
    if sys.platform != "win32" or os.environ.get("FREEFALL_NO_FOCUS_RELEASE") == "1":
        return None
    try:
        ctypes_mod, _wintypes, u = _user32()
        fg = u.GetForegroundWindow()
        if not fg:
            return None
        if _is_candidate_target(ctypes_mod, u, fg, exclude_title=desktop_title):
            return int(fg)
        return _next_target_window(ctypes_mod, u, fg, exclude_title=desktop_title)
    except Exception:
        return None


def present_desktop_window(desktop_title: str = "Freefall 桌面") -> bool:
    """Bring the Freefall desktop window forward when a confirmation needs attention."""
    if sys.platform != "win32" or os.environ.get("FREEFALL_NO_FOCUS_RELEASE") == "1":
        return False
    try:
        ctypes_mod, wintypes, u = _user32()
        enum_proc = ctypes_mod.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        found: list[int] = []
        hidden_exact: list[int] = []

        def visit(hwnd, _lparam):
            title = _window_title(ctypes_mod, u, hwnd)
            if not title:
                return True
            if u.IsWindowVisible(hwnd) and desktop_title in title:
                found.append(int(hwnd))
                return False
            if title.strip() == desktop_title:
                hidden_exact.append(int(hwnd))
            return True

        cb = enum_proc(visit)
        u.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
        u.EnumWindows.restype = wintypes.BOOL
        u.EnumWindows(cb, 0)
        targets = found or hidden_exact
        if not targets:
            return False
        dhwnd = targets[0]
        if not u.IsWindowVisible(dhwnd):
            u.ShowWindow(dhwnd, SW_SHOW)
        if u.IsIconic(dhwnd):
            u.ShowWindow(dhwnd, SW_RESTORE)
        u.SetForegroundWindow(dhwnd)
        return True
    except Exception:
        return False


def desktop_is_foreground(desktop_title: str = "Freefall 桌面") -> bool:
    """Whether the Freefall desktop window currently owns the foreground."""
    if sys.platform != "win32" or os.environ.get("FREEFALL_NO_FOCUS_RELEASE") == "1":
        return False
    try:
        ctypes_mod, _wintypes, u = _user32()
        fg = u.GetForegroundWindow()
        return bool(fg and desktop_title in _window_title(ctypes_mod, u, fg))
    except Exception:
        return False


def yield_desktop_window(
    target_hwnd: int | None = None,
    desktop_title: str = "Freefall 桌面",
    *,
    hide: bool = False,
) -> bool:
    """Send Freefall's desktop window behind (or hide to tray) and restore target focus."""
    if sys.platform != "win32" or os.environ.get("FREEFALL_NO_FOCUS_RELEASE") == "1":
        return False
    try:
        ctypes_mod, wintypes, u = _user32()
        fg = u.GetForegroundWindow()
        dest = None
        if target_hwnd and u.IsWindow(target_hwnd) and u.IsWindowVisible(target_hwnd):
            dest = int(target_hwnd)
        elif fg:
            dest = _next_target_window(ctypes_mod, u, fg, exclude_title=desktop_title)
        if fg and desktop_title in _window_title(ctypes_mod, u, fg):
            if hide:
                u.ShowWindow(fg, SW_HIDE)
            else:
                # Push the desktop UI to the bottom of Z-order without minimising
                # so it never occludes clicks on the target window underneath.
                u.SetWindowPos(
                    fg, wintypes.HWND(1), 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
                )
        if dest:
            if u.IsIconic(dest):
                u.ShowWindow(dest, SW_RESTORE)
            u.SetForegroundWindow(dest)
            time.sleep(0.06)
            return True
        return False
    except Exception:
        return False
