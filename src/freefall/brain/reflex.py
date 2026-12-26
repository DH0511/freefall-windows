"""Action reflex: a short, bounded look at what the screen did after an action.

The planner already sees the newest screenshot on its next turn.  This module
turns the delta that the capture ring measured into one compact sentence next
to the action result, so a fast small model knows whether its action visibly
landed before it decides what to do next.
"""

from __future__ import annotations

from io import BytesIO

from ..commands import Command
from ..types import Frame


def reflex_note(command: str, frame: Frame) -> str | None:
    """Return a short evidence line for a visibly changed frame, or None."""
    if not frame.changed:
        return None
    detail = []
    if frame.diff > 0:
        detail.append(f"visual delta {frame.diff:g}")
    rect = frame.meta.get("changed_rect")
    if isinstance(rect, list) and len(rect) == 4:
        x, y, w, h = rect
        detail.append(f"changed box x={x}, y={y}, w={w}, h={h}")
    suffix = f" ({'; '.join(detail)})" if detail else ""
    return (
        f"ACTION REFLEX: the screen reacted to {command}{suffix}. "
        "Use the new screenshot to judge whether the intended change happened; "
        "if it did, continue - don't repeat a successful action."
    )


def _target_point(cmd: Command) -> tuple[int, int] | None:
    args = cmd.args or {}
    if "x" in args and "y" in args:
        try:
            return int(args["x"]), int(args["y"])
        except (TypeError, ValueError):
            return None
    el = args.get("element")
    if isinstance(el, dict) and all(k in el for k in ("x", "y", "w", "h")):
        try:
            return int(el["x"]) + int(el["w"]) // 2, int(el["y"]) + int(el["h"]) // 2
        except (TypeError, ValueError):
            return None
    return None


def no_change_zoom(cmd: Command, frame: Frame | None) -> tuple[Frame | None, str | None]:
    """Build a 2x close-up crop around a click target that caused no screen change."""
    if frame is None or not frame.jpeg or frame.width <= 0 or frame.height <= 0:
        return None, None
    pt = _target_point(cmd)
    if pt is None:
        return None, None
    cx, cy = pt
    if not (0 <= cx < frame.width and 0 <= cy < frame.height):
        return None, None
    try:
        from PIL import Image, ImageDraw

        img = Image.open(BytesIO(frame.jpeg)).convert("RGB")
        cw = max(80, min(280, frame.width // 2))
        ch = max(60, min(200, frame.height // 2))
        x0 = max(0, min(frame.width - cw, cx - cw // 2))
        y0 = max(0, min(frame.height - ch, cy - ch // 2))
        x1, y1 = min(frame.width, x0 + cw), min(frame.height, y0 + ch)
        crop = img.crop((x0, y0, x1, y1))
        resample = getattr(getattr(Image, "Resampling", Image), "BICUBIC")
        zoomed = crop.resize(((x1 - x0) * 2, (y1 - y0) * 2), resample)
        zx = (cx - x0) * 2
        zy = (cy - y0) * 2
        draw = ImageDraw.Draw(zoomed)
        r = 12
        draw.ellipse((zx - r, zy - r, zx + r, zy + r), outline="#ff4d5a", width=2)
        draw.line((zx - r - 6, zy, zx + r + 6, zy), fill="#ff4d5a", width=2)
        draw.line((zx, zy - r - 6, zx, zy + r + 6), fill="#ff4d5a", width=2)
        buf = BytesIO()
        zoomed.save(buf, format="JPEG", quality=84)
        box = (x0, y0, x1, y1)
        zoom_frame = Frame(
            jpeg=buf.getvalue(),
            width=zoomed.width,
            height=zoomed.height,
            t=frame.t,
            seq=frame.seq,
            display=frame.display,
            label=f"reflex 2x close-up {box} around ({cx}, {cy})",
        )
        note = (
            f"ACTION REFLEX: attached a 2x close-up around ({cx}, {cy}) (bounds {box}; red crosshair = where "
            f"{cmd.as_written} landed). Check whether the click missed the control, needs a double-click, or is "
            "blocked by a dialog."
        )
        return zoom_frame, note
    except Exception:
        return None, None
