"""Windows low-level input hooks: WH_KEYBOARD_LL + WH_MOUSE_LL (ctypes).

Listen-only: the hooks always call CallNextHookEx and never modify or block
events. Our own injected events carry OUR_TAG in dwExtraInfo and are ignored
by the shared UserInputMonitor.handle logic.
"""

from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes

from .._win32 import OUR_TAG

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_HOTKEY = 0x0312

# One emergency stop even when Freefall's terminal is not in front.
HOTKEY_ID = 0x4651  # "FQ"
HOTKEY_VK = 0x51  # Q
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
STOP_EVENT_NAME = "Local\\FreefallStop"

WM_QUIT = 0x0012

WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_MBUTTONDOWN = 0x0207
WM_MOUSEWHEEL = 0x020A
WM_XBUTTONDOWN = 0x020B
WM_MOUSEHWHEEL = 0x020E

LRESULT = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t

MOUSE_KINDS = {
    WM_MOUSEMOVE: "mouse_move",
    WM_LBUTTONDOWN: "mouse_down",
    WM_RBUTTONDOWN: "mouse_down",
    WM_MBUTTONDOWN: "mouse_down",
    WM_XBUTTONDOWN: "mouse_down",
    WM_MOUSEWHEEL: "scroll",
    WM_MOUSEHWHEEL: "scroll",
}


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


def key_event(wparam: int, info: KBDLLHOOKSTRUCT) -> tuple[str, int, bool] | None:
    """(kind, virtual-key code, tagged) for key-down events, else None."""
    if wparam not in (WM_KEYDOWN, WM_SYSKEYDOWN):
        return None
    return "key_down", int(info.vkCode), int(info.dwExtraInfo) == OUR_TAG


def mouse_event(wparam: int, info: MSLLHOOKSTRUCT) -> tuple[str, bool] | None:
    """(kind, tagged) for the mouse messages the tap cares about, else None."""
    kind = MOUSE_KINDS.get(wparam)
    if kind is None:
        return None
    return kind, int(info.dwExtraInfo) == OUR_TAG


def _api():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
    user32.SetWindowsHookExW.restype = wintypes.HANDLE
    user32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
    user32.UnhookWindowsHookEx.restype = wintypes.BOOL
    user32.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    user32.CallNextHookEx.restype = LRESULT
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = ctypes.c_int
    user32.PeekMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.UINT,
    ]
    user32.PeekMessageW.restype = wintypes.BOOL
    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostThreadMessageW.restype = wintypes.BOOL
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    user32.RegisterHotKey.restype = wintypes.BOOL
    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.UnregisterHotKey.restype = wintypes.BOOL
    kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.SetEvent.argtypes = [wintypes.HANDLE]
    kernel32.SetEvent.restype = wintypes.BOOL
    kernel32.ResetEvent.argtypes = [wintypes.HANDLE]
    kernel32.ResetEvent.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HANDLE
    return user32, kernel32


def signal_stop_event() -> None:
    """Wake every active Freefall input monitor without synthesizing a hotkey.

    The tray helper used to inject Ctrl+Alt+Shift+Q.  If another program owned
    that shortcut (or registration had failed), those synthetic keys leaked
    into the foreground app.  A session-local named event stays inside
    Freefall and wakes only its listeners.
    """
    _user32, kernel32 = _api()
    handle = kernel32.CreateEventW(None, True, False, STOP_EVENT_NAME)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not kernel32.SetEvent(handle):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.CloseHandle(handle)


def run_hook(monitor) -> None:
    """Install both hooks on the calling thread and pump messages until stopped."""
    user32, kernel32 = _api()
    msg = wintypes.MSG()
    # Create this thread's message queue before another thread can post WM_QUIT.
    user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)

    def keyboard_proc(n_code, wparam, lparam):
        if n_code >= 0:
            try:
                parsed = key_event(int(wparam), KBDLLHOOKSTRUCT.from_address(int(lparam)))
                if parsed:
                    kind, keycode, tagged = parsed
                    monitor.handle(kind, keycode, tagged)
            except Exception:
                pass
        return user32.CallNextHookEx(None, n_code, wparam, lparam)

    def mouse_proc(n_code, wparam, lparam):
        if n_code >= 0:
            try:
                info = MSLLHOOKSTRUCT.from_address(int(lparam))
                parsed = mouse_event(int(wparam), info)
                if parsed:
                    kind, tagged = parsed
                    # Real coordinates let UserInputMonitor ignore 1-3 px
                    # pointer jitter while still taking over on any real move.
                    monitor.handle(kind, None, tagged, x=int(info.pt.x), y=int(info.pt.y))
            except Exception:
                pass
        return user32.CallNextHookEx(None, n_code, wparam, lparam)

    kb_proc = HOOKPROC(keyboard_proc)
    mouse_proc_ref = HOOKPROC(mouse_proc)
    hmod = kernel32.GetModuleHandleW(None)
    h_keyboard = user32.SetWindowsHookExW(WH_KEYBOARD_LL, kb_proc, hmod, 0)
    if not h_keyboard:
        monitor.error = f"could not install keyboard hook (Windows error {ctypes.get_last_error()})"
        monitor._ready.set()
        return
    h_mouse = user32.SetWindowsHookExW(WH_MOUSE_LL, mouse_proc_ref, hmod, 0)
    if not h_mouse:
        err = ctypes.get_last_error()
        user32.UnhookWindowsHookEx(h_keyboard)
        monitor.error = f"could not install mouse hook (Windows error {err})"
        monitor._ready.set()
        return
    # Both callback objects stay in this stack frame until we unhook.
    monitor._hook_thread_id = int(kernel32.GetCurrentThreadId())
    hotkey_ok = False
    stop_event = None
    stop_watch_stop = threading.Event()
    stop_watcher = None
    try:
        hotkey_ok = bool(
            user32.RegisterHotKey(
                None, HOTKEY_ID, MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, HOTKEY_VK
            )
        )
        if hotkey_ok:
            monitor.hotkey_registered = True
            monitor.hotkey_error = None
        else:
            monitor.hotkey_error = f"Windows error {ctypes.get_last_error()}"
    except Exception as exc:  # an optional convenience must not break the input tap
        monitor.hotkey_error = str(exc)
    try:
        stop_event = kernel32.CreateEventW(None, True, False, STOP_EVENT_NAME)
        if stop_event:
            def watch_stop_event() -> None:
                while not stop_watch_stop.is_set():
                    if kernel32.WaitForSingleObject(stop_event, 100) == 0:
                        kernel32.ResetEvent(stop_event)
                        try:
                            monitor.handle_hotkey()
                        except Exception:
                            pass

            stop_watcher = threading.Thread(
                target=watch_stop_event, name="freefall-stop-event", daemon=True
            )
            stop_watcher.start()
    except Exception:
        stop_event = None
    monitor._ready.set()
    try:
        while not monitor.error:
            ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret == -1:
                raise ctypes.WinError(ctypes.get_last_error())
            if ret == 0:
                break
            if msg.message == WM_HOTKEY and int(msg.wParam) == HOTKEY_ID:
                try:
                    monitor.handle_hotkey()
                except Exception:
                    pass
    finally:
        stop_watch_stop.set()
        if stop_watcher is not None:
            stop_watcher.join(1.0)
        if stop_event:
            kernel32.CloseHandle(stop_event)
        if hotkey_ok:
            user32.UnregisterHotKey(None, HOTKEY_ID)
        monitor.hotkey_registered = False
        user32.UnhookWindowsHookEx(h_keyboard)
        user32.UnhookWindowsHookEx(h_mouse)
        monitor._hook_thread_id = None


def stop_hook(monitor) -> None:
    thread_id = getattr(monitor, "_hook_thread_id", None)
    if not thread_id:
        return
    user32, _kernel32 = _api()
    user32.PostThreadMessageW(int(thread_id), WM_QUIT, 0, 0)
    thread = getattr(monitor, "_thread", None)
    if thread is not None and thread.is_alive() and thread is not threading.current_thread():
        thread.join(timeout=2.0)
    monitor._hook_thread_id = None


def probe_emergency_hotkey() -> tuple[bool, str]:
    """Try the global stop shortcut once, then release it again.

    Doctor uses this as a preflight warning only: another application may
    already own the combination. It is not a permission check, and failure
    does not break the input tap or the Esc-twice stop.
    """
    user32, _kernel32 = _api()
    try:
        ok = user32.RegisterHotKey(
            None, HOTKEY_ID, MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, HOTKEY_VK
        )
        if ok:
            user32.UnregisterHotKey(None, HOTKEY_ID)
            return True, ""
        return False, f"Windows error {ctypes.get_last_error()}"
    except Exception as exc:
        return False, str(exc)
