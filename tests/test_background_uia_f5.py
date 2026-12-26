"""Extended UIA background patterns and occlusion guard against clicking covering windows."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from freefall.act import windows_uia
from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.elements import parse_table
from freefall.types import Frame


def _setup_fake_uia(monkeypatch, hit_element, mod_attrs: dict):
    mod = SimpleNamespace(**mod_attrs)
    uia = SimpleNamespace(
        ElementFromHandle=lambda _hwnd: "ROOT",
        ControlViewWalker=SimpleNamespace(),
    )
    monkeypatch.setattr(windows_uia, "_load_uia", lambda: (None, mod, uia, None, {}))
    monkeypatch.setattr(windows_uia, "_resolve_target_hwnd", lambda _pw="": 9001)
    monkeypatch.setattr(windows_uia, "_descendants_cached", lambda *a, **k: [hit_element])


def test_native_action_supports_selection_expand_and_legacy_default_action(monkeypatch):
    events = []

    # 1. SelectionItemPattern (tab / list item)
    class FakeSelHit:
        CachedIsEnabled = True

        def GetRuntimeId(self):
            return (7, 1)

        def GetCurrentPattern(self, pid):
            if pid == "SEL_ID":
                return SimpleNamespace(
                    QueryInterface=lambda _i: SimpleNamespace(Select=lambda: events.append("selected"))
                )
            return None

    store = windows_uia.WindowsUIA(privacy_window="calc")
    store._rid_by_n[1] = (7, 1)
    _setup_fake_uia(
        monkeypatch,
        FakeSelHit(),
        {"UIA_SelectionItemPatternId": "SEL_ID", "IUIAutomationSelectionItemPattern": object},
    )
    assert store.native_action(1, "el_press") == "ok"
    assert events == ["selected"]

    # 2. ExpandCollapsePattern (combo box / menu)
    class FakeExpHit:
        CachedIsEnabled = True

        def GetRuntimeId(self):
            return (7, 2)

        def GetCurrentPattern(self, pid):
            if pid == "EXP_ID":
                return SimpleNamespace(
                    QueryInterface=lambda _i: SimpleNamespace(
                        CurrentExpandCollapseState=0,
                        Expand=lambda: events.append("expanded"),
                        Collapse=lambda: events.append("collapsed"),
                    )
                )
            return None

    store._rid_by_n[2] = (7, 2)
    _setup_fake_uia(
        monkeypatch,
        FakeExpHit(),
        {"UIA_ExpandCollapsePatternId": "EXP_ID", "IUIAutomationExpandCollapsePattern": object},
    )
    assert store.native_action(2, "el_press") == "ok"
    assert events[-1] == "expanded"

    # 3. LegacyIAccessiblePattern.DoDefaultAction & SetValue
    class FakeLegacyHit:
        CachedIsEnabled = True

        def GetRuntimeId(self):
            return (7, 3)

        def GetCurrentPattern(self, pid):
            if pid == "LEG_ID":
                return SimpleNamespace(
                    QueryInterface=lambda _i: SimpleNamespace(
                        CurrentDefaultAction="Press",
                        DoDefaultAction=lambda: events.append("legacy_press"),
                        SetValue=lambda v: events.append(("legacy_val", v)),
                    )
                )
            return None

    store._rid_by_n[3] = (7, 3)
    _setup_fake_uia(
        monkeypatch,
        FakeLegacyHit(),
        {"UIA_LegacyIAccessiblePatternId": "LEG_ID", "IUIAutomationLegacyIAccessiblePattern": object},
    )
    assert store.native_action(3, "el_press") == "ok"
    assert store.native_action(3, "el_type", "你好") == "ok"
    assert events[-2:] == ["legacy_press", ("legacy_val", "你好")]


def test_executor_refuses_physical_click_when_privacy_window_remains_occluded(monkeypatch):
    import freefall.act.windows_uia as wuia

    monkeypatch.setattr(
        wuia,
        "ensure_privacy_target_ready",
        lambda pw, pt=None, *, background=False: f"target window {pw!r} is occluded by another window",
    )
    table = parse_table(
        {
            "table": "t1",
            "frame_seq": 1,
            "frame": [200, 200],
            "elements": [{"n": 1, "role": "AXButton", "title": "CustomCanvasBtn", "x": 40, "y": 40, "w": 30, "h": 30}],
        }
    )

    class UnsupportedNative:
        def native_action(self, n, verb, text=""):
            return "unsupported"

    backend = DryRunBackend()
    executor = Executor(backend, SessionClock(), live=True)
    executor.privacy_window = "calc"
    executor.uia = UnsupportedNative()

    cmd = parse_line("press #1", width=200, height=200, elements=table)
    res = asyncio.run(executor.execute(cmd, Frame(jpeg=b"", width=200, height=200, t=0.0)))
    assert res.error is not None and "occluded" in res.error
    assert res.injected is False
    # Zero physical mouse events posted onto the covering foreground window!
    assert backend.posted == []
