"""Windows Graphics Capture for an occluded single-window session.

When the user limits a session to one window, a desktop GDI grab still sees
whatever other applications cover that window.  Windows Graphics Capture
(WGC) asks the compositor for the selected window's own surface, so the
model keeps seeing it when it is behind another window.  We compose that
surface at the window's real desktop rectangle on an otherwise black
display-sized canvas: element coordinates and mouse mapping remain exactly
the same as in the normal display capture path.
"""

from __future__ import annotations

import ctypes
import sys
import threading
from pathlib import Path

from PIL import Image

from ..types import DisplayGeometry
from .backends import CaptureError, downscale


def _candidate_windows(name: str):
    """Return ``(hwnd, rect, exe_match, title_match)`` for visible top-level windows."""
    if sys.platform != "win32" or not str(name).strip():
        return []
    from ctypes import wintypes

    from .._win32 import ensure_dpi_aware

    ensure_dpi_aware()
    want = str(name).strip().casefold()
    u = ctypes.windll.user32
    k = ctypes.windll.kernel32
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    u.IsWindowVisible.argtypes = [wintypes.HWND]
    u.IsWindowVisible.restype = wintypes.BOOL
    u.IsIconic.argtypes = [wintypes.HWND]
    u.IsIconic.restype = wintypes.BOOL
    u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    u.GetWindowTextLengthW.restype = ctypes.c_int
    u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.GetWindowTextW.restype = ctypes.c_int
    u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u.GetWindowThreadProcessId.restype = wintypes.DWORD
    u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u.GetWindowRect.restype = wintypes.BOOL
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    ]
    k.QueryFullProcessImageNameW.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL
    found: list[tuple[int, tuple[int, int, int, int], bool, bool]] = []

    def visit(hwnd, _lparam):
        if not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd):
            return True
        size = max(1, u.GetWindowTextLengthW(hwnd) + 1)
        title = ctypes.create_unicode_buffer(size)
        u.GetWindowTextW(hwnd, title, size)
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        exe = ""
        if pid.value:
            process = k.OpenProcess(0x1000, False, pid.value)
            if process:
                try:
                    path = ctypes.create_unicode_buffer(1024)
                    got = wintypes.DWORD(len(path))
                    if k.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(got)):
                        exe = Path(path.value).stem.casefold()
                finally:
                    k.CloseHandle(process)
        exe_match = exe == want
        title_match = want in title.value.casefold()
        if exe_match or title_match:
            rect = wintypes.RECT()
            if u.GetWindowRect(hwnd, ctypes.byref(rect)):
                box = (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
                if box[2] > box[0] and box[3] > box[1]:
                    found.append((int(hwnd), box, exe_match, title_match))
        return True

    callback = enum_proc(visit)
    u.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
    u.EnumWindows.restype = wintypes.BOOL
    u.EnumWindows(callback, 0)
    exact = [row for row in found if row[2]]
    return exact or found


class _PersistentWGCStream:
    """Keep one background WindowsCapture session alive for the active HWND.

    Starting and tearing down a WinRT GraphicsCaptureSession four times per
    second adds 80-200 ms per frame and flickers the window border on older
    builds.  Reusing the active stream turns subsequent grabs into a sub-ms
    copy of the latest arrived frame.
    """

    def __init__(self, hwnd: int) -> None:
        from windows_capture import WindowsCapture

        self.hwnd = int(hwnd)
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._closed = False
        self._latest: Image.Image | None = None
        self._capture = WindowsCapture(
            window_hwnd=self.hwnd,
            cursor_capture=False,
            draw_border=False,
            minimum_update_interval=80,
        )

        @self._capture.event
        def on_frame_arrived(frame, _control):
            img = Image.fromarray(
                frame.frame_buffer[:, :, :3][:, :, ::-1].copy()
            ).convert("RGB")
            with self._lock:
                self._latest = img
            self._ready.set()

        @self._capture.event
        def on_closed():
            with self._lock:
                self._closed = True
            self._ready.set()

        self._control = self._capture.start_free_threaded()

    @property
    def alive(self) -> bool:
        with self._lock:
            return not self._closed

    def read(self, timeout: float = 3.0) -> Image.Image:
        if not self._ready.wait(timeout):
            self.close()
            raise CaptureError("Windows Graphics Capture timed out (is the window minimized?)")
        with self._lock:
            img = self._latest
            closed = self._closed
        if img is None or closed:
            self.close()
            raise CaptureError("Windows Graphics Capture closed before delivering a frame")
        return img.copy()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        try:
            self._control.stop()
        except Exception:
            pass
        try:
            self._control.wait()
        except Exception:
            pass


_STREAM_LOCK = threading.Lock()
_ACTIVE_STREAM: _PersistentWGCStream | None = None


def close_active_stream() -> None:
    """Stop the cached WGC session (if any)."""
    global _ACTIVE_STREAM
    with _STREAM_LOCK:
        stream, _ACTIVE_STREAM = _ACTIVE_STREAM, None
    if stream is not None:
        stream.close()


def capture_hwnd(hwnd: int, timeout: float = 3.0) -> Image.Image:
    """Return an independent RGB frame for ``hwnd``, reusing a warm WGC stream."""
    global _ACTIVE_STREAM
    try:
        import windows_capture as _wc  # noqa: F401
    except Exception as exc:  # optional dependency / non-Windows
        raise CaptureError(f"windows-capture unavailable: {exc}") from exc

    target = int(hwnd)
    stale: _PersistentWGCStream | None = None
    with _STREAM_LOCK:
        stream = _ACTIVE_STREAM
        if stream is None or stream.hwnd != target or not stream.alive:
            stale = stream
            stream = None
            _ACTIVE_STREAM = None
    if stale is not None:
        stale.close()
    if stream is None:
        created = _PersistentWGCStream(target)
        with _STREAM_LOCK:
            if _ACTIVE_STREAM is None:
                _ACTIVE_STREAM = created
                stream = created
            else:
                stream = _ACTIVE_STREAM
        if stream is not created:
            created.close()
    try:
        return stream.read(timeout)
    except Exception:
        with _STREAM_LOCK:
            if _ACTIVE_STREAM is stream:
                _ACTIVE_STREAM = None
        stream.close()
        raise


class WGCWindowBackend:
    """Capture one window through WGC and place it in display coordinates.

    The rest of Freefall assumes every frame is display-sized with the display's
    own origin.  A black display-sized canvas with the window at its real
    desktop rectangle keeps element numbers, pointer mapping and UI wording
    identical to the other capture backends, while the pixels come from the
    window itself and therefore survive occlusion by other windows.
    """

    name = "wgc"

    def __init__(self, privacy_window: str, fallback=None) -> None:
        self._window = str(privacy_window or "").strip()
        self._fallback = fallback
        self._last_error = ""
        if not self._window:
            raise CaptureError("WGC window backend needs a window name")

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        try:
            rows = _candidate_windows(self._window)
            if not rows:
                raise CaptureError(f"single-window capture target not found: {self._window}")
            hwnd, rect, _exe, _title = rows[0]
            shot = capture_hwnd(hwnd)
            canvas = Image.new(
                "RGB", (int(display.width_pt), int(display.height_pt)), (0, 0, 0)
            )
            left, top, right, bottom = rect
            hit_left = max(left, int(display.x))
            hit_top = max(top, int(display.y))
            hit_right = min(right, int(display.x) + canvas.width)
            hit_bottom = min(bottom, int(display.y) + canvas.height)
            if hit_right <= hit_left or hit_bottom <= hit_top:
                raise CaptureError("single-window capture target is off this display")
            # Clip the window-local surface where the window hangs over a
            # screen edge instead of resizing it (which would move element
            # coordinates).
            source_box = (
                hit_left - left,
                hit_top - top,
                hit_left - left + hit_right - hit_left,
                hit_top - top + hit_bottom - hit_top,
            )
            shot = shot.crop(source_box)
            if shot.size != (hit_right - hit_left, hit_bottom - hit_top):
                shot = shot.resize((hit_right - hit_left, hit_bottom - hit_top))
            canvas.paste(shot, (hit_left - int(display.x), hit_top - int(display.y)))
            self._last_error = ""
            return downscale(canvas, max_edge)
        except Exception as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"
            if self._fallback is not None:
                return self._fallback.grab(display, max_edge)
            raise

    def close(self) -> None:
        close_active_stream()
        close_fb = getattr(self._fallback, "close", None)
        if callable(close_fb):
            close_fb()
