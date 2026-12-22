from PIL import Image

from freefall.capture import wgc
from freefall.types import DisplayGeometry


def test_wgc_places_window_pixels_at_real_desktop_coordinates(monkeypatch):
    """WGC's window-local surface must remain in the normal display coordinate space."""
    monkeypatch.setattr(wgc, "_candidate_windows", lambda _name: [
        (123, (100, 50, 300, 150), True, False)
    ])
    monkeypatch.setattr(
        wgc, "capture_hwnd", lambda _hwnd: Image.new("RGB", (200, 100), (255, 0, 0))
    )
    display = DisplayGeometry(1, 0.0, 0.0, 400.0, 300.0, scale=1.0)
    out = wgc.WGCWindowBackend("calculatorapp").grab(display, 2000)
    assert out.size == (400, 300)
    assert out.getpixel((0, 0)) == (0, 0, 0)
    assert out.getpixel((150, 90)) == (255, 0, 0)
    assert out.getpixel((350, 250)) == (0, 0, 0)


def test_wgc_falls_back_when_window_disappears(monkeypatch):
    fallback_image = Image.new("RGB", (20, 10), (0, 128, 0))

    class Fallback:
        def grab(self, _display, _max_edge):
            return fallback_image

    monkeypatch.setattr(wgc, "_candidate_windows", lambda _name: [])
    backend = wgc.WGCWindowBackend("missing-window", fallback=Fallback())
    display = DisplayGeometry(1, 0.0, 0.0, 20.0, 10.0, scale=1.0)
    assert backend.grab(display, 2000) is fallback_image
    assert "not found" in backend._last_error


def test_wgc_clips_offscreen_window_rect_to_display(monkeypatch):
    monkeypatch.setattr(wgc, "_candidate_windows", lambda _name: [
        (-10, (-50, -20, 100, 100), True, False)
    ])
    monkeypatch.setattr(
        wgc, "capture_hwnd", lambda _hwnd: Image.new("RGB", (150, 120), (10, 20, 30))
    )
    display = DisplayGeometry(1, 0.0, 0.0, 200.0, 150.0, scale=1.0)
    out = wgc.WGCWindowBackend("notepad").grab(display, 2000)
    assert out.size == (200, 150)
    assert out.getpixel((10, 10)) == (10, 20, 30)
    assert out.getpixel((120, 100)) == (0, 0, 0)
