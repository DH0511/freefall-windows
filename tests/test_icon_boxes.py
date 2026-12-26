"""OpenCV icon hotspot fallback for custom-drawn toolbars without UIA labels."""

from __future__ import annotations

import asyncio
from io import BytesIO

from PIL import Image, ImageDraw

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.capture.icon_boxes import augment_table_with_icons, detect_icon_boxes
from freefall.capture.som import annotate_frame_with_som
from freefall.clock import SessionClock
from freefall.commands import Command, parse_line
from freefall.elements import parse_table
from freefall.types import Frame


def _toolbar_frame(w: int = 420, h: int = 200) -> Frame:
    im = Image.new("RGB", (w, h), (246, 248, 252))
    d = ImageDraw.Draw(im)
    # Icon 1 at ~(40..68, 30..58): gear/plus glyph
    d.rectangle((40, 30, 68, 58), outline=(28, 38, 56), width=2)
    d.line((54, 36, 54, 52), fill=(28, 38, 56), width=2)
    d.line((46, 44, 62, 44), fill=(28, 38, 56), width=2)
    # Icon 2 at ~(120..148, 30..58): play triangle inside circle
    d.ellipse((120, 30, 148, 58), outline=(25, 95, 190), width=2)
    d.polygon([(130, 37), (130, 51), (143, 44)], fill=(25, 95, 190))
    # Icon 3 at ~(210..240, 30..58): already covered by UIA #1
    d.rectangle((210, 30, 240, 58), outline=(30, 30, 30), width=2)
    d.line((216, 36, 234, 52), fill=(30, 30, 30), width=2)
    buf = BytesIO()
    im.save(buf, "JPEG", quality=92)
    return Frame(jpeg=buf.getvalue(), width=w, height=h, t=1.0, seq=3)


def test_detect_icon_boxes_finds_unlabeled_icons_and_skips_uia_covered_ones():
    frame = _toolbar_frame()
    # Include a giant container pane (400x180) + one real UIA button at x=208..244
    table = parse_table(
        {
            "table": "cli-uia-1",
            "frame_seq": 3,
            "frame": [420, 200],
            "elements": [
                {"n": 1, "role": "AXButton", "title": "Close", "x": 208, "y": 28, "w": 36, "h": 34},
                {"n": 2, "role": "AXGroup", "title": "Canvas", "x": 5, "y": 5, "w": 400, "h": 180},
            ],
        }
    )
    boxes = detect_icon_boxes(frame, table.elements.values())
    assert len(boxes) == 2
    centres = [(b["x"] + b["w"] // 2, b["y"] + b["h"] // 2) for b in boxes]
    assert any(abs(cx - 54) <= 6 and abs(cy - 44) <= 6 for cx, cy in centres)
    assert any(abs(cx - 134) <= 6 and abs(cy - 44) <= 6 for cx, cy in centres)
    assert not any(abs(cx - 225) <= 12 for cx, _cy in centres)


def test_augmented_table_renders_som_badges_and_press_clicks_icon_centre():
    frame = _toolbar_frame()
    base = parse_table(
        {
            "table": "cli-uia-1",
            "frame_seq": 3,
            "frame": [420, 200],
            "elements": [
                {"n": 1, "role": "AXButton", "title": "Close", "x": 208, "y": 28, "w": 36, "h": 34},
            ],
        }
    )
    augmented = augment_table_with_icons(frame, base)
    assert augmented is not None and augmented is not base
    assert 2 in augmented.elements and augmented.elements[2].get("icon_box") is True
    lines = "\n".join(augmented.lines())
    assert "#2 button (icon)" in lines

    badged = annotate_frame_with_som(frame, augmented)
    assert badged is not frame and badged.jpeg != frame.jpeg

    cmd = parse_line("press #2", width=frame.width, height=frame.height, elements=augmented)
    assert isinstance(cmd, Command) and cmd.verb == "el_press"

    backend = DryRunBackend()
    executor = Executor(backend, SessionClock(), live=True)
    res = asyncio.run(executor.execute(cmd, frame))
    assert res.error is None and res.injected is True
    downs = [e for e in backend.posted if e.kind == "mouse_down"]
    assert len(downs) == 1
    assert abs(downs[0].x - 54) <= 6 and abs(downs[0].y - 44) <= 6
