"""Executor prefers verified native UIA patterns; stale targets never fall back to clicks."""

import asyncio

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.elements import parse_table
from freefall.types import Frame


def el_table():
    return parse_table({
        "table": "t", "frame_seq": 1, "frame": [100, 100],
        "elements": [{"n": 1, "role": "AXButton", "title": "Seven",
                      "x": 10, "y": 10, "w": 20, "h": 20}],
    })


class FakeNative:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def native_action(self, n, verb, text=""):
        self.calls.append((n, verb, text))
        return self.result


def run(status, verb="el_press", text="", *, live=True):
    async def go():
        backend = DryRunBackend()
        executor = Executor(backend, SessionClock(), live=live)
        executor.uia = FakeNative(status)
        cmd = parse_line(f"press #1" if verb == "el_press" else f'type #1 "{text}"', elements=el_table())
        res = await executor.execute(cmd, Frame(jpeg=b"", width=100, height=100, t=0.0))
        return executor, backend, res
    return asyncio.run(go())


def test_native_ok_uses_no_physical_click():
    executor, backend, res = run("ok")
    assert res.error is None and res.injected is True and res.events == [] and backend.posted == []
    assert executor.uia.calls == [(1, "el_press", "")]


def test_dry_run_never_invokes_native_uia_on_the_real_os():
    executor, backend, res = run("ok", live=False)
    assert res.error is None and res.injected is False
    assert executor.uia.calls == []
    assert res.events and backend.posted


def test_stale_target_never_falls_back_to_a_rectangle_click():
    executor, backend, res = run("stale")
    assert "stale_target" in res.error and res.events == [] and backend.posted == []


def test_unsupported_native_pattern_falls_back_to_the_old_click():
    executor, backend, res = run("unsupported")
    assert res.error is None and res.events and backend.posted
    assert executor.uia.calls == [(1, "el_press", "")]


def test_native_value_set_handles_el_type_without_clicking():
    executor, backend, res = run("ok", "el_type", "hello")
    assert res.error is None and res.events == [] and backend.posted == []
    assert executor.uia.calls == [(1, "el_type", "hello")]
