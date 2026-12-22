from io import BytesIO

from PIL import Image

from freefall.act.mapping import Mapping
from freefall.capture.viewport import crop_to_viewport, normalize_viewport, project_table
from freefall.elements import ElementTable
from freefall.types import DisplayGeometry, Frame


def _frame(w=400, h=200):
    img = Image.new("RGB", (w, h), (12, 24, 36))
    for x in range(w):
        img.putpixel((x, 0), (x % 255, 0, 0))
    b = BytesIO()
    img.save(b, "JPEG")
    return Frame(b.getvalue(), w, h, 1.0,
                 display=DisplayGeometry(0, 100.0, 50.0, 1000.0, 500.0, 1.0))


def test_viewport_is_clamped_to_frame():
    assert normalize_viewport(20, 30, 600, 600, 400, 200) == (20, 30, 380, 170)
    assert normalize_viewport(-10, -20, 40, 100, 400, 200) == (0, 0, 30, 80)


def test_crop_keeps_its_global_coordinate_mapping():
    full = _frame()
    view = crop_to_viewport(full, (100, 50, 200, 100))
    assert (view.width, view.height) == (200, 100)
    assert view.meta["viewport"]["x"] == 100
    m0, m1 = Mapping.for_frame(full), Mapping.for_frame(view)
    # The crop's origin is full-view pixel (100,50), and a centre inside the
    # crop maps by the same global scale as the original frame.
    assert m1.to_global(0, 0)[0] == m0.to_global(100, 50)[0]
    assert m1.to_global(20, 10)[0] == m0.to_global(120, 60)[0]
    assert m1.to_shot(*m1.to_global(20, 10)) == (20, 10)
    # Coordinates outside the visible crop clamp to its edge, never to a
    # different window hidden elsewhere on the display.
    assert m1.to_global(-20, -10) == m1.to_global(0, 0)


def test_crop_does_not_touch_original_frame():
    full = _frame()
    before = full.jpeg
    view = crop_to_viewport(full, (50, 20, 100, 100))
    assert full.width == 400 and full.meta == {} and full.jpeg is before
    assert view.jpeg != before
    assert crop_to_viewport(view, (0, 0, 10, 10)) is view


def test_table_is_translated_and_outside_elements_dropped():
    t = ElementTable("t", 2, 400, 200, {
        1: {"role": "button", "title": "Save", "x": 110, "y": 70, "w": 30, "h": 20, "rid": (42, 7)},
        2: {"role": "button", "title": "Off", "x": 10, "y": 10, "w": 30, "h": 20},
    })
    p = project_table(t, (100, 50, 200, 100))
    assert p.width == 200 and p.height == 100 and p.frame_seq == 2
    assert p.get(1)["x"] == 10 and p.get(1)["y"] == 20 and p.get(1)["rid"] == (42, 7)
    assert p.get(2) is None
    assert "t" == p.table
