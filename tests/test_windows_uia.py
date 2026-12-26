"""The Windows CLI turns a foreground UIA probe into the normal element table."""

from freefall.act import windows_uia
from freefall.types import DisplayGeometry


def test_foreground_probe_rects_are_scaled_to_the_screenshot(monkeypatch):
    raw = {
        "screen": [2560, 1600],
        "window": "计算器",
        "elements": [
            {"role": "Button", "name": "七", "id": "num7Button", "value": "", "enabled": True,
             "x": 1478, "y": 719, "w": 115, "h": 71},
            {"role": "Text", "name": "显示为 15", "id": "TestCalculatorDisplay", "value": "15", "enabled": True,
             "x": 1471, "y": 417, "w": 480, "h": 108},
        ],
    }
    monkeypatch.setattr(windows_uia, "probe_foreground", lambda: raw)
    store = windows_uia.WindowsUIA()
    assert store._fetch(1280, 800)
    t = store.latest
    assert t is not None and len(t) == 2 and t.fits(1280, 800)
    seven = next(e for e in t.elements.values() if e.get("title") == "七")
    assert (seven["x"], seven["y"]) == (739, 360)
    assert seven["w"] == 58 and seven["h"] == 36
    assert "七" in "\n".join(t.lines("pixels"))
    assert "显示为 15" in "\n".join(t.lines("pixels"))


def test_foreground_probe_failure_is_nonfatal(monkeypatch):
    monkeypatch.setattr(windows_uia, "probe_foreground", lambda: (_ for _ in ()).throw(RuntimeError("no window")))
    store = windows_uia.WindowsUIA()
    assert store._fetch(1280, 800) is False
    assert store.latest is None and "no window" in store.last_error


def test_foreground_probe_subtracts_the_capture_display_origin(monkeypatch):
    raw = {
        "screen": [3840, 2160],
        "window": "计算器",
        "elements": [
            {"role": "Button", "name": "七", "id": "num7Button", "value": "", "enabled": True,
             "x": 2100, "y": 20, "w": 200, "h": 100},
            {"role": "Button", "name": "Other display", "id": "", "value": "", "enabled": True,
             "x": 10, "y": 20, "w": 200, "h": 100},
        ],
    }
    monkeypatch.setattr(windows_uia, "probe_foreground", lambda: raw)
    display = DisplayGeometry(2, 1920, 0, 1920, 1080, 1.0, is_main=False)
    store = windows_uia.WindowsUIA()
    assert store._fetch(960, 540, display=display)
    assert store.latest is not None
    seven = next(e for e in store.latest.elements.values() if e.get("title") == "七")
    assert (seven["x"], seven["y"], seven["w"], seven["h"]) == (90, 10, 100, 50)
    # The element from the primary display is outside this frame and must go.
    assert not any(e.get("title") == "Other display" for e in store.latest.elements.values())


def test_unnamed_windows_edit_is_kept_and_its_help_text_names_it(monkeypatch):
    """Win32/Chromium inputs arrive as UIA ControlType Edit, often unnamed."""
    raw = {
        "screen": [1280, 800],
        "window": "chat",
        "elements": [
            {"role": "Edit", "name": "", "id": "", "help": "输入消息", "value": "",
             "enabled": True, "x": 100, "y": 700, "w": 500, "h": 60},
            {"role": "Pane", "name": "message list", "id": "", "value": "",
             "enabled": True, "x": 100, "y": 100, "w": 500, "h": 600},
        ],
    }
    monkeypatch.setattr(windows_uia, "probe_foreground", lambda: raw)
    store = windows_uia.WindowsUIA()
    assert store._fetch(1280, 800)
    assert store.latest is not None
    edit = next(e for e in store.latest.elements.values() if e.get("role") == "AXEdit")
    assert edit["help"] == "输入消息"
    assert "#1 edit" in "\n".join(store.latest.lines("pixels"))


def test_windows_edit_role_is_actionable_and_treated_as_a_text_input():
    from freefall.elements import ACTIONABLE
    from freefall.safety.gate import FAST_INPUT_ROLES, SINGLE_LINE_ROLES, TEXT_INPUT_ROLES

    assert "AXEdit" in ACTIONABLE
    assert {"AXEdit"} <= TEXT_INPUT_ROLES
    assert {"AXEdit"} <= SINGLE_LINE_ROLES
    assert {"AXEdit"} <= FAST_INPUT_ROLES


def test_short_timeout_live_wait_for_reuses_recent_same_window_probe(monkeypatch):
    import asyncio

    calls = 0
    raw = {
        "screen": [1280, 800],
        "window": "计算器",
        "elements": [{"role": "Button", "name": "七", "id": "num7", "value": "", "enabled": True, "x": 10, "y": 10, "w": 40, "h": 30}],
    }

    def counted_probe():
        nonlocal calls
        calls += 1
        return raw

    monkeypatch.setattr(windows_uia, "probe_foreground", counted_probe)
    store = windows_uia.WindowsUIA()
    t1 = asyncio.run(store.wait_for(1, 1280, 800, timeout=0.25))
    t2 = asyncio.run(store.wait_for(2, 1280, 800, timeout=0.25))
    assert t1 is not None and t2 is t1 and t2.frame_seq == 2
    assert calls == 1
    # Full planner probe (timeout=3.0) always refreshes.
    asyncio.run(store.wait_for(3, 1280, 800, timeout=3.0))
    assert calls == 2
