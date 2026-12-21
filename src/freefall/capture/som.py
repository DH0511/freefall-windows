"""Set-of-Mark badges drawn on a private copy of a screenshot.

The visible screen and the FrameRing's original frame are never modified.
Numbering follows the same ``#N`` numbers as the element-table prompt.
"""

from __future__ import annotations

from dataclasses import replace
from io import BytesIO

from ..elements import ACTIONABLE, ElementTable
from ..types import Frame


_FILL = (17, 24, 39)        # #111827
_EDGE = (250, 204, 21)      # #FACC15
_TEXT = (255, 255, 255)


def _font():
    from PIL import ImageFont

    for name in ("arial.ttf", "segoeui.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, 12)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=12)
    except TypeError:  # older Pillow
        return ImageFont.load_default()


def _overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def annotate_frame_with_som(
    frame: Frame, table: ElementTable | None, *, max_badges: int = 50
) -> Frame:
    """Return a new Frame with numbered badges on actionable controls.

    The caller's frame bytes and table stay untouched.  If there is nothing
    eligible or Pillow cannot decode the frame it returns the original frame;
    the Brain also catches errors so a visual aid never blocks a task.
    """
    if table is None or max_badges <= 0:
        return frame
    candidates = []
    for n, el in table.elements.items():
        if el.get("role") not in ACTIONABLE or el.get("enabled") is False:
            continue
        if int(el.get("w", 0)) * int(el.get("h", 0)) < 64:
            continue
        candidates.append((n, el))
        if len(candidates) >= max_badges:
            break
    if not candidates:
        return frame

    from PIL import Image, ImageDraw

    image = Image.open(BytesIO(frame.jpeg)).convert("RGB")
    draw = ImageDraw.Draw(image)
    font = _font()
    width, height = image.size
    placed: list[tuple[int, int, int, int]] = []
    for n, el in candidates:
        text = str(n)
        box = draw.textbbox((0, 0), text, font=font)
        tw, th = box[2] - box[0], box[3] - box[1]
        bw, bh = max(16, tw + 7), 15
        ex, ey = int(el.get("x", 0)), int(el.get("y", 0))
        ew, eh = int(el.get("w", 0)), int(el.get("h", 0))
        # Prefer just above the control (away from its centre text), then
        # inside its top-left corner.  On collision slide right/down.
        choices = [
            (ex, ey - bh), (ex + 1, ey + 1),
            (ex + bw + 1, ey), (ex, ey + eh),
            (ex + ew - bw, ey + 1),
        ]
        chosen = None
        for cx, cy in choices:
            for extra in range(28):
                px = min(max(0, cx + extra * (bw + 1)), max(0, width - bw))
                py = min(max(0, cy + (extra // 6) * (bh + 1)), max(0, height - bh))
                rect = (px, py, bw, bh)
                if not any(_overlap(rect, old) for old in placed):
                    chosen = rect
                    break
            if chosen:
                break
        if chosen is None:
            continue
        px, py, bw, bh = chosen
        draw.rounded_rectangle((px, py, px + bw - 1, py + bh - 1), radius=3,
                               fill=_FILL, outline=_EDGE, width=1)
        draw.text((px + (bw - tw) / 2 - box[0], py + (bh - th) / 2 - box[1]),
                  text, font=font, fill=_TEXT)
        placed.append(chosen)
    if not placed:
        return frame
    out = BytesIO()
    image.save(out, format="JPEG", quality=75, optimize=False)
    # replace() copies every field and keeps width/height/seq/label/display.
    return replace(frame, jpeg=out.getvalue())
