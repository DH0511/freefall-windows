"""Choose the OS input backend: dry-run records events, live posts them."""

from __future__ import annotations

import sys

from .quartz import DryRunBackend


def live_backend(*, clipboard_type: bool = True, clipboard_type_threshold: int = 40):
    if sys.platform == "win32":
        from .windows import WindowsBackend

        return WindowsBackend(clipboard_type=clipboard_type, clipboard_type_threshold=clipboard_type_threshold)
    from .quartz import QuartzBackend

    return QuartzBackend()


def make_input_backend(
    live: bool, *, clipboard_type: bool = True, clipboard_type_threshold: int = 40
):
    if live:
        return live_backend(
            clipboard_type=clipboard_type, clipboard_type_threshold=clipboard_type_threshold
        )
    return DryRunBackend()
