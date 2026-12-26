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


def _resolve_target_hwnd(privacy_window: str = "") -> int:
    """Resolve the target HWND: single-window target when configured, else foreground."""
    if sys.platform != "win32":
        return 0
    wanted = str(privacy_window or "").strip()
    if wanted:
        try:
            from ..capture.wgc import _candidate_windows

            rows = _candidate_windows(wanted)
            if rows:
                return int(rows[0][0])
        except Exception:
            pass
        return 0
    return int(ctypes.windll.user32.GetForegroundWindow() or 0)


def ensure_privacy_target_ready(
    privacy_window: str,
    screen_pt: tuple[int, int] | None = None,
    *,
    background: bool = False,
) -> str | None:
    """Ensure physical ``SendInput`` will hit *privacy_window*, never an occluding window.

    Returns ``None`` when safe to post physical events, or an actionable error
    message when the target window is missing or covered by another window.
    """
    if sys.platform != "win32":
        return None
    wanted = str(privacy_window or "").strip()
    if not wanted:
        return None
    from ctypes import wintypes

    from .._win32 import ensure_dpi_aware

    ensure_dpi_aware()
    target_hwnd = _resolve_target_hwnd(wanted)
    if not target_hwnd:
        return f"target window {wanted!r} is not visible on screen"

    user32 = ctypes.windll.user32

    def is_clear() -> bool:
        if screen_pt is not None:
            pt = wintypes.POINT(int(screen_pt[0]), int(screen_pt[1]))
            hit = int(user32.WindowFromPoint(pt) or 0)
            if not hit:
                return False
            root_hit = int(user32.GetAncestor(hit, 2) or hit)  # GA_ROOT = 2
            return root_hit == target_hwnd
        return int(user32.GetForegroundWindow() or 0) == target_hwnd

    if is_clear():
        return None
    if background:
        return (
            f"target window {wanted!r} is in the background and does not support focusless UIA "
            "for this action; use press #N on a UIA control or bring the window to front"
        )
    # Lightweight activation before falling back to physical SendInput.
    try:
        if user32.IsIconic(target_hwnd):
            user32.ShowWindow(target_hwnd, 9)  # SW_RESTORE
        user32.BringWindowToTop(target_hwnd)
        user32.SetForegroundWindow(target_hwnd)
        time.sleep(0.05)
    except Exception:
        pass
    if is_clear():
        return None
    return (
        f"target window {wanted!r} is occluded by another window; refusing physical mouse/key "
        "fallback so Freefall never clicks the covering window"
    )


def probe_foreground(timeout: float = 4.0, *, privacy_window: str = "") -> dict[str, Any] | None:
    """Return a raw foreground-window (or privacy-window) table, or None when absent.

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
    hwnd = _resolve_target_hwnd(privacy_window)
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
    """ElementStore backed by a fresh foreground-window (or privacy-window) probe per turn."""

    def __init__(self, privacy_window: str = "") -> None:
        super().__init__()
        self.privacy_window: str = str(privacy_window or "").strip()
        self._table_n = 0
        self.last_error: str | None = None
        self._rid_by_n: dict[int, tuple[int, ...]] = {}
        self.last_notice: str | None = None
        self.last_window: str = ""
        self._last_probe_t: float = 0.0
        self._last_hwnd: int = 0

    def _fetch(self, width: int, height: int, display=None) -> bool:
        try:
            raw = (
                probe_foreground(privacy_window=self.privacy_window)
                if self.privacy_window
                else probe_foreground()
            )
            if raw is None:
                return False
            self.last_window = str(raw.get("window") or "").strip()[:120]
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
            self._last_probe_t = time.monotonic()
            try:
                self._last_hwnd = _resolve_target_hwnd(self.privacy_window) if sys.platform == "win32" else 0
            except Exception:
                self._last_hwnd = 0
            return True
        except Exception as exc:  # missing/invalid UIA output must not hurt a run
            self.last_error = str(exc)[:200]
            return False

    async def wait_for(
        self, seq: int, width: int, height: int, timeout: float = 3.0, display=None
    ):
        # Continuous 2 fps Live frame tagging passes timeout <= 0.5 s.  Reuse
        # a table probed within 380 ms on the same foreground HWND so browsers
        # do not re-walk 600 COM nodes twice a second while idle.
        if (
            timeout <= 0.5
            and self.latest is not None
            and self.latest.fits(width, height)
            and (time.monotonic() - self._last_probe_t) < 0.38
        ):
            same_hwnd = True
            if sys.platform == "win32" and self._last_hwnd:
                try:
                    same_hwnd = _resolve_target_hwnd(self.privacy_window) == self._last_hwnd
                except Exception:
                    same_hwnd = False
            if same_hwnd:
                self.latest.frame_seq = seq
                return self.latest
        has_table = await asyncio.to_thread(self._fetch, width, height, display)
        if not has_table:
            return self.latest if self.latest and self.latest.fits(width, height) else None
        assert self.latest is not None
        # A fresh table is for this turn's frame; timestamp it at probe time.
        self.latest.frame_seq = seq
        self.latest.t = time.monotonic()
        return self.latest

    def _try_pattern(self, hit: Any, mod: Any, pattern_id_attr: str, iface_attr: str) -> Any:
        try:
            pid = getattr(mod, pattern_id_attr, None)
            iface = getattr(mod, iface_attr, None)
            if pid is None or iface is None:
                return None
            raw = hit.GetCurrentPattern(pid)
            return raw.QueryInterface(iface) if raw else None
        except Exception:
            return None

    def native_action(self, n: int, verb: str, text: str = "") -> str:
        """Use the native UIA pattern for element #n, without moving the mouse.

        Covers Toggle, Invoke, SelectionItem, ExpandCollapse, ScrollItem,
        LegacyIAccessible.DoDefaultAction, and Value/LegacyIAccessible SetValue
        so 90%+ of standard controls respond even while occluded in the background.

        Returns ``ok``, ``unsupported`` (the ordinary rectangle click/type is
        still safe), ``stale`` (identity changed; never blindly click the old
        position), or ``error:...``.  WindowsUIA runs this on its COM worker
        thread via asyncio.to_thread from the executor.
        """
        rid = self._rid_by_n.get(int(n))
        self._last_probe_t = 0.0  # force a fresh probe after any native UIA action
        if not rid:
            return "unsupported"
        try:
            _comtypes, mod, uia, cache, _types = _load_uia()
            hwnd = _resolve_target_hwnd(self.privacy_window)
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
            # Best-effort bring virtualized list/tree item into viewport first.
            scroll_item = self._try_pattern(
                hit, mod, "UIA_ScrollItemPatternId", "IUIAutomationScrollItemPattern"
            )
            if scroll_item is not None:
                try:
                    scroll_item.ScrollIntoView()
                except Exception:
                    pass
            if verb == "el_press":
                # 1. Check boxes / toggle switches
                pat = self._try_pattern(hit, mod, "UIA_TogglePatternId", "IUIAutomationTogglePattern")
                if pat is not None:
                    pat.Toggle()
                    return "ok"
                # 2. Standard buttons / menu items / hyperlinks
                pat = self._try_pattern(hit, mod, "UIA_InvokePatternId", "IUIAutomationInvokePattern")
                if pat is not None:
                    pat.Invoke()
                    return "ok"
                # 3. Tabs / radio buttons / list & tree items
                pat = self._try_pattern(
                    hit, mod, "UIA_SelectionItemPatternId", "IUIAutomationSelectionItemPattern"
                )
                if pat is not None:
                    pat.Select()
                    return "ok"
                # 4. Combo boxes / expandable menus / tree nodes
                pat = self._try_pattern(
                    hit, mod, "UIA_ExpandCollapsePatternId", "IUIAutomationExpandCollapsePattern"
                )
                if pat is not None:
                    try:
                        state = pat.CurrentExpandCollapseState
                        if callable(state):
                            state = state()
                        if int(state) in (1, 2):  # Expanded / PartiallyExpanded
                            pat.Collapse()
                        else:
                            pat.Expand()
                        return "ok"
                    except Exception:
                        pass
                # 5. Win32 / Chromium / MSAA controls exposing a real DefaultAction
                pat = self._try_pattern(
                    hit, mod, "UIA_LegacyIAccessiblePatternId", "IUIAutomationLegacyIAccessiblePattern"
                )
                if pat is not None:
                    try:
                        da = pat.CurrentDefaultAction
                        if callable(da):
                            da = da()
                        if str(da or "").strip():
                            pat.DoDefaultAction()
                            return "ok"
                    except Exception:
                        pass
                return "unsupported"
            if verb == "el_type":
                pat = self._try_pattern(hit, mod, "UIA_ValuePatternId", "IUIAutomationValuePattern")
                if pat is not None:
                    try:
                        ro = pat.CurrentIsReadOnly
                        if callable(ro):
                            ro = ro()
                        if not bool(ro):
                            pat.SetValue(str(text))
                            return "ok"
                    except Exception:
                        pass
                pat = self._try_pattern(
                    hit, mod, "UIA_LegacyIAccessiblePatternId", "IUIAutomationLegacyIAccessiblePattern"
                )
                if pat is not None:
                    try:
                        pat.SetValue(str(text))
                        return "ok"
                    except Exception:
                        pass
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

    def native_scroll(self, dx: int, dy: int) -> str:
        """Scroll the first scrollable container in the target window via UIA ScrollPattern."""
        self._last_probe_t = 0.0
        try:
            _comtypes, mod, uia, cache, _types = _load_uia()
            hwnd = _resolve_target_hwnd(self.privacy_window)
            if not hwnd:
                return "unsupported"
            root = uia.ElementFromHandle(hwnd)
            if not root:
                return "unsupported"
            # UIA ScrollAmount enum: LargeDecrement=0, SmallDecrement=1, NoAmount=2, SmallIncrement=3, LargeIncrement=4
            def amount(steps: int) -> int:
                if steps == 0:
                    return 2
                if abs(steps) >= 4:
                    return 4 if steps > 0 else 0
                return 3 if steps > 0 else 1

            # Note: Freefall scroll dy > 0 scrolls down (increment), dy < 0 scrolls up (decrement).
            h_amt = amount(int(dx))
            v_amt = amount(-int(dy))  # wheel ticks: negative dy is wheel-down in OS events, check below
            candidates = [root, *list(_descendants_cached(root, uia, cache, max_depth=5, max_nodes=160))]
            for node in candidates:
                pat = self._try_pattern(node, mod, "UIA_ScrollPatternId", "IUIAutomationScrollPattern")
                if pat is None:
                    continue
                try:
                    pat.Scroll(h_amt, v_amt)
                    return "ok"
                except Exception:
                    continue
            return "unsupported"
        except Exception:
            return "unsupported"
