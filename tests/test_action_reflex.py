from freefall.brain.reflex import reflex_note
from freefall.types import Frame


def _frame(**kw):
    return Frame(jpeg=b"", width=100, height=80, t=1.0, **kw)


def test_reflex_note_reports_changed_frame_with_box():
    f = _frame(changed=True, diff=3.25, meta={"changed_rect": [10, 20, 30, 40]})
    text = reflex_note("press #7", f)
    assert text and "screen reacted to press #7" in text
    assert "visual delta 3.25" in text
    assert "changed box x=10, y=20, w=30, h=40" in text
    assert "don't repeat a successful action" in text


def test_reflex_note_is_silent_when_frame_did_not_change():
    assert reflex_note("press #7", _frame(changed=False)) is None


def test_no_change_zoom_builds_2x_closeup_around_missed_click():
    from io import BytesIO
    from PIL import Image
    from freefall.brain.reflex import no_change_zoom
    from freefall.commands import parse_line

    buf = BytesIO()
    Image.new("RGB", (400, 300), (30, 40, 50)).save(buf, format="JPEG")
    f = Frame(jpeg=buf.getvalue(), width=400, height=300, t=1.0)
    zoom, note = no_change_zoom(parse_line("click 120 90"), f)
    assert zoom is not None and note is not None
    assert zoom.width == 400 and zoom.height == 300  # 200x150 crop enlarged 2x
    assert "ACTION REFLEX: attached a 2x close-up around (120, 90)" in note
