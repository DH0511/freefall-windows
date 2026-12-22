"""Action reflex: a short, bounded look at what the screen did after an action.

The planner already sees the newest screenshot on its next turn.  This module
turns the delta that the capture ring measured into one compact sentence next
to the action result, so a fast small model knows whether its action visibly
landed before it decides what to do next.
"""

from __future__ import annotations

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
