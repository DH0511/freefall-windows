"""Exercise the MSS decoder with generated pixels and no desktop access."""

from contextlib import nullcontext
from types import SimpleNamespace

import mss
import pytest
from mss.screenshot import ScreenShot
from PIL import Image

import freefall.capture.backends as backends_mod
from freefall.capture.backends import MSSBackend
from freefall.capture.gate import downscale
from freefall.types import DisplayGeometry


@pytest.mark.parametrize("max_edge", [3, 2])
def test_mss_reads_raw_pixels_without_retaining_the_capture_buffer(monkeypatch, max_edge):
    class Shot(ScreenShot):
        @property
        def bgra(self):
            pytest.fail("bgra copies the entire screen buffer")

    # Two rows with distinct color channels and unused fourth bytes.
    raw = bytearray([1, 2, 3, 0, 4, 5, 6, 255, 7, 8, 9, 80, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21])
    shot = Shot.from_size(raw, 3, 2)
    expected = downscale(Image.frombytes("RGB", shot.size, bytes(raw), "raw", "BGRX"), max_edge)
    monkeypatch.setattr(mss, "MSS", lambda: nullcontext(SimpleNamespace(grab=lambda region: shot)))

    image = MSSBackend().grab(DisplayGeometry(1, 0, 0, 3, 2, scale=1), max_edge)
    raw[:] = bytes(len(raw))  # A later grab can overwrite the buffer.
    assert image.mode == "RGB" and image.size == expected.size
    assert image.tobytes() == expected.tobytes()


def test_mss_reuses_one_screen_object_per_thread(monkeypatch):
    raw = bytearray([1, 2, 3, 0, 4, 5, 6, 255, 7, 8, 9, 80, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21])
    shot = ScreenShot.from_size(raw, 3, 2)
    created = []

    def fake_mss():
        created.append(1)
        return nullcontext(SimpleNamespace(grab=lambda region: shot))

    monkeypatch.setattr(mss, "MSS", fake_mss)
    backend = MSSBackend()
    display = DisplayGeometry(1, 0, 0, 3, 2, scale=1)
    backend.grab(display, 3)
    backend.grab(display, 3)
    assert len(created) == 1


def test_mss_sparse_frame_check_skips_decoding_an_unchanged_buffer(monkeypatch):
    raw = bytearray([1, 2, 3, 0] * 32 * 32)
    shot = ScreenShot.from_size(raw, 32, 32)
    monkeypatch.setattr(mss, "MSS", lambda: nullcontext(SimpleNamespace(grab=lambda region: shot)))
    decoded = []
    real_downscale = backends_mod.downscale

    def counting_downscale(img, max_edge):
        decoded.append(1)
        return real_downscale(img, max_edge)

    monkeypatch.setattr(backends_mod, "downscale", counting_downscale)
    backend = MSSBackend()
    display = DisplayGeometry(1, 0, 0, 32, 32, scale=1)
    first = backend.grab(display, 16)
    again = backend.grab(display, 16)
    assert first is again and len(decoded) == 1
    raw[0] ^= 255
    changed = backend.grab(display, 16)
    assert changed is not first and len(decoded) == 2


def test_windows_privacy_window_blacks_out_everything_outside(monkeypatch):
    from PIL import Image

    monkeypatch.setattr(backends_mod, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(backends_mod, "_win_window_rects", lambda names: [(10, 5, 30, 20)])
    display = DisplayGeometry(1, 0, 0, 40, 30, scale=1)
    image = Image.new("RGB", (40, 30), (200, 40, 10))
    got = backends_mod._mask_window_privacy(image, display, (), "notepad")
    assert got.getpixel((12, 8)) == (200, 40, 10)
    assert got.getpixel((2, 2)) == (0, 0, 0)
    assert got.getpixel((35, 25)) == (0, 0, 0)


def test_windows_exclude_app_redacts_only_the_named_windows(monkeypatch):
    from PIL import Image

    monkeypatch.setattr(backends_mod, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(backends_mod, "_win_window_rects", lambda names: [(5, 6, 15, 18)])
    display = DisplayGeometry(1, 0, 0, 30, 25, scale=1)
    image = Image.new("RGB", (30, 25), (200, 40, 10))
    got = backends_mod._mask_window_privacy(image, display, ["vault"])
    assert got.getpixel((7, 8)) == (0, 0, 0)
    assert got.getpixel((20, 8)) == (200, 40, 10)


def test_windows_privacy_window_missing_fails_safe_to_black(monkeypatch):
    from PIL import Image

    monkeypatch.setattr(backends_mod, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(backends_mod, "_win_window_rects", lambda names: [])
    display = DisplayGeometry(1, 0, 0, 20, 20, scale=1)
    image = Image.new("RGB", (20, 20), (250, 250, 250))
    got = backends_mod._mask_window_privacy(image, display, (), "closed-app")
    assert got.getextrema() == ((0, 0), (0, 0), (0, 0))


def test_windows_privacy_window_reveals_all_windows_of_the_target_app(monkeypatch):
    from PIL import Image

    monkeypatch.setattr(backends_mod, "sys", SimpleNamespace(platform="win32"))
    seen_prefer = []

    def fake_rects(names, *, prefer_exe=False):
        seen_prefer.append((list(names), prefer_exe))
        return [(2, 2, 10, 10), (20, 15, 35, 25)]

    monkeypatch.setattr(backends_mod, "_win_window_rects", fake_rects)
    display = DisplayGeometry(1, 0, 0, 40, 30, scale=1)
    image = Image.new("RGB", (40, 30), (120, 180, 240))
    got = backends_mod._mask_window_privacy(image, display, (), "notepad")
    assert seen_prefer == [(["notepad"], True)]
    assert got.getpixel((5, 5)) == (120, 180, 240)
    assert got.getpixel((25, 20)) == (120, 180, 240)
    assert got.getpixel((15, 12)) == (0, 0, 0)
