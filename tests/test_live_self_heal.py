"""Live resolver misses return visible #N controls so realtime models self-correct."""

from __future__ import annotations

import asyncio

from freefall.config import Config
from freefall.elements import parse_table
from freefall.live.agent import LIVE_PROMPT, LiveAgent
from freefall.server.session import HEADER, Session
from test_protocol_spec import jpeg


def test_live_prompt_teaches_fast_single_step_vs_delegate_and_self_heal():
    assert 'task(op="delegate"' in LIVE_PROMPT
    assert "visible controls:" in LIVE_PROMPT
    assert "press #N" in LIVE_PROMPT


def test_live_miss_includes_front_window_and_numbered_controls():
    async def run():
        s = Session(
            Config(
                provider="fake:scripted",
                decider="local",
                grounder="",
                live_provider="fake:fixture",
                icon_boxes=False,
            )
        )
        s.state["frontmost_app"] = "记事本"
        await s.live_start()
        try:
            s.media(HEADER.pack(1, 0.1, 1) + jpeg())
            f = s.ring.newest()
            s.elements.put(
                parse_table(
                    {
                        "table": "t1",
                        "frame_seq": 1,
                        "frame": [f.width, f.height],
                        "elements": [
                            {"n": 3, "role": "AXButton", "title": "新建", "x": 8, "y": 8, "w": 20, "h": 16},
                            {"n": 5, "role": "AXEdit", "title": "搜索", "x": 8, "y": 30, "w": 40, "h": 16},
                            {"n": 9, "role": "AXButton", "title": "禁用项", "x": 8, "y": 48, "w": 20, "h": 12, "enabled": False},
                        ],
                    }
                )
            )
            agent: LiveAgent = s.live
            miss_find = await agent.tool_find("新建文档按钮")
            assert miss_find["ok"] is True and miss_find["found"] is False
            assert miss_find["window"] == "记事本"
            assert '#3 button "新建"' in miss_find["visible_controls"]
            assert '#5 edit "搜索"' in miss_find["visible_controls"]
            assert not any("#9" in item for item in miss_find["visible_controls"])

            resolved, err = await agent._resolve_line('click @"新建文档按钮"')
            assert resolved is None and err is not None
            assert "could not find '新建文档按钮' on screen" in err
            assert 'front window: "记事本"' in err
            assert '#3 button "新建"' in err
            assert "retry with press #N" in err

            # Next turn: the model switches to press #3 directly and succeeds!
            ok_line, ok_err = await agent._resolve_line("press #3")
            assert ok_err is None and ok_line == "press #3"
        finally:
            await s.live_stop()

    asyncio.run(run())
