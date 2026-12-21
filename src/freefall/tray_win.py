"""Optional Windows notification-area helper for a running CLI task.

It is stdlib-only (ctypes) because the bundled Python has no GUI toolkit.
The icon stays alive alongside a ``freefall run --tray`` session. Right-click
it to signal the same in-process emergency stop as the keyboard shortcut, or to
close only the tray icon. An idle ``freefall tray`` also offers Start Live in
a new console (with its own consent prompt and tray). The CLI terminates this
helper when the run ends.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Callable

WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
WM_NULL = 0x0000
WM_CONTEXTMENU = 0x007B
WM_APP = 0x8000
WM_TRAY = WM_APP + 0x41
WM_RBUTTONUP = 0x0205
WM_LBUTTONUP = 0x0202
WM_HOTKEY = 0x0312

NIM_ADD = 0x00000000
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

MF_STRING = 0x0000
MF_GRAYED = 0x0001
MF_SEPARATOR = 0x0800
TPM_RIGHTBUTTON = 0x0002

ID_STATUS = 0x5101
ID_STOP = 0x5102
ID_EXIT = 0x5103
ID_START = 0x5104
ID_DESKTOP_TOGGLE = 0x5105
HOTKEY_ID = 0x5106

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

_HOTKEY_MODS = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "shift": MOD_SHIFT,
    "alt": MOD_ALT,
    "win": MOD_WIN,
    "windows": MOD_WIN,
}
_HOTKEY_VK = {
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
}

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(
    LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HANDLE),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HANDLE),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HANDLE),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wintypes.HANDLE),
    ]


def _send_stop_hotkey() -> None:
    """Wake Freefall's input monitor through its session-local named event.

    Never synthesize the global hotkey: if another program owns it, or the
    hotkey is unavailable, injected keys would leak into the foreground app.
    """
    from .act.interrupt_win import signal_stop_event

    signal_stop_event()


def _live_command() -> list[str]:
    """The command for a fresh console running a real voice + screen Live session."""
    return [sys.executable, "-I", "-B", "-m", "freefall.cli", "live", "--tray"]


def _spawn_live() -> bool:
    """Open a new console for Live; the console asks for consent before capture."""
    try:
        subprocess.Popen(_live_command(), creationflags=subprocess.CREATE_NEW_CONSOLE)
        return True
    except Exception as exc:
        print(f"could not start Freefall Live: {exc}", file=sys.stderr)
        return False


def parse_summon_hotkey(spec: str) -> tuple[int, int] | None:
    """Parse ``Ctrl+Shift+Space`` into Win32 RegisterHotKey (modifiers, vk).

    Empty is the explicit disabled setting. An invalid or modifier-less
    shortcut is ignored rather than taking over a common key globally.
    Named keys supported include A-Z, 0-9, F1-F24 and the common navigation
    keys used above (space, enter, tab, esc, arrows, ...).
    """
    parts = [part for part in str(spec or "").replace(" ", "").lower().split("+")]
    if not parts or any(not part for part in parts) or len(parts) < 2:
        return None
    mods = 0
    for part in parts[:-1]:
        code = _HOTKEY_MODS.get(part)
        if code is None:
            return None
        mods |= code
    key = parts[-1]
    vk = _HOTKEY_VK.get(key)
    if vk is None:
        if len(key) == 1 and key.isascii() and key.isalnum():
            vk = ord(key.upper())
        elif len(key) in (2, 3) and key[0] == "f" and key[1:].isdigit():
            number = int(key[1:])
            if 1 <= number <= 24:
                vk = 0x70 + number - 1
    if not mods or vk is None:
        return None
    return mods, vk


def _hotkey_label(spec: str) -> str:
    labels = {
        "ctrl": "Ctrl", "control": "Ctrl", "shift": "Shift",
        "alt": "Alt", "win": "Win", "windows": "Win",
        "space": "Space", "esc": "Esc", "escape": "Esc",
        "enter": "Enter", "return": "Enter", "tab": "Tab",
        "backspace": "Backspace", "delete": "Delete", "insert": "Insert",
        "home": "Home", "end": "End", "pageup": "PageUp",
        "pagedown": "PageDown", "up": "Up", "down": "Down",
        "left": "Left", "right": "Right",
    }
    parts = [part for part in str(spec or "").replace(" ", "").split("+") if part]
    return "+".join(labels.get(part.lower(), part.upper()) for part in parts)


def _register_summon_hotkey(user32, hwnd: int, spec: str) -> bool:
    """Register the optional summon hotkey; failure never kills the tray."""
    parsed = parse_summon_hotkey(spec)
    if parsed is None:
        if str(spec or "").strip():
            print(
                f"tray: ignoring invalid summon hotkey {spec!r}; use e.g. ctrl+shift+space",
                file=sys.stderr,
                flush=True,
            )
        return False
    modifiers, vk = parsed
    try:
        ok = bool(user32.RegisterHotKey(hwnd, HOTKEY_ID, modifiers | MOD_NOREPEAT, vk))
    except Exception as exc:
        print(f"tray: summon hotkey unavailable: {exc}; tray icon still works", file=sys.stderr, flush=True)
        return False
    if not ok:
        print(
            f"tray: global hotkey {spec!r} is unavailable (already used or blocked); "
            "tray icon still works",
            file=sys.stderr,
            flush=True,
        )
    return ok


class DesktopWindowToggle:
    """Ctrl+Shift+Space state: show the desktop UI or tuck it behind the target."""

    def __init__(self) -> None:
        self.target_hwnd: int | None = None
        self.visible = False

    def __call__(self) -> bool:
        from .act import windows_focus

        try:
            if windows_focus.desktop_is_foreground():
                windows_focus.yield_desktop_window(self.target_hwnd)
                self.visible = False
                return False
            target = windows_focus.capture_target_window()
            if target:
                self.target_hwnd = target
            self.visible = bool(windows_focus.present_desktop_window())
            return self.visible
        except Exception:
            return self.visible


def _run(
    idle: bool = False,
    *,
    on_toggle: Callable[[], object] | None = None,
    on_exit: Callable[[], object] | None = None,
    summon_hotkey: str = "",
) -> int:
    if sys.platform != "win32":
        print("the tray icon is available on Windows only", file=sys.stderr)
        return 2
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    user32.DefWindowProcW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.DefWindowProcW.restype = LRESULT
    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = wintypes.ATOM
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HANDLE,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.GetMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
    ]
    user32.GetMessageW.restype = ctypes.c_int
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = LRESULT
    user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
    user32.LoadIconW.restype = wintypes.HANDLE
    user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.CreatePopupMenu.restype = wintypes.HANDLE
    user32.AppendMenuW.argtypes = [
        wintypes.HANDLE,
        wintypes.UINT,
        ctypes.c_size_t,
        wintypes.LPCWSTR,
    ]
    user32.AppendMenuW.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.TrackPopupMenu.argtypes = [
        wintypes.HANDLE,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.LPVOID,
    ]
    user32.TrackPopupMenu.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.RegisterHotKey.argtypes = [
        wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT
    ]
    user32.RegisterHotKey.restype = wintypes.BOOL
    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.UnregisterHotKey.restype = wintypes.BOOL
    shell32.Shell_NotifyIconW.argtypes = [
        wintypes.DWORD,
        ctypes.POINTER(NOTIFYICONDATAW),
    ]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL

    hotkey_ok = False
    class_name = "FreefallCliTrayWindow" if on_toggle is None else "FreefallDesktopTrayWindow"
    hinstance = kernel32.GetModuleHandleW(None)
    def window_proc(hwnd, msg, wparam, lparam):
        if msg == WM_TRAY:
            event = int(lparam) & 0xFFFF
            if event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                point = wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(point))
                user32.SetForegroundWindow(hwnd)
                user32.TrackPopupMenu(
                    hmenu, TPM_RIGHTBUTTON, point.x, point.y, 0, hwnd, None
                )
                user32.PostMessageW(hwnd, WM_NULL, 0, 0)
            elif event == WM_LBUTTONUP and on_toggle is not None:
                try:
                    on_toggle()
                except Exception:
                    pass
            return 0
        if msg == WM_HOTKEY and int(wparam) == HOTKEY_ID and on_toggle is not None:
            try:
                on_toggle()
            except Exception:
                pass
            return 0
        if msg == WM_COMMAND:
            command = int(wparam) & 0xFFFF
            if command == ID_STOP:
                try:
                    _send_stop_hotkey()
                except Exception:
                    pass
            elif command == ID_START and idle:
                # Live has its own tray. Hand over only after the new console
                # was actually created, otherwise keep this ready icon alive.
                if _spawn_live():
                    user32.DestroyWindow(hwnd)
            elif command == ID_DESKTOP_TOGGLE and on_toggle is not None:
                try:
                    on_toggle()
                except Exception:
                    pass
            elif command == ID_EXIT:
                if on_exit is not None:
                    try:
                        on_exit()
                    except Exception:
                        pass
                user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            if hotkey_ok:
                try:
                    user32.UnregisterHotKey(hwnd, HOTKEY_ID)
                except Exception:
                    pass
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    proc = WNDPROC(window_proc)
    wc = WNDCLASSW()
    wc.lpfnWndProc = proc
    wc.hInstance = hinstance
    # Prefer the named Freefall icon shipped beside brain\ in the install
    # folder; a source checkout or a stripped copy still gets a usable icon.
    icon_path = Path(sys.executable).resolve().parents[2] / "freefall.ico"
    hicon = None
    if icon_path.is_file():
        hicon = user32.LoadImageW(None, str(icon_path), 1, 0, 0, 0x10)
    wc.hIcon = hicon or user32.LoadIconW(None, 32512)
    wc.lpszClassName = class_name
    atom = user32.RegisterClassW(ctypes.byref(wc))
    if not atom:
        return 1
    hwnd = user32.CreateWindowExW(
        0, class_name, "Freefall", 0, 0, 0, 0, 0, None, None, hinstance, None
    )
    if not hwnd:
        return 1
    if on_toggle is not None and summon_hotkey:
        hotkey_ok = _register_summon_hotkey(user32, hwnd, summon_hotkey)
    hmenu = user32.CreatePopupMenu()
    if on_toggle is not None:
        user32.AppendMenuW(
            hmenu, MF_STRING | MF_GRAYED, ID_STATUS, "Freefall desktop is ready"
        )
        toggle_label = f"显示 / 隐藏 Freefall 桌面 ({_hotkey_label(summon_hotkey)})"
        user32.AppendMenuW(hmenu, MF_STRING, ID_DESKTOP_TOGGLE, toggle_label)
        user32.AppendMenuW(
            hmenu, MF_STRING, ID_STOP, "立即急停当前任务 (Ctrl+Alt+Shift+Q)"
        )
        user32.AppendMenuW(hmenu, 0, 0, None)
        user32.AppendMenuW(hmenu, MF_STRING, ID_EXIT, "彻底退出 Freefall")
    else:
        status_text = "Freefall is ready (no task running)" if idle else "Freefall is running"
        user32.AppendMenuW(hmenu, MF_STRING | MF_GRAYED, ID_STATUS, status_text)
        if idle:
            user32.AppendMenuW(hmenu, MF_STRING, ID_START, "Start Live (voice + screen)")
        user32.AppendMenuW(hmenu, MF_STRING, ID_STOP, "Stop now  (Ctrl+Alt+Shift+Q)")
        user32.AppendMenuW(hmenu, 0, 0, None)
        user32.AppendMenuW(hmenu, MF_STRING, ID_EXIT, "Close tray icon")
    data = NOTIFYICONDATAW()
    data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
    data.hWnd = hwnd
    data.uID = 1
    data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
    data.uCallbackMessage = WM_TRAY
    data.hIcon = wc.hIcon
    if on_toggle is not None:
        data.szTip = "Freefall 桌面 - 左键显示/隐藏，右键菜单"
    else:
        data.szTip = "Freefall is ready - right-click to start Live or close" if idle else "Freefall is running - right-click to stop"
    if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(data)):
        user32.DestroyWindow(hwnd)
        return 1
    msg = wintypes.MSG()
    try:
        while True:
            got = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if got == -1:
                return 1
            if got == 0:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    finally:
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(_run())
