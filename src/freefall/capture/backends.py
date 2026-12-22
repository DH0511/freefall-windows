"""Screen grab backends. Each returns a PIL image already at the target size.

- ScreenCaptureKit (macOS 14+): SCScreenshotManager with an SCContentFilter
  that can exclude apps by bundle id. The GPU scales to the target size, so a
  5K display costs about the same as a 1280 px one.
- mss: portable fallback (CGWindowListCreateImage on macOS). Scales on CPU.
"""

from __future__ import annotations

import sys
import threading
import time
import hashlib

from PIL import Image, ImageDraw

from ..types import DisplayGeometry
from .gate import downscale, fit_size


class CaptureError(RuntimeError):
    pass


def _cgimage_to_pil(cgimage) -> Image.Image:
    import Quartz as Q

    w = Q.CGImageGetWidth(cgimage)
    h = Q.CGImageGetHeight(cgimage)
    bpr = Q.CGImageGetBytesPerRow(cgimage)
    data = Q.CGDataProviderCopyData(Q.CGImageGetDataProvider(cgimage))
    img = Image.frombuffer("RGBA", (w, h), bytes(data), "raw", "BGRA", bpr, 1)
    return img.convert("RGB")


def _wait(fn, timeout: float = 5.0):
    """Call an ObjC API that takes a completion handler; block for its result."""
    done = threading.Event()
    box: dict = {}

    def handler(*args):
        box["args"] = args
        done.set()

    fn(handler)
    if not done.wait(timeout):
        raise CaptureError("ScreenCaptureKit timed out")
    return box["args"]


def _sparse_signature(pixels, width: int, height: int, step: int = 16) -> bytes:
    """Cheap change detector over the raw BGRA buffer (never a full decode)."""
    view = memoryview(pixels)
    h = hashlib.blake2s(digest_size=16)
    for y in range(0, height, step):
        row = y * width * 4
        for x in range(0, width, step):
            at = row + x * 4
            h.update(view[at:at + 3])
    return h.digest()


def _win_window_rects(
    names: list[str] | tuple[str, ...], *, prefer_exe: bool = False
) -> list[tuple[int, int, int, int]]:
    """Top-level visible window rectangles matching an exe stem or title.

    Windows has no public bundle-id API.  The Python stack therefore names a
    window by its executable (``notepad``) or a piece of its title.  When
    ``prefer_exe`` is true (single-window privacy whitelist), an exact process
    stem match wins over a substring title match so a terminal whose title
    echoes ``--privacy-window notepad`` never steals the whitelist from
    ``notepad.exe``.
    """
    if sys.platform != "win32" or not names:
        return []
    import ctypes
    from ctypes import wintypes
    from pathlib import Path

    from .._win32 import ensure_dpi_aware

    ensure_dpi_aware()
    wanted = [str(name).strip().casefold() for name in names if str(name).strip()]
    if not wanted:
        return []
    u = ctypes.windll.user32
    k = ctypes.windll.kernel32
    by_exe: list[tuple[int, int, int, int]] = []
    by_title: list[tuple[int, int, int, int]] = []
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
            # PROCESS_QUERY_LIMITED_INFORMATION works without elevation.
            h = k.OpenProcess(0x1000, False, pid.value)
            if h:
                try:
                    path = ctypes.create_unicode_buffer(1024)
                    got = wintypes.DWORD(len(path))
                    if k.QueryFullProcessImageNameW(h, 0, path, ctypes.byref(got)):
                        exe = Path(path.value).stem.casefold()
                finally:
                    k.CloseHandle(h)
        low_title = title.value.casefold()
        exe_match = exe in wanted
        title_match = any(name in low_title for name in wanted)
        if exe_match or title_match:
            rect = wintypes.RECT()
            if u.GetWindowRect(hwnd, ctypes.byref(rect)):
                box = (rect.left, rect.top, rect.right, rect.bottom)
                if exe_match:
                    by_exe.append(box)
                else:
                    by_title.append(box)
        return True

    callback = enum_proc(visit)
    u.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
    u.EnumWindows.restype = wintypes.BOOL
    u.EnumWindows(callback, 0)
    if prefer_exe and by_exe:
        return by_exe
    return by_exe + by_title


def _mask_window_privacy(
    image: Image.Image,
    display: DisplayGeometry,
    exclude_names: list[str] | tuple[str, ...] = (),
    privacy_window: str = "",
) -> Image.Image:
    """Black out everything except (or inside) named Windows windows.

    ``privacy_window`` is a privacy whitelist for single-window mode: only
    that window's rectangle remains visible.  ``exclude_names`` redacts the
    listed apps, as ``--exclude-app`` does on macOS.  Coordinates from Win32
    are physical desktop pixels and ``image`` is still at physical size here
    (before the CPU downscale).
    """
    if sys.platform != "win32" or (not exclude_names and not privacy_window):
        return image

    def local(rect):
        left, top, right, bottom = rect
        l = max(0, int(left - display.x))
        t = max(0, int(top - display.y))
        r = min(image.width, int(right - display.x))
        b = min(image.height, int(bottom - display.y))
        return (l, t, r, b) if r > l and b > t else None

    if privacy_window:
        try:
            rects = _win_window_rects([privacy_window], prefer_exe=True)
        except TypeError:
            # Keep compatibility with unit-test stubs taking one argument.
            rects = _win_window_rects([privacy_window])
        cleared = Image.new("RGB", image.size)
        for rect in rects:
            box = local(rect)
            if box is not None:
                cleared.paste(image.crop(box), box)
        return cleared
    draw = ImageDraw.Draw(image)
    for rect in _win_window_rects(exclude_names):
        box = local(rect)
        if box is not None:
            # ImageDraw includes the end pixel, unlike the exclusive Win32 rect.
            draw.rectangle((box[0], box[1], box[2] - 1, box[3] - 1), fill=(0, 0, 0))
    return image


class SCKBackend:
    name = "screencapturekit"

    def __init__(self, exclude_bundle_ids: list[str] | None = None, shows_cursor: bool = True):
        import ScreenCaptureKit  # noqa: F401  (import check)

        self.exclude = set(exclude_bundle_ids or [])
        self.shows_cursor = shows_cursor
        self._filter = None
        self._filter_display: int | None = None
        self._filter_at = 0.0

    def _content(self):
        import ScreenCaptureKit as SCK

        content, error = _wait(
            lambda h: (
                SCK.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
                    False, True, h
                )
            )
        )
        if content is None:
            raise CaptureError(f"no shareable content (Screen Recording permission?): {error}")
        return content

    def _get_filter(self, display: DisplayGeometry):
        import ScreenCaptureKit as SCK

        now = time.monotonic()
        if self._filter is not None and self._filter_display == display.display_id and now - self._filter_at < 5.0:
            return self._filter
        content = self._content()
        sc_display = next((d for d in content.displays() if int(d.displayID()) == display.display_id), None)
        if sc_display is None:
            raise CaptureError(f"display {display.display_id} not shareable")
        apps = [a for a in content.applications() if a.bundleIdentifier() in self.exclude]
        self._filter = SCK.SCContentFilter.alloc().initWithDisplay_excludingApplications_exceptingWindows_(
            sc_display, apps, []
        )
        self._filter_display = display.display_id
        self._filter_at = now
        return self._filter

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        import ScreenCaptureKit as SCK

        filt = self._get_filter(display)
        w, h = fit_size(int(display.width_pt * display.scale), int(display.height_pt * display.scale), max_edge)
        cfg = SCK.SCStreamConfiguration.alloc().init()
        cfg.setWidth_(w)
        cfg.setHeight_(h)
        cfg.setShowsCursor_(self.shows_cursor)
        cfg.setScalesToFit_(True)
        image, error = _wait(
            lambda hnd: SCK.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(filt, cfg, hnd)
        )
        if image is None:
            raise CaptureError(f"capture failed: {error}")
        return _cgimage_to_pil(image)


class MSSBackend:
    name = "mss"

    def __init__(self, exclude_bundle_ids: list[str] | None = None, privacy_window: str = "") -> None:
        import mss

        # mss objects are thread-affine on Windows (capture runs on the
        # Capturer thread), so reuse one lazily per thread instead of creating
        # and tearing down a fresh GDI/DXGI object on every frame.
        self._mss = mss.MSS
        self._local = threading.local()
        self._exclude = tuple(exclude_bundle_ids or ())
        self._privacy_window = str(privacy_window or "").strip()

    def _screen_for_thread(self):
        sct = getattr(self._local, "sct", None)
        if sct is None:
            ctx = self._mss()
            sct = ctx.__enter__() if hasattr(ctx, "__enter__") else ctx
            self._local.sct = sct
        return sct

    def close(self) -> None:
        """Release this thread's capture object (other threads are independent)."""
        sct = getattr(self._local, "sct", None)
        if sct is None:
            return
        self._local.sct = None
        close = getattr(sct, "close", None)
        if close is not None:
            close()

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        region = {
            "left": int(display.x),
            "top": int(display.y),
            "width": int(display.width_pt),
            "height": int(display.height_pt),
        }
        shot = self._screen_for_thread().grab(region)
        # ScreenShot.bgra copies the whole buffer. Pillow can read raw directly
        # and still give us an independent RGB image.
        pixels = getattr(shot, "raw", None)
        if pixels is None:
            pixels = shot.bgra
        width, height = shot.size
        signature = _sparse_signature(pixels, width, height)
        previous = getattr(self._local, "signature", None)
        old_image = getattr(self._local, "image", None)
        if (signature == previous and old_image is not None
                and getattr(self._local, "max_edge", None) == max_edge):
            # The sampled pixels match the previous raw frame exactly: skip
            # Pillow decoding and the CPU downscale too.  Capturer's ChangeGate
            # will still see the cached, independent RGB frame as unchanged.
            return old_image
        img = Image.frombytes("RGB", shot.size, pixels, "raw", "BGRX")
        # Keep the physical-size frame for privacy cropping, then downscale.
        img = _mask_window_privacy(img, display, self._exclude, self._privacy_window)
        img = downscale(img, max_edge)
        self._local.signature = signature
        self._local.image = img
        self._local.max_edge = max_edge
        return img


def make_backend(
    prefer: str = "auto", exclude_bundle_ids: list[str] | None = None, privacy_window: str = ""
):
    errors = []
    if sys.platform == "win32":
        if prefer in ("sck", "screencapturekit"):
            raise CaptureError("sck is macOS-only; use --capture-backend mss on Windows")
        if prefer == "wgc" and not privacy_window:
            raise CaptureError("wgc needs a single-window privacy target (--privacy-window)")
        if prefer == "auto":
            prefer = "wgc" if privacy_window else "mss"
    if prefer in ("auto", "sck", "screencapturekit"):
        try:
            return SCKBackend(exclude_bundle_ids)
        except Exception as exc:  # pyobjc missing or macOS < 14
            errors.append(f"sck: {exc}")
    if prefer in ("auto", "mss"):
        try:
            return MSSBackend(exclude_bundle_ids=exclude_bundle_ids, privacy_window=privacy_window)
        except Exception as exc:
            errors.append(f"mss: {exc}")
    if prefer == "wgc":
        try:
            from .wgc import WGCWindowBackend

            fallback = MSSBackend(
                exclude_bundle_ids=exclude_bundle_ids, privacy_window=privacy_window
            )
            return WGCWindowBackend(privacy_window, fallback=fallback)
        except Exception as exc:
            errors.append(f"wgc: {exc}")
    raise CaptureError("; ".join(errors) or f"unknown capture backend {prefer}")
