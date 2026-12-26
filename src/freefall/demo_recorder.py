"""Human demonstration ("watch me do it once") recorder for Windows UIA routines.

Listens passively for left-clicks (via a non-blocking ``WH_MOUSE_LL`` hook)
and resolves each clicked point on a background COM thread through
``UIAutomationCore.ElementFromPoint``.  When the user clicks a safe editable
field (``_search_field``), its before/after ``UIA_Value`` is compared on the
next click, Enter key, or stop so Chinese/IME input and clipboard paste are
captured cleanly without keylogging passwords or raw Pinyin keystrokes.

No screen coordinates or secret field values are ever written to disk: the
output is a standard validated ``tasks.routines.Routine``.
"""

from __future__ import annotations

import ctypes
import queue
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

from ._win32 import OUR_TAG
from .elements import ACTIONABLE
from .tasks.routines import (
    INPUT_SLOT,
    MAX_STEPS,
    Routine,
    RoutineError,
    Step,
    _public_line,
    _search_field,
    valid_input_token,
)

_IGNORE_WINDOW_TITLES = ("Freefall 桌面", "Freefall 悬浮小窗", "Freefall HUD")


@dataclass
class DemoAction:
    """One semantic UIA action observed during human demonstration."""

    action: str  # "press" | "type"
    role: str
    label: str
    typed: str = ""


def build_routine_from_demo(
    actions: list[DemoAction],
    *,
    name: str,
    target: str = "Windows desktop",
    parameterize_input: bool = True,
) -> Routine:
    """Compile observed human ``DemoAction`` items into a validated ``Routine``."""
    cleaned_name = " ".join(str(name or "").split()).strip()[:60] or "demo"
    if not actions:
        raise RoutineError("没有录到可回放的控件点击（请点击有名称的按钮、菜单或输入框）")
    usable: list[DemoAction] = []
    for act in actions:
        role = act.role if act.role.startswith("AX") else f"AX{act.role}"
        label = " ".join(str(act.label or "").split()).strip()[:200]
        if role not in ACTIONABLE or not _public_line(label, 200):
            continue
        if act.action == "type":
            if not _search_field({"role": role, "title": label}):
                continue
            usable.append(DemoAction("type", role, label, str(act.typed or "").strip()))
        elif act.action in ("press", "focus"):
            # Collapse accidental double-capture on the exact same button within a demo
            usable.append(DemoAction(act.action, role, label))
        if len(usable) >= MAX_STEPS:
            break

    if not usable:
        raise RoutineError("录到的控件缺少稳定无障碍名称，无法保存为安全回放技能")

    has_type = any(a.action == "type" for a in usable)
    words = ["示教", cleaned_name.replace(" ", "_")]
    steps: list[Step] = []
    slot_word_index: int | None = None
    if has_type and parameterize_input:
        words.append(INPUT_SLOT)
        slot_word_index = len(words)

    for act in usable:
        if act.action == "type":
            if parameterize_input and slot_word_index is not None:
                word_idx = slot_word_index
            else:
                token = act.typed.split()[0] if act.typed.split() else ""
                if valid_input_token(token):
                    words.append(token)
                    word_idx = len(words)
                else:
                    words.append(INPUT_SLOT)
                    word_idx = len(words)
            steps.append(Step("type", act.role, act.label, word=word_idx))
        else:
            steps.append(Step(act.action, act.role, act.label))

    request = " ".join(words)
    routine = Routine(request=request, target=target or "Windows desktop", steps=tuple(steps))
    # Run full round-trip schema & safety validation before returning.
    return Routine.read(routine.payload(), where=cleaned_name)


def _probe_uia_at_point(x: int, y: int) -> tuple[str, str, str, Any] | None:
    """Return ``(ax_role, label, current_value, uia_element)`` at screen point ``(x, y)``."""
    if sys.platform != "win32":
        return None
    from ._win32 import ensure_dpi_aware
    from .act.windows_uia import _load_uia

    ensure_dpi_aware()
    user32 = ctypes.windll.user32
    pt = wintypes.POINT(int(x), int(y))
    hwnd = user32.WindowFromPoint(pt)
    if hwnd:
        root_hwnd = user32.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT = 2
        n = int(user32.GetWindowTextLengthW(root_hwnd))
        if n > 0:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(root_hwnd, buf, n + 1)
            win_title = buf.value.strip()
            if any(ign in win_title for ign in _IGNORE_WINDOW_TITLES):
                return None

    _comtypes, mod, uia, cache, control_types = _load_uia()
    el = uia.ElementFromPointBuildCache(pt, cache)
    if el is None:
        return None
    walker = uia.ControlViewWalker
    best = None
    cur = el
    for _depth in range(4):
        if cur is None:
            break
        try:
            role_id = int(cur.CachedControlType)
            raw_role = control_types.get(role_id, str(role_id))
            ax_role = raw_role if raw_role.startswith("AX") else f"AX{raw_role}"
            name = str(cur.CachedName or "").strip()
            if not name:
                name = str(cur.CachedAutomationId or "").strip()
            if not name:
                try:
                    name = str(cur.CachedHelpText or "").strip()
                except Exception:
                    name = ""
            if ax_role in ACTIONABLE and name:
                best = (ax_role, name, cur)
                break
        except Exception:
            pass
        try:
            cur = walker.GetParentElementBuildCache(cur, cache)
        except Exception:
            break

    if best is None:
        return None
    ax_role, label, node = best
    val = ""
    if _search_field({"role": ax_role, "title": label}):
        val = _read_uia_value(mod, node)
    return ax_role, label, val, node


def _read_uia_value(mod: Any, node: Any) -> str:
    if node is None:
        return ""
    try:
        pat = node.GetCurrentPattern(mod.UIA_ValuePatternId).QueryInterface(mod.IUIAutomationValuePattern)
        v = pat.CurrentValue
        if callable(v):
            v = v()
        return str(v or "")
    except Exception:
        try:
            v = node.GetCurrentPropertyValue(mod.UIA_ValueValuePropertyId)
            return str(v or "") if v is not None else ""
        except Exception:
            return ""


class DemoRecorder:
    """Passive Windows demonstration recorder owning one mouse/Enter listener and UIA worker."""

    def __init__(self, name: str, *, target: str = "Windows desktop", parameterize_input: bool = True) -> None:
        self.name = name
        self.target = target or "Windows desktop"
        self.parameterize_input = bool(parameterize_input)
        self._lock = threading.Lock()
        self._actions: list[DemoAction] = []
        self._queue: queue.SimpleQueue[tuple[str, int, int] | None] = queue.SimpleQueue()
        self._running = False
        self._hook_tid: int | None = None
        self._hook_thread: threading.Thread | None = None
        self._worker_thread: threading.Thread | None = None
        self.error: str = ""

    @property
    def active(self) -> bool:
        return self._running

    def step_count(self) -> int:
        with self._lock:
            return len(self._actions)

    def preview_labels(self) -> list[str]:
        with self._lock:
            return [
                f"{'输入' if a.action == 'type' else '点击'} {a.label}"
                for a in self._actions[-6:]
            ]

    def start(self) -> tuple[bool, str]:
        if sys.platform != "win32":
            return False, "人工示教录制仅支持 Windows。"
        if self._running:
            return False, "已经在录制中了。"
        self._running = True
        ready = threading.Event()
        self._worker_thread = threading.Thread(
            target=self._uia_worker, name="freefall-demo-uia", daemon=True
        )
        self._hook_thread = threading.Thread(
            target=self._hook_loop, args=(ready,), name="freefall-demo-hook", daemon=True
        )
        self._worker_thread.start()
        self._hook_thread.start()
        ready.wait(timeout=2.5)
        if self.error:
            self.cancel()
            return False, self.error
        return True, ""

    def cancel(self) -> None:
        self._stop_threads()
        with self._lock:
            self._actions.clear()

    def finish(self) -> Routine:
        self._queue.put(("flush", 0, 0))
        self._stop_threads()
        with self._lock:
            captured = list(self._actions)
        return build_routine_from_demo(
            captured,
            name=self.name,
            target=self.target,
            parameterize_input=self.parameterize_input,
        )

    def _stop_threads(self) -> None:
        self._running = False
        tid = self._hook_tid
        if tid and sys.platform == "win32":
            try:
                from .act.interrupt_win import WM_QUIT, _api

                user32, _k = _api()
                user32.PostThreadMessageW(int(tid), WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._hook_thread is not None and self._hook_thread.is_alive():
            self._hook_thread.join(timeout=1.5)
        self._queue.put(None)
        if self._worker_thread is not None and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=2.0)
        self._hook_tid = None

    def _hook_loop(self, ready: threading.Event) -> None:
        from .act.interrupt_win import (
            HOOKPROC,
            KBDLLHOOKSTRUCT,
            MSLLHOOKSTRUCT,
            WH_KEYBOARD_LL,
            WH_MOUSE_LL,
            WM_KEYDOWN,
            WM_LBUTTONDOWN,
            _api,
        )

        user32, kernel32 = _api()
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)

        def on_mouse(n_code, wparam, lparam):
            if n_code >= 0 and int(wparam) == WM_LBUTTONDOWN and self._running:
                try:
                    info = MSLLHOOKSTRUCT.from_address(int(lparam))
                    if int(info.dwExtraInfo) != OUR_TAG:
                        self._queue.put(("click", int(info.pt.x), int(info.pt.y)))
                except Exception:
                    pass
            return user32.CallNextHookEx(None, n_code, wparam, lparam)

        def on_key(n_code, wparam, lparam):
            if n_code >= 0 and int(wparam) == WM_KEYDOWN and self._running:
                try:
                    info = KBDLLHOOKSTRUCT.from_address(int(lparam))
                    if int(info.dwExtraInfo) != OUR_TAG:
                        vk = int(info.vkCode)
                        if vk == 0x0D:  # VK_RETURN flushes pending field input
                            self._queue.put(("enter", 0, 0))
                        elif 0x20 <= vk <= 0x5A:
                            self._queue.put(("ascii", vk, 0))
                except Exception:
                    pass
            return user32.CallNextHookEx(None, n_code, wparam, lparam)

        mouse_cb = HOOKPROC(on_mouse)
        key_cb = HOOKPROC(on_key)
        hmod = kernel32.GetModuleHandleW(None)
        hm = user32.SetWindowsHookExW(WH_MOUSE_LL, mouse_cb, hmod, 0)
        if not hm:
            self.error = f"无法挂载鼠标示教监听（错误码 {ctypes.get_last_error()}）"
            ready.set()
            return
        hk = user32.SetWindowsHookExW(WH_KEYBOARD_LL, key_cb, hmod, 0)
        if not hk:
            user32.UnhookWindowsHookEx(hm)
            self.error = f"无法挂载键盘示教监听（错误码 {ctypes.get_last_error()}）"
            ready.set()
            return
        self._hook_tid = int(kernel32.GetCurrentThreadId())
        ready.set()
        try:
            while self._running:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
        finally:
            user32.UnhookWindowsHookEx(hk)
            user32.UnhookWindowsHookEx(hm)

    def _uia_worker(self) -> None:
        from .act.windows_uia import _load_uia

        try:
            _c, mod, _u, _ca, _ct = _load_uia()
        except Exception:
            mod = None

        active_field: tuple[str, str, str, Any] | None = None
        ascii_fallback: list[str] = []

        def flush_active() -> None:
            nonlocal active_field
            if active_field is None:
                ascii_fallback.clear()
                return
            role, label, initial_val, node = active_field
            active_field = None
            time.sleep(0.04)
            final_val = _read_uia_value(mod, node) if mod is not None else ""
            typed = ""
            if final_val and final_val != initial_val:
                typed = final_val.strip()
            elif ascii_fallback:
                typed = "".join(ascii_fallback).strip()
            ascii_fallback.clear()
            with self._lock:
                if len(self._actions) >= MAX_STEPS:
                    return
                if typed:
                    self._actions.append(DemoAction("type", role, label, typed))
                else:
                    self._actions.append(DemoAction("press", role, label))

        while True:
            item = self._queue.get()
            if item is None:
                flush_active()
                break
            kind, a, b = item
            if kind in ("flush", "enter"):
                flush_active()
                continue
            if kind == "ascii":
                if active_field is not None and len(ascii_fallback) < 40:
                    ch = chr(a).lower() if 0x41 <= a <= 0x5A else chr(a)
                    if ch.isprintable():
                        ascii_fallback.append(ch)
                continue
            if kind == "click":
                hit = None
                try:
                    hit = _probe_uia_at_point(a, b)
                except Exception:
                    hit = None
                if hit is None:
                    continue
                role, label, val, node = hit
                if active_field is not None and (active_field[0], active_field[1]) == (role, label):
                    # Clicking inside the same input box again: keep accumulating into it.
                    continue
                flush_active()
                if _search_field({"role": role, "title": label}):
                    active_field = (role, label, val, node)
                    ascii_fallback.clear()
                else:
                    with self._lock:
                        if len(self._actions) < MAX_STEPS:
                            self._actions.append(DemoAction("press", role, label))
