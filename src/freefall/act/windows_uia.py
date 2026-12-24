"""Accessibility elements for the in-process (CLI) Windows backend.

The packaged app receives these tables from its Rust client.  The CLI has no
client, so this module fills the same wire shape directly from Windows UI
Automation (UIAutomationCore) through the in-process COM API.  Only the
foreground window is read: that is the app the screenshot shows and the one
which will receive input.

The previous probe started PowerShell and compiled a C# helper for every
turn (roughly half a second each time).  The COM client below keeps the
automation object on its worker thread and asks UIA for one cached query,
which keeps ordinary foreground windows in the low tens of milliseconds.
"""

from __future__ import annotations

import asyncio
import ctypes
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

from ..elements import ACTIONABLE, ElementStore, parse_table

# COM objects are apartment-bound.  asyncio.to_thread may hand work to a
# different pool thread later, so keep the automation object and its cache
# request on the thread that created them.
_UIA_THREAD = threading.local()

_UI_MODULE_ID = "UIAutomationCore.dll"


def _elevated_token(token_handle) -> bool | None:
    try:
        from ctypes import wintypes

        val = wintypes.DWORD()
        got = wintypes.DWORD()
        a = ctypes.windll.advapi32
        ok = a.GetTokenInformation(token_handle, 20, ctypes.byref(val), ctypes.sizeof(val), ctypes.byref(got))
        return bool(val.value) if ok else None
    except Exception:
        return None


def _token_elevated(hwnd: int) -> bool | None:
    """Whether the process owning hwnd runs elevated."""
    try:
        from ctypes import wintypes

        u = ctypes.windll.user32
        k = ctypes.windll.kernel32
        a = ctypes.windll.advapi32
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return None
        h = k.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        tok = wintypes.HANDLE()
        ok = a.OpenProcessToken(h, 0x0008, ctypes.byref(tok))  # TOKEN_QUERY
        if not ok:
            k.CloseHandle(h)
            return None
        out = _elevated_token(tok)
        k.CloseHandle(tok)
        k.CloseHandle(h)
        return out
    except Exception:
        return None


def _uipi_blocked(hwnd: int) -> bool:
    """SendInput cannot reach an elevated foreground window from this process."""
    from ctypes import wintypes

    a = ctypes.windll.advapi32
    k = ctypes.windll.kernel32
    if not _token_elevated(hwnd):
        return False
    tok = wintypes.HANDLE()
    if not a.OpenProcessToken(k.GetCurrentProcess(), 0x0008, ctypes.byref(tok)):
        return False
    own = _elevated_token(tok)
    k.CloseHandle(tok)
    return own is not None and not own


def _load_uia():
    """Return (comtypes, module, automation, cache, control_types) for this thread."""
    cached = getattr(_UIA_THREAD, "api", None)
    if cached is not None:
        return cached

    from comtypes import CoInitialize
    import comtypes.client

    # GetModule generates a small Python wrapper on first use.  Program Files
    # is read-only for a normal interactive user after installation, so put
    # generated wrappers in the user's local data directory instead.
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or ".") / "Freefall" / "comtypes"
        try:
            base.mkdir(parents=True, exist_ok=True)
            comtypes.client.gen_dir = str(base)
        except OSError:
            pass

    try:
        CoInitialize()
    except OSError:
        # Another library may already have initialized COM in this thread.
        pass

    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    mod = comtypes.client.GetModule(str(Path(system_root) / "System32" / _UI_MODULE_ID))
    uia = comtypes.CoCreateInstance(mod.CUIAutomation._reg_clsid_, interface=mod.IUIAutomation)

    cache = uia.CreateCacheRequest()
    for name in (
        "UIA_NamePropertyId",
        "UIA_AutomationIdPropertyId",
        "UIA_ValueValuePropertyId",
        "UIA_ControlTypePropertyId",
        "UIA_IsEnabledPropertyId",
        "UIA_IsOffscreenPropertyId",
        "UIA_BoundingRectanglePropertyId",
        "UIA_HelpTextPropertyId",
        "UIA_IsKeyboardFocusablePropertyId",
    ):
        cache.AddProperty(getattr(mod, name))

    # ControlType ids arrive as integers.  Derive their names from the
    # typelib instead of shipping a partial hand-written lookup table.
    control_types: dict[int, str] = {}
    for name in dir(mod):
        if name.startswith("UIA_") and name.endswith("ControlTypeId"):
            try:
                control_types[int(getattr(mod, name))] = name[len("UIA_"):-len("ControlTypeId")]
            except (TypeError, ValueError):
                continue

    api = (comtypes, mod, uia, cache, control_types)
    _UIA_THREAD.api = api
    return api


def _descendants_cached(root, uia, cache, max_depth=8, max_nodes=600):
    """Yield descendants breadth-first with cached properties and a depth cap.

    ControlViewWalker follows the same meaningful control tree used by the
    old FindAll query and lets us stop below ``max_depth`` so one UIA call
    stays bounded.  Do not prune on ``IsOffscreen``: Chromium can mark the
    descendants of a perfectly visible webpage (or a visible child inside a
    scrolled parent) as offscreen.  We would then lose the page's input
    fields entirely.  The table parser later drops items outside the frame;
    visitors from other virtual desktops were already excluded by geometry.
    """
    walker = uia.ControlViewWalker
    frontier = [(root, 0)]
    seen = 0
    while frontier and seen < max_nodes:
        parent, depth = frontier.pop(0)
        try:
            child = walker.GetFirstChildElementBuildCache(parent, cache)
        except Exception:
            child = None
        while child is not None and seen < max_nodes:
            seen += 1
            yield child
            if depth + 1 < max_depth:
                frontier.append((child, depth + 1))
            try:
                child = walker.GetNextSiblingElementBuildCache(child, cache)
            except Exception:
                break


def probe_foreground(timeout: float = 4.0) -> dict[str, Any] | None:
    """Return a raw foreground-window table, or None when there is no window.

    The returned shape is the same as the old PowerShell probe so the rest
    of the pipeline and its tests stay stable.  ``timeout`` is retained for
    API compatibility; the in-process COM request does not spawn a process.
    Coordinates are in the window's physical-pixel screen space (the caller
    maps them onto the capture frame and its display rectangle).
    """
    if sys.platform != "win32":
        return None

    from .._win32 import ensure_dpi_aware

    ensure_dpi_aware()
    _comtypes, mod, uia, cache, control_types = _load_uia()
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None

    root = uia.ElementFromHandle(hwnd)
    if not root:
        return None

    try:
        window = str(root.CurrentName or "")
    except Exception:
        window = ""
    screen = [int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))]

    # Cache requests make every property call below local.  A bounded walk
    # additionally prunes offscreen containers and deep layout noise.
    elements: list[dict[str, Any]] = []
    for e in _descendants_cached(root, uia, cache):
        try:
            rect = e.CachedBoundingRectangle
            left, top = int(rect.left), int(rect.top)
            right, bottom = int(rect.right), int(rect.bottom)
            if right <= left or bottom <= top:
                continue
            role_id = int(e.CachedControlType)
            role = control_types.get(role_id, str(role_id))
            name = str(e.CachedName or "")
            if not name and "AX" + role not in ACTIONABLE:
                continue
            automation_id = str(e.CachedAutomationId or "")
            try:
                help_text = str(e.CachedHelpText or "")
            except Exception:
                help_text = ""
            try:
                value = e.GetCachedPropertyValue(mod.UIA_ValueValuePropertyId)
                value = str(value) if value is not None else ""
            except Exception:
                value = ""
            elements.append({
                "role": role,
                "name": name,
                "id": automation_id,
                "help": help_text,
                "value": value,
                "enabled": bool(e.CachedIsEnabled),
                "x": left, "y": top, "w": right - left, "h": bottom - top,
                # Used for a fresh-before-action identity check.  Runtime ids
                # survive re-probing a window but disappear when a dialog or
                # the row itself is replaced, so they are never reused as a
                # position-only click target.
                "rid": tuple(e.GetRuntimeId()),
            })
            if len(elements) >= 300:
                break
        except Exception:
            # One bad/low-level provider node must not discard the rest.
            continue

    return {"screen": screen, "window": window, "elements": elements,
            "uipi_blocked": _uipi_blocked(hwnd)}


class WindowsUIA(ElementStore):
    """ElementStore backed by a fresh foreground-window probe per turn."""

    def __init__(self) -> None:
        super().__init__()
        self._table_n = 0
        self.last_error: str | None = None
        self._rid_by_n: dict[int, tuple[int, ...]] = {}
        self.last_notice: str | None = None

    def _fetch(self, width: int, height: int, display=None) -> bool:
        try:
            raw = probe_foreground()
            if raw is None:
                return False
            self.last_notice = (
                "This foreground window is running elevated. Windows blocks this Python "
                "process from sending it mouse/keyboard input (UIPI). Do not try clicks or "
                "typing here: ask the user to run the target as the same privilege level, "
                "or switch to Guide mode and let the user perform the step."
                if raw.get("uipi_blocked") else None
            )
            screen = raw.get("screen") or [0, 0]
            if display is not None:
                ox, oy = float(display.x), float(display.y)
                sw, sh = float(display.width_pt), float(display.height_pt)
            else:
                ox, oy = 0.0, 0.0
                sw, sh = float(screen[0]), float(screen[1])
            if sw <= 0 or sh <= 0:
                return False
            sx, sy = width / sw, height / sh
            els = []
            rids: dict[int, tuple[int, ...]] = {}
            order = 0
            for e in raw.get("elements") or []:
                order += 1
                role = str(e.get("role") or "")
                name = str(e.get("name") or "").strip()
                if not (role or name):
                    continue
                # The shared element vocabulary (and the Live target resolver)
                # uses AX role names such as AXButton/AXStaticText.  UIA calls
                # them Button/Text; normalize so a spoken "button" can match.
                if role and not role.startswith("AX"):
                    role = "AX" + role
                # UIA ids are camelCase/have joined digits (num7Button).
                # Spacing them lets the same word matcher that works for
                # English AX labels see "7" and "button" separately.
                raw_id = str(e.get("id") or "")
                spaced_id = raw_id
                if any(ch.isdigit() for ch in raw_id):
                    spaced_id = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", raw_id)
                    spaced_id = re.sub(r"(?<=[a-zA-Z])(?=\d)|(?<=\d)(?=[a-zA-Z])", " ", spaced_id)
                els.append({
                    "n": order, "role": role[:64],
                    # parse_table copies the canonical text keys; "title" is
                    # its generic name (macOS AXTitle), so normalize here.
                    "title": name[:200] or None, "id": spaced_id[:200] or None,
                    "value": str(e.get("value") or "")[:200] or None,
                    "help": str(e.get("help") or "")[:200] or None,
                    "enabled": bool(e.get("enabled", True)),
                    "x": round((int(e["x"]) - ox) * sx),
                    "y": round((int(e["y"]) - oy) * sy),
                    "w": max(1, round(int(e["w"]) * sx)),
                    "h": max(1, round(int(e["h"]) * sy)),
                    "_rid": tuple(e.get("rid") or ()),
                    "_actionable": role in ACTIONABLE, "_order": order,
                })
            # Keep the controls a model can act on first, while preserving the
            # visible text rows (Calculator's display is a Text element).
            els.sort(key=lambda i: (not i["_actionable"], i["_order"]))
            all_el = []
            for e in els:
                rid = e.pop("_rid", ())
                rids[int(e["n"])] = rid
                e.pop("_actionable", None); e.pop("_order", None)
                all_el.append(e)
            self._table_n += 1
            data = {
                "table": f"cli-uia-{self._table_n}", "frame_seq": 0,
                "frame": [width, height], "elements": all_el[:300],
            }
            tab = parse_table(data)
            # The store's normal receive() handles a frame_seq; here there is
            # no client message, so place the fresh table directly.
            self.latest = tab
            self._rid_by_n = rids
            return True
        except Exception as exc:  # missing/invalid UIA output must not hurt a run
            self.last_error = str(exc)[:200]
            return False

    async def wait_for(
        self, seq: int, width: int, height: int, timeout: float = 3.0, display=None
    ):
        has_table = await asyncio.to_thread(self._fetch, width, height, display)
        if not has_table:
            return self.latest if self.latest and self.latest.fits(width, height) else None
        assert self.latest is not None
        # A fresh table is for this turn's frame; timestamp it at probe time.
        self.latest.frame_seq = seq
        self.latest.t = time.monotonic()
        return self.latest

    def native_action(self, n: int, verb: str, text: str = "") -> str:
        """Use the native UIA pattern for element #n, without moving the mouse.

        Returns ``ok``, ``unsupported`` (the ordinary rectangle click/type is
        still safe), ``stale`` (identity changed; never blindly click the old
        position), or ``error:...``.  WindowsUIA runs this on its COM worker
        thread via asyncio.to_thread from the executor.
        """
        rid = self._rid_by_n.get(int(n))
        if not rid:
            return "unsupported"
        try:
            _comtypes, mod, uia, cache, _types = _load_uia()
            hwnd = ctypes.windll.user32.GetForegroundWindow()
            if not hwnd:
                return "stale"
            root = uia.ElementFromHandle(hwnd)
            hit = None
            for e in _descendants_cached(root, uia, cache):
                try:
                    if tuple(e.GetRuntimeId()) == rid:
                        hit = e
                        break
                except Exception:
                    continue
            if hit is None:
                return "stale"
            if not bool(hit.CachedIsEnabled):
                return "error:that element is disabled"
            if verb == "el_press":
                # Check boxes/radio buttons toggle; buttons/menu items invoke.
                pat = None
                try:
                    pat = hit.GetCurrentPattern(mod.UIA_TogglePatternId).QueryInterface(
                        mod.IUIAutomationTogglePattern
                    )
                except Exception:
                    pat = None
                if pat is not None:
                    pat.Toggle()
                    return "ok"
                try:
                    pat = hit.GetCurrentPattern(mod.UIA_InvokePatternId).QueryInterface(
                        mod.IUIAutomationInvokePattern
                    )
                except Exception:
                    pat = None
                if pat is not None:
                    pat.Invoke()
                    return "ok"
                return "unsupported"
            if verb == "el_type":
                try:
                    pat = hit.GetCurrentPattern(mod.UIA_ValuePatternId).QueryInterface(
                        mod.IUIAutomationValuePattern
                    )
                except Exception:
                    pat = None
                if pat is not None:
                    try:
                        ro = pat.CurrentIsReadOnly
                        if callable(ro):
                            ro = ro()
                        if bool(ro):
                            return "unsupported"
                        pat.SetValue(str(text))
                        return "ok"
                    except Exception:
                        return "unsupported"
                return "unsupported"
            if verb == "el_focus":
                try:
                    hit.SetFocus()
                    return "ok"
                except Exception:
                    return "unsupported"
            return "unsupported"
        except Exception as exc:
            self.last_error = str(exc)[:200]
            return f"error:{self.last_error}"
