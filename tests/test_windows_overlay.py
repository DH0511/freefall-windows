import sys
from types import SimpleNamespace

from freefall.act import windows_overlay
from freefall.act.windows_overlay import WindowsOverlay
from freefall.commands import Command
from freefall.types import DisplayGeometry


def _overlay():
    overlay = WindowsOverlay.__new__(WindowsOverlay)
    overlay._shapes = []
    overlay._ensure = lambda: None
    overlay._write = lambda: None
    return overlay


def test_element_step_is_a_compact_badge_inside_the_element_corner_without_covering_its_text():
    overlay = _overlay()
    frame = SimpleNamespace(width=1280, height=800)
    cmd = Command(
        "step",
        {"el": 40, "element": {"x": 310, "y": 470, "w": 60, "h": 70}, "n": 1, "label": "按 7"},
        "step 1 #40 \"按 7\"",
        1,
    )
    assert overlay.draw(cmd, frame) is None
    labels = [s for s in overlay._shapes if s["kind"] == "text"]
    assert labels and labels[0]["text"] == "1"
    assert labels[0]["size"] == 16
    assert abs(labels[0]["x"] - (310 + 2) / 1280) < 1e-6
    assert abs(labels[0]["y"] - (470 + 2) / 800) < 1e-6


def test_element_box_becomes_the_element_rectangle_and_element_point_gets_a_ring():
    overlay = _overlay()
    frame = SimpleNamespace(width=1280, height=800)
    element = {"x": 300, "y": 100, "w": 200, "h": 80}
    box = Command("box", {"el": 8, "element": element, "label": "结果显示在这里"}, "box #8", 1)
    assert overlay.draw(box, frame) is None
    rect = next(s for s in overlay._shapes if s["kind"] == "rect")
    assert (rect["x"], rect["w"]) == (300 / 1280, 200 / 1280)
    assert (rect["y"], rect["h"]) == (100 / 800, 80 / 800)
    assert next(s for s in overlay._shapes if s["kind"] == "text")["text"] == "结果显示在这里"

    overlay._shapes.clear()
    point = Command("el_point", {"el": 40, "element": element, "label": "点这里"}, "point #40", 2)
    assert overlay.draw(point, frame) is None
    assert any(s["kind"] == "ellipse" for s in overlay._shapes)
    assert next(s for s in overlay._shapes if s["kind"] == "text")["text"] == "点这里"


def test_annotations_shift_from_frame_to_virtual_desktop(monkeypatch):
    overlay = _overlay()
    overlay._write = lambda: None
    frame = SimpleNamespace(
        width=960, height=540,
        display=DisplayGeometry(2, 1920, 0, 1920, 1080, 1.0, is_main=False),
    )
    metrics = {76: 0, 77: 0, 78: 3840, 79: 1080}
    monkeypatch.setattr(windows_overlay.ctypes, "windll", SimpleNamespace(
        user32=SimpleNamespace(GetSystemMetrics=lambda n: metrics[n])
    )) if sys.platform == "win32" else None
    if sys.platform != "win32":
        return
    cmd = Command("box", {"x": 480, "y": 100, "w": 200, "h": 100}, "box", 1)
    assert overlay.draw(cmd, frame) is None
    rect = next(s for s in overlay._shapes if s["kind"] == "rect")
    assert abs(rect["x"] - 0.75) < 1e-9
    assert abs(rect["w"] - 400 / 3840) < 1e-9
    assert abs(rect["y"] - 200 / 1080) < 1e-9


def test_erase_rectangle_normalizes_pixels_without_wiping_unrelated_shapes():
    overlay = _overlay()
    frame = SimpleNamespace(width=1000, height=800)
    assert overlay.draw(Command("box", {"x": 150, "y": 120, "w": 80, "h": 60}, "box1", 1), frame) is None
    assert overlay.draw(Command("box", {"x": 700, "y": 500, "w": 80, "h": 60}, "box2", 2), frame) is None
    assert len(overlay._shapes) == 2

    # Tiny top-left erase must not match normalized [0,1] shapes elsewhere.
    assert overlay.draw(Command("erase", {"x": 0, "y": 0, "w": 10, "h": 10}, "erase0", 3), frame) is None
    assert len(overlay._shapes) == 2

    # Pixel-space erase over box1 removes only box1 and keeps box2.
    assert overlay.draw(Command("erase", {"x": 100, "y": 100, "w": 200, "h": 200}, "erase1", 4), frame) is None
    assert len(overlay._shapes) == 1
    assert abs(overlay._shapes[0]["x"] - 0.7) < 1e-9


def test_overlay_ps_script_guards_fade_out_completion_against_later_scenes():
    assert "$state.Fading = $true" in windows_overlay._PS
    assert "$state.Fading = $false" in windows_overlay._PS
    assert "if ($state.Fading) { $root.Children.Clear() }" in windows_overlay._PS


def test_hud_is_separate_from_teaching_marks_and_reply_summary_is_short():
    overlay = _overlay()
    overlay._hud = None
    overlay._write = lambda: None
    overlay.set_hud("listening")
    assert overlay._hud and any("正在听" in s.get("text", "") for s in overlay._hud)
    rect = next(s for s in overlay._hud if s["kind"] == "rect")
    assert rect["x"] == 0.38 and rect["y"] == 0.018 and rect["w"] == 0.24
    assert overlay.draw(
        Command("clear", {}, "clear", 1), SimpleNamespace(width=1280, height=800)
    ) is None
    assert overlay._shapes == []
    assert overlay._hud  # clearing annotations leaves the status capsule alone
    overlay.set_hud("reply", "甲" * 100)
    label = next(s["text"] for s in overlay._hud if s["kind"] == "text")
    assert label.startswith("💬 ") and len(label[2:]) == 48
    overlay.clear_hud()
    assert overlay._hud is None


def test_overlay_maps_auto_roi_viewport_shapes_and_erase_to_full_frame():
    overlay = _overlay()
    crop_frame = SimpleNamespace(
        width=640,
        height=400,
        display=None,
        meta={"viewport": {"x": 320, "y": 200, "width": 640, "height": 400, "full_width": 1280, "full_height": 800}},
    )
    assert overlay.draw(Command("box", {"x": 100, "y": 50, "w": 200, "h": 100}, "box", 1), crop_frame) is None
    rect = next(s for s in overlay._shapes if s["kind"] == "rect")
    assert abs(rect["x"] - (320 + 100) / 1280) < 1e-9
    assert abs(rect["y"] - (200 + 50) / 800) < 1e-9
    assert abs(rect["w"] - 200 / 1280) < 1e-9
    assert abs(rect["h"] - 100 / 800) < 1e-9

    assert overlay.draw(Command("erase", {"x": 80, "y": 40, "w": 60, "h": 40}, "erase", 2), crop_frame) is None
    assert overlay._shapes == []
