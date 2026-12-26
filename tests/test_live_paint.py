"""Freehand paint for Live: a real mouse stroke, not an annotation overlay."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from freefall.clock import SessionClock
from freefall.live.agent import LIVE_PROMPT, PAINT_MAX_POINTS, TOOLS, LiveAgent, paint_points
from freefall.live.base import LiveEvent
from freefall.live.fake import FakeLiveBackend


def paint_agent(*, newest=True, result=None):
    frame = SimpleNamespace(width=101, height=51) if newest else None
    act = AsyncMock(side_effect=result or (lambda lines: [f"{line} (ok)" for line in lines]))
    emit = AsyncMock()
    session = SimpleNamespace(
        ring=SimpleNamespace(newest=lambda: frame),
        clock=SessionClock(),
        live_act=act,
        emit=emit,
    )
    return LiveAgent(session, FakeLiveBackend(), None, None), act, emit


def test_the_model_is_told_that_draw_is_not_paint():
    assert "paint(points)" in LIVE_PROMPT
    assert "puts no ink" in LIVE_PROMPT
    spec = next(t for t in TOOLS if t.name == "paint")
    assert spec.parameters["required"] == ["points"]
    assert spec.parameters["properties"]["points"]["maxItems"] == PAINT_MAX_POINTS


def test_grid_points_become_pixels_in_order():
    path, err = paint_points([[0, 0], [500, 500], [1000, 1000]], 101, 51)
    assert err is None
    assert path == [(0, 0), (50, 25), (100, 50)]


@pytest.mark.parametrize(
    ("points", "needle"),
    [
        (None, "list"),
        ([[0, 0]], "2 to"),
        ([[0, 0]] * (PAINT_MAX_POINTS + 1), "2 to"),
        ([[-1, 0], [500, 500]], "outside"),
        ([[0, 1000.1], [500, 500]], "outside"),
        ([[True, 0], [500, 500]], "numbers"),
        ([[float("nan"), 0], [500, 500]], "outside"),
        ([[100, "bad"], [500, 500]], "numbers"),
        ([[500, 500], [500, 500]], "distinct"),
    ],
)
def test_bad_paths_are_refused(points, needle):
    path, err = paint_points(points, 1000, 1000)
    assert not path
    assert needle in err


def test_paint_holds_moves_and_releases_through_the_safety_gate():
    agent, act, emit = paint_agent()
    result = asyncio.run(agent.tool_paint([[0, 0], [500, 500], [1000, 1000]]))
    assert result == {"ok": True, "points": 3}
    act.assert_awaited_once_with(
        ["move 0 0", "hold mouse left", "move 50 25", "move 100 50", "release mouse"]
    )


def test_paint_without_a_frame_or_valid_path_never_touches_the_mouse():
    agent, act, _emit = paint_agent(newest=False)
    assert asyncio.run(agent.tool_paint([[0, 0], [500, 500]]))["ok"] is False
    act.assert_not_awaited()
    agent, act, _emit = paint_agent()
    assert asyncio.run(agent.tool_paint([[0, 0]]))["ok"] is False
    act.assert_not_awaited()


def test_paint_stops_and_reports_a_denied_line():
    agent, _act, _emit = paint_agent(result=lambda lines: [lines[0] + " (ok)"])
    result = asyncio.run(agent.tool_paint([[0, 0], [500, 500]]))
    assert result["ok"] is False
    assert result["done"] == 1
    assert "paint stopped after 1 of 4 commands" in result["error"]


def test_paint_dispatch_and_tool_trace_are_recorded():
    agent, act, emit = paint_agent()
    event = LiveEvent("tool_call", name="paint", call_id="p1", args={"points": [[0, 0], [1000, 1000]]})
    asyncio.run(agent._tool(event))
    act.assert_awaited_once()
    logged = next(c for c in emit.await_args_list if c.args and c.args[0] == "live.tool")
    assert logged.kwargs["name"] == "paint"
    assert logged.kwargs["ok"] is True
    assert agent.trace[-1]["tool"] == "paint"
