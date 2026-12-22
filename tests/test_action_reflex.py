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
