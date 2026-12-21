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
