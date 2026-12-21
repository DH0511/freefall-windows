"""Small, conservative Win32 clipboard helper for long Unicode typing.

Freefall's usual Unicode SendInput path is deliberately slow and reliable for
short fields.  For long text it can instead put the text on the Windows
clipboard and send Ctrl+V.  This module replaces and restores the clipboard
when it is empty, holds plain text, or holds copied text accompanied by
restorable HGLOBAL formats (such as ``HTML Format`` or ``Rich Text Format``
from browsers, editors and chat apps).  Pictures, files, OLE objects and GDI
handles return ``supported=False`` so the caller falls back to normal typing
rather than destroying something it cannot faithfully restore.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import time
from typing import Any

CF_TEXT = 1
CF_OEMTEXT = 7
CF_UNICODETEXT = 13
CF_LOCALE = 16
_PLAIN_TEXT_FORMATS = frozenset({CF_TEXT, CF_OEMTEXT, CF_UNICODETEXT, CF_LOCALE})
_GMEM_MOVEABLE = 0x0002
_CUSTOM_FORMAT_MIN = 0xC000
_MAX_EXTRA_BYTES = 4 * 1024 * 1024
_NON_TEXT_MARKERS = (
    "png",
    "image",
    "bitmap",
    "dib",
    "jpeg",
    "jfif",
    "gif",
    "tiff",
    "svg",
    "metafile",
    "file",
    "drop",
    "shell",
    "object",
    "embed",
    "link source",
    "ownerlink",
    "ole",
    "gvml",
    "art::",
)


def _api():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.EnumClipboardFormats.argtypes = [wintypes.UINT]
    user32.EnumClipboardFormats.restype = wintypes.UINT
    user32.GetClipboardFormatNameW.argtypes = [wintypes.UINT, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClipboardFormatNameW.restype = ctypes.c_int
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    return user32, kernel32


def _open(user32) -> None:
    for _ in range(10):
        if user32.OpenClipboard(None):
            return
        time.sleep(0.02)
    raise OSError(ctypes.get_last_error() or 1, "clipboard is busy")


def _text_read(user32, kernel32) -> str:
    handle = user32.GetClipboardData(CF_UNICODETEXT)
    if handle:
        ptr = kernel32.GlobalLock(handle)
        if ptr:
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(handle)
    handle = user32.GetClipboardData(CF_TEXT)
    if handle:
        ptr = kernel32.GlobalLock(handle)
        if ptr:
            try:
                return ctypes.string_at(ptr).decode("mbcs", "replace")
            finally:
                kernel32.GlobalUnlock(handle)
    return ""


def _format_name(user32, fmt: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    got = user32.GetClipboardFormatNameW(fmt, buf, len(buf))
    return buf.value if got > 0 else ""


def _read_hglobal_bytes(user32, kernel32, fmt: int) -> bytes | None:
    handle = user32.GetClipboardData(fmt)
    if not handle:
        return None
    size = int(kernel32.GlobalSize(handle))
    if size <= 0 or size > _MAX_EXTRA_BYTES:
        return None
    ptr = kernel32.GlobalLock(handle)
    if not ptr:
        return None
    try:
        return ctypes.string_at(ptr, size)
    finally:
        kernel32.GlobalUnlock(handle)


def _alloc_hglobal(kernel32, raw: bytes):
    handle = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(raw))
    if not handle:
        raise OSError(ctypes.get_last_error() or 1, "GlobalAlloc for clipboard failed")
    ptr = kernel32.GlobalLock(handle)
    if not ptr:
        kernel32.GlobalFree(handle)
        raise OSError(ctypes.get_last_error() or 1, "GlobalLock for clipboard failed")
    ctypes.memmove(ptr, raw, len(raw))
    kernel32.GlobalUnlock(handle)
    return handle


def snapshot_text() -> tuple[bool, Any]:
    """Return ``(supported, snapshot)`` without changing the clipboard.

    ``supported`` is false when any non-text format (images, files, GDI/OLE
    objects, or oversized/unreadable custom formats) is present.  For pure
    plain-text clipboards ``snapshot`` remains ``str | None``; when custom
    text-companion formats (HTML, RTF, editor metadata) are present it stores
    their raw bytes as well so ``restore_text`` puts every format back.
    """
    user32, kernel32 = _api()
    _open(user32)
    try:
        formats: list[int] = []
        fmt = user32.EnumClipboardFormats(0)
        while fmt:
            formats.append(int(fmt))
            fmt = user32.EnumClipboardFormats(fmt)
        if not formats:
            return True, None
        if CF_UNICODETEXT not in formats and CF_TEXT not in formats:
            return False, None
        extra: list[tuple[int, bytes]] = []
        total_bytes = 0
        for f in formats:
            if f in _PLAIN_TEXT_FORMATS:
                continue
            if f < _CUSTOM_FORMAT_MIN:
                # Standard bitmap, DIB, metafile, HDROP file list, audio, etc.
                return False, None
            low_name = _format_name(user32, f).casefold()
            if not low_name or any(marker in low_name for marker in _NON_TEXT_MARKERS):
                return False, None
            raw = _read_hglobal_bytes(user32, kernel32, f)
            if raw is None:
                return False, None
            total_bytes += len(raw)
            if total_bytes > _MAX_EXTRA_BYTES:
                return False, None
            extra.append((f, raw))
        text = _text_read(user32, kernel32)
        if not extra:
            return True, text
        return True, {"text": text, "extra": extra}
    finally:
        user32.CloseClipboard()


def _write(text: str | None, extra: list[tuple[int, bytes]] | None = None) -> None:
    user32, kernel32 = _api()
    handles: list[tuple[int, Any]] = []
    try:
        if text is not None:
            raw_text = (text + "\0").encode("utf-16-le")
            handles.append((CF_UNICODETEXT, _alloc_hglobal(kernel32, raw_text)))
        for fmt, raw_bytes in extra or ():
            if raw_bytes:
                handles.append((int(fmt), _alloc_hglobal(kernel32, raw_bytes)))
        _open(user32)
        try:
            if not user32.EmptyClipboard():
                raise OSError(ctypes.get_last_error() or 1, "cannot clear clipboard")
            while handles:
                fmt, h = handles[0]
                if not user32.SetClipboardData(fmt, h):
                    raise OSError(ctypes.get_last_error() or 1, "cannot set clipboard data")
                handles.pop(0)  # ownership transferred to Windows clipboard
        finally:
            user32.CloseClipboard()
    finally:
        for _fmt, h in handles:
            if h:
                kernel32.GlobalFree(h)


def set_text(text: str) -> None:
    _write(text)


def restore_text(snapshot: Any) -> None:
    if isinstance(snapshot, dict):
        _write(snapshot.get("text"), snapshot.get("extra"))
    else:
        _write(snapshot)
