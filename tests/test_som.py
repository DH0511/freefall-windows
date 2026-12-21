"""Set-of-Mark badges are drawn only on a private copy sent to the planner."""

import types
from io import BytesIO

from PIL import Image, ImageChops

from freefall.brain import loop as loop_mod
from freefall.brain.loop import Brain
from freefall.capture.som import annotate_frame_with_som
from freefall.elements import parse_table
from freefall.types import Frame


def _frame(w=240, h=160):
    im = Image.new("RGB", (w, h), (245, 245, 245))
    buf = BytesIO()
    im.save(buf, "JPEG", quality=95)
    return Frame(jpeg=buf.getvalue(), width=w, height=h, t=1.5, seq=7, label="screen")


def _table(*items):
    return parse_table({
        "table": "t", "frame_seq": 7, "frame": [240, 160], "elements": list(items),
    })


def test_som_draws_on_new_frame_and_keeps_original_bytes():
    frame = _frame()
    before = frame.jpeg
    table = _table({"n": 1, "role": "AXButton", "x": 40, "y": 40, "w": 70, "h": 24})
    out = annotate_frame_with_som(frame, table)

    assert frame.jpeg == before
    assert out is not frame and out.jpeg != before
    assert (out.width, out.height, out.seq, out.t, out.label) == (
        frame.width, frame.height, frame.seq, frame.t, frame.label
    )
    old = Image.open(BytesIO(before)).convert("RGB")
    new = Image.open(BytesIO(out.jpeg)).convert("RGB")
    assert new.size == old.size
    # A badge (dark fill / yellow edge) changed pixels near the button's top-left.
    diff = ImageChops.difference(old, new).getbbox()
    assert diff is not None and diff[0] <= 45 and diff[1] <= 45


def test_som_skips_disabled_controls():
    frame = _frame()
    table = _table({"n": 1, "role": "AXButton", "x": 40, "y": 40, "w": 70, "h": 24,
                    "enabled": False})
    assert annotate_frame_with_som(frame, table) is frame


def test_som_flag_disabled_does_not_call_annotator(monkeypatch):
    frame = _frame()
    table = _table({"n": 1, "role": "AXButton", "x": 20, "y": 20, "w": 50, "h": 20})
    monkeypatch.setattr(loop_mod, "annotate_frame_with_som",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not be called")))
    brain = object.__new__(Brain)
    brain.cfg = types.SimpleNamespace(som_overlay=False, guide=False)
    assert brain._annotate_planner_images([frame], table) == [frame]


def test_som_exception_falls_back_to_original(monkeypatch):
    frame = _frame()
    table = _table({"n": 1, "role": "AXButton", "x": 20, "y": 20, "w": 50, "h": 20})
    monkeypatch.setattr(loop_mod, "annotate_frame_with_som",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("bad jpeg")))
    brain = object.__new__(Brain)
    brain.cfg = types.SimpleNamespace(som_overlay=True, guide=False)
    images = [frame]
    assert brain._annotate_planner_images(images, table) is images
    assert images[-1] is frame
