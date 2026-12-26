"""Human-demonstration routine recording and {input} parameterized slot replay."""

from __future__ import annotations

import http.client
import json
from threading import Thread

from freefall.demo_recorder import DemoAction, build_routine_from_demo
from freefall.desktop import DesktopController, make_desktop_server, render_desktop_page
from freefall.elements import parse_table
from freefall.server.routines import match
from freefall.skills import listing, load, save


def _table():
    return parse_table(
        {
            "table": "t-demo",
            "frame_seq": 2,
            "frame": [400, 300],
            "elements": [
                {"n": 4, "role": "AXEdit", "title": "搜索", "x": 20, "y": 20, "w": 180, "h": 28},
                {"n": 5, "role": "AXButton", "title": "查询", "x": 210, "y": 20, "w": 64, "h": 28},
            ],
        }
    )


def test_build_routine_from_demo_with_input_slot_and_zero_model_replay(tmp_path):
    actions = [
        DemoAction("type", "Edit", "搜索", "天气"),
        DemoAction("press", "Button", "查询"),
    ]
    routine = build_routine_from_demo(actions, name="站内搜索", parameterize_input=True)
    assert routine.has_input_slot is True
    assert routine.accepts_input is True

    # Unbound {input} refuses blind literal "{input}" typing
    live = _table()
    assert routine.steps[0].resolve(live, routine.request) is None

    # Save to library, verify public listing stays compatible while detailed listing shows slot
    lib_path = tmp_path / "routines.json"
    save(lib_path, "站内搜索", routine)
    assert listing(lib_path) == [{"name": "站内搜索", "steps": 2}]
    assert listing(lib_path, include_meta=True) == [
        {"name": "站内搜索", "steps": 2, "accepts_input": True, "has_input_slot": True}
    ]

    routines = load(lib_path)
    # Parameterized lookup: `run 站内搜索 汇率` and `run 站内搜索: USD`
    bound_zh = match(routines, "run 站内搜索 汇率")
    assert bound_zh is not None
    cmds_zh = [s.resolve(live, bound_zh.request) for s in bound_zh.steps]
    assert [c.raw for c in cmds_zh] == ['type #4 "汇率"', "press #5"]

    bound_en = match(routines, "run 站内搜索: USD.")
    assert bound_en is not None
    cmds_en = [s.resolve(live, bound_en.request) for s in bound_en.steps]
    assert [c.raw for c in cmds_en] == ['type #4 "USD"', "press #5"]


def test_desktop_demo_recording_lifecycle_and_http_endpoints(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        f'live_provider = "fake:live"\nprovider = "fake:planner"\ndata_dir = {json.dumps(str(tmp_path))}\n',
        encoding="utf-8",
    )
    page = render_desktop_page("tok")
    assert 'id="recordDemoBtn"' in page and "录制我的操作" in page
    assert "/api/routine/record/start" in page and "/api/routine/record/stop" in page

    class FakeRecorder:
        def __init__(self, name, *, target="Windows desktop", parameterize_input=True):
            self.name = name
            self.target = target
            self.parameterize_input = parameterize_input
            self.active = False

        def start(self):
            self.active = True
            return True, ""

        def step_count(self):
            return 2

        def preview_labels(self):
            return ["输入 搜索", "点击 查询"]

        def cancel(self):
            self.active = False

        def finish(self):
            self.active = False
            return build_routine_from_demo(
                [DemoAction("type", "AXEdit", "搜索", "天气"), DemoAction("press", "AXButton", "查询")],
                name=self.name,
                target=self.target,
                parameterize_input=self.parameterize_input,
            )

    ctrl = DesktopController(str(cfg), manage_focus=False)
    ok, err = ctrl.start_demo_recording("查行情", recorder_factory=FakeRecorder)
    assert ok and not err
    snap = ctrl.snapshot()
    assert snap["demo_recording"]["name"] == "查行情"
    assert snap["demo_recording"]["steps"] == 2

    server = make_desktop_server(ctrl, port=0)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request(
            "POST",
            "/api/routine/record/stop",
            json.dumps({"save": True}).encode("utf-8"),
            {"X-Freefall-Token": server.token, "Content-Type": "application/json"},
        )
        res = conn.getresponse()
        body = json.loads(res.read())
        conn.close()
        assert res.status == 200 and body["ok"] is True
        assert body["state"]["demo_recording"] is None
        assert body["state"]["routines"] == [
            {"name": "查行情", "steps": 2, "accepts_input": True, "has_input_slot": True}
        ]
    finally:
        server.shutdown()
        server.server_close()
