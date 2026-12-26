"""Lightweight OpenCV hotspot detector for unlabeled visual icons.

Windows UI Automation covers standard controls, but custom-drawn toolbars,
canvas apps, creative editors, and chat toolbars often expose only a large
container pane with zero child labels.  This module extracts compact,
high-contrast icon-like bounding boxes from regions not already covered by
fine-grained UIA controls and appends them as virtual ``#N`` elements
(``icon_box=True``) so small models can still ``press #N`` instead of
guessing raw pixel coordinates.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ..elements import ACTIONABLE, MAX_ELEMENTS, ElementTable
from ..types import Frame


def _box_iou_or_contain(
    a: tuple[int, int, int, int], b: tuple[int, int, int, int]
) -> tuple[float, float]:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix0 = max(ax, bx)
    iy0 = max(ay, by)
    ix1 = min(ax + aw, bx + bw)
    iy1 = min(ay + ah, by + bh)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0, 0.0
    inter = float((ix1 - ix0) * (iy1 - iy0))
    area_a = float(max(1, aw * ah))
    area_b = float(max(1, bw * bh))
    union = area_a + area_b - inter
    iou = inter / max(1.0, union)
    contain = inter / max(1.0, min(area_a, area_b))
    return iou, contain


def _covered_by_uia(
    box: tuple[int, int, int, int],
    uia_boxes: list[tuple[int, int, int, int]],
) -> bool:
    x, y, w, h = box
    cx, cy = x + w // 2, y + h // 2
    for ex, ey, ew, eh in uia_boxes:
        if (ex - 3) <= cx <= (ex + ew + 3) and (ey - 3) <= cy <= (ey + eh + 3):
            return True
        _iou, contain = _box_iou_or_contain(box, (ex, ey, ew, eh))
        if contain >= 0.25:
            return True
    return False


def detect_icon_boxes(
    frame: Frame,
    existing: Iterable[dict[str, Any]] = (),
    *,
    max_boxes: int = 20,
) -> list[dict[str, Any]]:
    """Return virtual ``AXButton`` dicts for unlabeled icon hotspots on *frame*.

    Returns an empty list when OpenCV is unavailable, the frame is too small,
    or every candidate is already covered by an existing fine-grained UIA control.
    """
    if (
        max_boxes <= 0
        or not frame.jpeg
        or len(frame.jpeg) < 64
        or frame.width < 120
        or frame.height < 80
    ):
        return []
    try:
        import cv2
        import numpy as np
    except Exception:
        return []

    try:
        buf = np.frombuffer(frame.jpeg, dtype=np.uint8)
        gray = cv2.imdecode(buf, cv2.IMREAD_GRAYSCALE)
    except Exception:
        return []
    if gray is None or gray.size == 0:
        return []

    gh, gw = gray.shape[:2]
    if gw < 120 or gh < 80:
        return []
    sx = frame.width / float(gw)
    sy = frame.height / float(gh)

    edges = cv2.Canny(gray, 45, 130)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    closed = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, kernel)
    contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return []

    max_w = min(96, frame.width // 3)
    max_h = min(84, frame.height // 3)
    raw_boxes: list[tuple[int, int, int, int, float]] = []
    for cnt in contours:
        bx, by, bw, bh = cv2.boundingRect(cnt)
        if bw <= 0 or bh <= 0:
            continue
        x = int(round(bx * sx))
        y = int(round(by * sy))
        w = int(round(bw * sx))
        h = int(round(bh * sy))
        if x < 2 or y < 2 or (x + w) > (frame.width - 2) or (y + h) > (frame.height - 2):
            continue
        if not (12 <= w <= max_w and 12 <= h <= max_h):
            continue
        area = w * h
        if not (144 <= area <= 6400):
            continue
        aspect = w / float(max(1, h))
        if not (0.45 <= aspect <= 2.4):
            continue
        patch = edges[by : by + bh, bx : bx + bw]
        density = float(np.count_nonzero(patch)) / float(max(1, bw * bh))
        if not (0.045 <= density <= 0.85):
            continue
        raw_boxes.append((x, y, w, h, density))

    if not raw_boxes:
        return []

    # Merge closely adjacent strokes of a multi-part icon when the union still
    # satisfies compact icon bounds; otherwise keep the stronger candidate.
    raw_boxes.sort(key=lambda item: (-item[4], item[1], item[0]))
    merged: list[tuple[int, int, int, int, float]] = []
    for cand in raw_boxes:
        cx, cy, cw, ch, cd = cand
        absorbed = False
        for idx, prev in enumerate(merged):
            px, py, pw, ph, pd = prev
            gap_x = max(0, max(cx, px) - min(cx + cw, px + pw))
            gap_y = max(0, max(cy, py) - min(cy + ch, py + ph))
            iou, contain = _box_iou_or_contain((cx, cy, cw, ch), (px, py, pw, ph))
            if iou > 0.15 or contain > 0.35 or (gap_x <= 4 and gap_y <= 4):
                ux0, uy0 = min(cx, px), min(cy, py)
                ux1, uy1 = max(cx + cw, px + pw), max(cy + ch, py + ph)
                uw, uh = ux1 - ux0, uy1 - uy0
                u_aspect = uw / float(max(1, uh))
                if uw <= max_w and uh <= max_h and uw * uh <= 6400 and 0.45 <= u_aspect <= 2.4:
                    merged[idx] = (ux0, uy0, uw, uh, max(cd, pd))
                absorbed = True
                break
        if not absorbed:
            merged.append(cand)

    # Fine-grained UIA controls suppress overlapping visual detections, while
    # huge container panes/canvases (>18% of frame or >24,000 px^2) do not.
    container_cap = min(24000, int(frame.width * frame.height * 0.18))
    uia_boxes: list[tuple[int, int, int, int]] = []
    for el in existing:
        try:
            ex, ey = int(el.get("x", 0)), int(el.get("y", 0))
            ew, eh = int(el.get("w", 0)), int(el.get("h", 0))
        except (TypeError, ValueError):
            continue
        if ew <= 0 or eh <= 0:
            continue
        area = ew * eh
        role = str(el.get("role") or "")
        if area <= container_cap or (role in ACTIONABLE and area <= container_cap * 2):
            uia_boxes.append((ex, ey, ew, eh))

    pad = 3
    kept: list[tuple[int, int, int, int]] = []
    for x, y, w, h, _d in merged:
        px0 = max(0, x - pad)
        py0 = max(0, y - pad)
        px1 = min(frame.width, x + w + pad)
        py1 = min(frame.height, y + h + pad)
        pw, ph = max(16, px1 - px0), max(16, py1 - py0)
        if px0 + pw > frame.width:
            px0 = max(0, frame.width - pw)
        if py0 + ph > frame.height:
            py0 = max(0, frame.height - ph)
        box = (px0, py0, pw, ph)
        if _covered_by_uia(box, uia_boxes):
            continue
        if any(_box_iou_or_contain(box, old)[1] >= 0.35 for old in kept):
            continue
        kept.append(box)

    if not kept:
        return []

    # Toolbar-friendly reading order: band by 24 px rows, then left-to-right.
    kept.sort(key=lambda b: (b[1] // 24, b[0]))
    return [
        {
            "role": "AXButton",
            "x": bx,
            "y": by,
            "w": bw,
            "h": bh,
            "enabled": True,
            "icon_box": True,
        }
        for bx, by, bw, bh in kept[:max_boxes]
    ]


def augment_table_with_icons(
    frame: Frame,
    table: ElementTable | None,
    *,
    max_icons: int = 20,
) -> ElementTable | None:
    """Return a shallow-copied ``ElementTable`` with unlabeled icon boxes appended."""
    if table is None or table.truncated or not table.fits(frame.width, frame.height):
        return table
    room = MAX_ELEMENTS - len(table.elements)
    if room <= 0 or max_icons <= 0:
        return table
    icons = detect_icon_boxes(frame, table.elements.values(), max_boxes=min(max_icons, room))
    if not icons:
        return table
    elements = dict(table.elements)
    next_id = max(elements, default=0) + 1
    for icon in icons:
        elements[next_id] = icon
        next_id += 1
    return ElementTable(
        table=table.table,
        frame_seq=table.frame_seq,
        width=table.width,
        height=table.height,
        elements=elements,
        truncated=table.truncated,
        t=table.t,
    )
