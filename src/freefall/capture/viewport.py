"""A cropped screenshot that is still a valid window onto the desktop.

The planner sees a smaller, sharper image of the foreground window.  The
``viewport`` metadata records where that crop came from so coordinate mapping
and the accessibility table continue to work in the cropped pixel space.
"""

from __future__ import annotations

from dataclasses import replace
from io import BytesIO

from ..elements import ElementTable
from ..types import Frame


def normalize_viewport(x: int, y: int, w: int, h: int, full_w: int, full_h: int) -> tuple[int, int, int, int]:
    """Clamp a crop to the frame, rounding outwards, and reject tiny crops."""
    left, top = max(0, int(x)), max(0, int(y))
    right, bottom = min(full_w, int(x + w)), min(full_h, int(y + h))
    return left, top, max(0, right - left), max(0, bottom - top)


def is_viewport(frame: Frame) -> bool:
    return bool(frame.meta.get("viewport"))


def viewport_of(frame: Frame) -> dict | None:
    return frame.meta.get("viewport")


def crop_to_viewport(frame: Frame, rect: tuple[int, int, int, int]) -> Frame:
    """Return a JPEG crop plus viewport metadata; the original Frame is untouched."""
    if is_viewport(frame):
        return frame  # already modelled; callers should pass the full display frame
    x, y, w, h = normalize_viewport(*rect, frame.width, frame.height)
    if w < 80 or h < 80 or (w >= frame.width and h >= frame.height):
        return frame
    from PIL import Image

    img = Image.open(BytesIO(frame.jpeg)).convert("RGB").crop((x, y, x + w, y + h))
    out = BytesIO()
    img.save(out, format="JPEG", quality=85, optimize=False)
    meta = dict(frame.meta)
    meta["viewport"] = {"x": x, "y": y, "width": w, "height": h, "full_width": frame.width, "full_height": frame.height}
    return replace(frame, jpeg=out.getvalue(), width=w, height=h, meta=meta)


def project_table(table: ElementTable | None, rect: tuple[int, int, int, int]) -> ElementTable | None:
    """Translate a full-frame table into viewport pixels, dropping outside items."""
    if table is None:
        return None
    x, y, w, h = normalize_viewport(*rect, table.width, table.height)
    out: dict[int, dict] = {}
    for n, el in table.elements.items():
        ex, ey = el["x"], el["y"]
        ew, eh = int(el.get("w", 0)), int(el.get("h", 0))
        if ew <= 0 or eh <= 0 or not (x <= ex + ew // 2 < x + w and y <= ey + eh // 2 < y + h):
            continue
        nx, ny = max(0, ex - x), max(0, ey - y)
        nr, nb = min(w, ex - x + ew), min(h, ey - y + eh)
        if nr <= nx or nb <= ny:
            continue
        item = dict(el)
        item.update({"x": nx, "y": ny, "w": nr - nx, "h": nb - ny})
        out[n] = item
    return ElementTable(table.table, table.frame_seq, w, h, out, table.truncated, table.t)
