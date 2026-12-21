"""Second-pass zoom around the localizer's first point (offline, no model calls)."""

import asyncio
from io import BytesIO
from types import SimpleNamespace

from PIL import Image

from freefall.live.resolve import ProviderGrounder
from freefall.types import Frame


def _jpeg(w=1000, h=800):
    b = BytesIO()
    Image.new("RGB", (w, h), "black").save(b, "JPEG")
    return b.getvalue()


def _grounder(provider, **kw):
    g = ProviderGrounder.__new__(ProviderGrounder)
    g.provider, g.calls, g.input_tokens, g.output_tokens = provider, 0, 0, 0
    g.zoom_enabled = True
    for k, v in kw.items():
        setattr(g, k, v)
    return g


class _Provider:
    coordinate_space = "pixels"

    def __init__(self, replies, usage=None):
        self.replies = list(replies)
        self.usage = usage or [(11, 2), (7, 3)]
        self.n = 0
        self.frames = []
        self.max_tokens = []
        self.timing = SimpleNamespace(input_tokens=0, output_tokens=0)

    async def stream(self, msgs, images=None, max_tokens=0):
        i = self.n
        self.n += 1
        self.frames.append(images)
        self.max_tokens.append(max_tokens)
        self.timing.input_tokens, self.timing.output_tokens = self.usage[i]
        reply = self.replies[i]
        if isinstance(reply, BaseException):
            raise reply
        for line in reply.splitlines(keepends=True):
            yield line


def test_zoom_maps_the_second_point_back_within_a_pixel():
    p = _Provider(["click 500 500", "click 400 170"])
    g = _grounder(p)
    frame = Frame(_jpeg(), 1000, 800, 0.0)
    # 500,500 -> crop x=320..680, y=365..635 -> zoom 720x540
    # zoom point (400,170) -> x=320+200=520, y=365+85=450
    assert asyncio.run(g.locate("Save", frame)) == (520, 450)
    assert p.n == 2
    assert p.max_tokens == [200, 40]
    assert len(p.frames[1]) == 1
    assert (p.frames[1][0].width, p.frames[1][0].height) == (720, 540)
    assert Image.open(BytesIO(p.frames[1][0].jpeg)).size == (720, 540)
    assert g.input_tokens == 18 and g.output_tokens == 5
    assert g.calls == 2


def test_zoom_says_not_found_keeps_the_first_point():
    p = _Provider(['click 500 500', 'say "not found"'])
    g = _grounder(p)
    frame = Frame(_jpeg(), 1000, 800, 0.0)
    assert asyncio.run(g.locate("Save", frame)) == (500, 500)
    assert g.calls == 2
    assert g.input_tokens == 18 and g.output_tokens == 5


def test_zoom_exception_or_timeout_keeps_the_first_point():
    for exc in (RuntimeError("offline"), asyncio.TimeoutError()):
        p = _Provider(["click 500 500", exc])
        g = _grounder(p)
        frame = Frame(_jpeg(), 1000, 800, 0.0)
        assert asyncio.run(g.locate("Save", frame)) == (500, 500)
        assert g.calls == 2


def test_zoom_disabled_and_small_frames_never_make_a_second_call():
    for kw, frame in [({}, Frame(_jpeg(600, 400), 600, 400, 0.0))]:
        p = _Provider(["click 300 200"])
        g = _grounder(p, **kw)
        assert asyncio.run(g.locate("Save", frame)) == (300, 200)
        assert g.calls == 1 and p.n == 1
    p = _Provider(["click 500 500"])
    g = _grounder(p, zoom_enabled=False)
    assert asyncio.run(g.locate("Save", Frame(_jpeg(), 1000, 800, 0.0))) == (500, 500)
    assert g.calls == 1


def test_zoom_is_clamped_at_the_top_left_corner():
    p = _Provider(["click 5 5", "click 100 100"])
    g = _grounder(p)
    frame = Frame(_jpeg(), 1000, 800, 0.0)
    assert asyncio.run(g.locate("Close", frame)) == (50, 50)
    assert g.calls == 2
