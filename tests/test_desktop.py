"""The desktop window is a loopback-only UI over the existing Live session."""

from __future__ import annotations

import http.client
import json
import re
import sys
import time
from threading import Thread

from freefall.cli import build_parser, main
from freefall.desktop import DesktopController, _strip_confirm_prompt, make_desktop_server


def _wait(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("timed out waiting for the desktop controller")


def _config(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('live_provider = "fake:live"\nprovider = "fake:planner"\n', encoding="utf-8")
    return p


_FAKE_LIVE = r"""
import pathlib, sys, time
stop = pathlib.Path(sys.argv[1])
print("live: provider=fake | screen captured | listening on microphone", flush=True)
print("live: fake connected", flush=True)
print("You: 打开计算器", flush=True)
print("Freefall: 准备打开计算器。", flush=True)
print("\n[confirm] press win+r  (opens Run or locks the PC: cmd+r). Run it? [y/N] ", end="", flush=True)
answer = sys.stdin.readline().strip()
print("Freefall: " + ("已允许" if answer == "y" else "已拒绝"), flush=True)
while not stop.exists():
    time.sleep(0.02)
print("live: stopped", flush=True)
"""


def _run_fake(ctrl):
    def ready():
        snapshot = ctrl.snapshot()
        return snapshot if snapshot["confirm"] is not None else None

    snapshot = _wait(ready)
    assert snapshot["phase"] == "live"
    assert snapshot["transcript"][0] == {"role": "user", "text": "打开计算器"}
    assert snapshot["transcript"][1] == {"role": "assistant", "text": "准备打开计算器。"}
    assert snapshot["confirm"]["text"].startswith("press win+r")
    assert 0 < snapshot["confirm"]["seconds_left"] <= 60
    return snapshot


def _make_fake(tmp_path):
    script = tmp_path / "fake_live.py"
    script.write_text(_FAKE_LIVE, encoding="utf-8")
    stop = tmp_path / "session.stop"
    return [sys.executable, "-u", str(script), str(stop)], stop


def test_desktop_controller_answer_yes_roundtrip_and_stop_file(tmp_path):
    argv, stop = _make_fake(tmp_path)
    ctrl = DesktopController(str(_config(tmp_path)), child_argv=argv, stop_file=stop)
    assert ctrl.start(consent=True)[0]
    _run_fake(ctrl)
    ok, error = ctrl.answer_confirm(True)
    assert ok and not error
    _wait(lambda: ctrl.snapshot()["transcript"][-1]["text"] == "已允许")
    assert ctrl.snapshot()["confirm"] is None
    assert ctrl.stop()[0]
    idle = _wait(lambda: ctrl.snapshot() if ctrl.snapshot()["phase"] == "idle" else None)
    assert idle["error"] == ""
    assert not stop.exists()


def test_desktop_controller_answer_no_is_sent_to_the_same_stdin_confirmation(tmp_path):
    argv, stop = _make_fake(tmp_path)
    ctrl = DesktopController(str(_config(tmp_path)), child_argv=argv, stop_file=stop)
    assert ctrl.start(consent=True)[0]
    _run_fake(ctrl)
    assert ctrl.answer_confirm(False)[0]
    _wait(lambda: ctrl.snapshot()["transcript"][-1]["text"] == "已拒绝")
    assert ctrl.answer_confirm(True) == (False, "现在没有等待确认的操作。")
    ctrl.shutdown()
    _wait(lambda: ctrl.snapshot()["phase"] == "idle")


def test_desktop_requires_consent_before_starting_and_does_not_launch_a_child(tmp_path):
    argv, stop = _make_fake(tmp_path)
    ctrl = DesktopController(str(_config(tmp_path)), child_argv=argv, stop_file=stop)
    ok, error = ctrl.start(consent=False)
    assert not ok and "允许" in error
    assert ctrl.snapshot()["phase"] == "idle"
    assert not stop.exists()


def test_desktop_http_page_and_api_need_the_process_token(tmp_path):
    ctrl = DesktopController(str(_config(tmp_path)), child_argv=[sys.executable, "-c", "pass"])
    server = make_desktop_server(ctrl, port=0)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()

    def request(method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    try:
        status, headers, page = request("GET", "/")
        assert status == 200 and headers["Cache-Control"] == "no-store"
        assert "开始实时对话".encode() in page and "允许一次".encode() in page
        token = re.search(rb'id="ff-token"[^>]+content="([^"]+)"', page).group(1).decode()
        assert len(token) >= 32
        auth = {"X-Freefall-Token": token}

        assert request("GET", "/api/state")[0] == 403
        status, _h, body = request("GET", "/api/state", headers=auth)
        assert status == 200 and json.loads(body)["config"]["live_provider"] == "fake:live"
        assert request("POST", "/api/start", b"{}")[0] == 403

        bad = json.dumps({"consent": False}).encode()
        status, _h, body = request(
            "POST", "/api/start", bad, {**auth, "Content-Type": "application/json"}
        )
        assert status == 400 and "允许" in json.loads(body)["error"]
        assert ctrl.snapshot()["phase"] == "idle"
    finally:
        server.shutdown()
        server.server_close()


def test_desktop_confirmation_prompt_parsing_and_cli_wiring(tmp_path, monkeypatch, capsys):
    assert (
        _strip_confirm_prompt("\n[confirm] press win+r  (opens Run or locks the PC: cmd+r). "
                              "Run it? [y/N] ")
        == "press win+r  (opens Run or locks the PC: cmd+r). Run it?"
    )
    parser = build_parser()
    args = parser.parse_args(["app", "--config", str(tmp_path / "c.toml"), "--port", "0", "--no-window"])
    assert args.cmd == "app" and args.port == 0 and args.no_window
    assert parser.parse_args(["desktop", "--no-window"]).cmd == "desktop"

    import freefall.desktop as desktop

    seen = {}

    def fake_serve(config, port, *, open_window):
        seen.update(config=config, port=port, open_window=open_window)
        return 0

    monkeypatch.setattr(desktop, "serve_desktop", fake_serve)
    assert main(["app", "--config", str(tmp_path / "c.toml"), "--port", "0", "--no-window"]) == 0
    assert seen == {"config": str(tmp_path / "c.toml"), "port": 0, "open_window": False}


def test_desktop_focus_handoff_restores_target_hwnd_before_confirming(tmp_path, monkeypatch):
    import freefall.act.windows_focus as wf

    events = []
    monkeypatch.setattr(wf, "capture_target_window", lambda *a, **k: (events.append("capture") or 0x1234))
    monkeypatch.setattr(wf, "present_desktop_window", lambda *a, **k: (events.append("present") or True))
    monkeypatch.setattr(wf, "yield_desktop_window", lambda hwnd=None, **k: (events.append(("yield", hwnd)) or True))

    argv, stop = _make_fake(tmp_path)
    ctrl = DesktopController(str(_config(tmp_path)), child_argv=argv, stop_file=stop, manage_focus=True)
    assert ctrl.start(consent=True)[0]
    snap = _run_fake(ctrl)
    assert "target_hwnd" not in snap["confirm"]
    assert ctrl.answer_confirm(True)[0]
    _wait(lambda: ctrl.snapshot()["transcript"][-1]["text"] == "已允许")
    ctrl.shutdown()
    assert ("yield", 0x1234) in events and "present" in events


def test_release_console_skips_toolwindows_and_does_not_unmaximize_target(monkeypatch):
    import ctypes
    from types import SimpleNamespace
    import freefall.act.windows_focus as wf

    monkeypatch.setattr(wf, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.delenv("FREEFALL_NO_FOCUS_RELEASE", raising=False)
    monkeypatch.setattr(wf.time, "sleep", lambda _s: None)

    # Z-order: 100 (Console) -> 200 (Overlay toolwindow) -> 300 (Maximised browser)
    chain = {100: 200, 200: 300, 300: 0}
    classes = {100: "CASCADIA_HOSTING_WINDOW_CLASS", 200: "HwndWrapper", 300: "Chrome_WidgetWin_1"}
    exstyles = {100: 0, 200: wf.WS_EX_TOOLWINDOW, 300: 0}
    titles = {100: "Freefall", 200: "Overlay", 300: "Docs - Browser"}
    show_calls = []
    fg_calls = []

    def get_class(hwnd, buf, _n):
        buf.value = classes.get(hwnd, "")
        return len(buf.value)

    def get_title(hwnd, buf, _n):
        buf.value = titles.get(hwnd, "")
        return len(buf.value)

    fake_u = SimpleNamespace(
        GetForegroundWindow=lambda: 100,
        GetWindow=lambda h, _cmd: chain.get(h, 0),
        IsWindowVisible=lambda h: True,
        IsIconic=lambda h: False,
        GetClassNameW=get_class,
        GetWindowLongW=lambda h, _idx: exstyles.get(h, 0),
        GetWindowTextLengthW=lambda h: len(titles.get(h, "")),
        GetWindowTextW=get_title,
        ShowWindow=lambda h, cmd: show_calls.append((h, cmd)) or True,
        SetForegroundWindow=lambda h: fg_calls.append(h) or True,
    )
    monkeypatch.setattr(wf, "_user32", lambda: (ctypes, SimpleNamespace(), fake_u))
    assert wf.release_console() is True
    # Console is minimised (6), toolwindow 200 is skipped, and maximised window
    # 300 is focused directly without SW_RESTORE (9).
    assert show_calls == [(100, wf.SW_MINIMIZE)]
    assert fg_calls == [300]


def test_desktop_text_modes_use_run_flags_and_live_uses_a_separate_jsonl(tmp_path):
    ctrl = DesktopController(str(_config(tmp_path)))
    ctrl._input_jsonl = tmp_path / "input.jsonl"
    live = ctrl._command(False, privacy_window="notepad")
    assert "--yes-live" in live and "--input-jsonl" in live
    # -I ignores PYTHONUTF8 in the environment; force UTF-8 so Chinese log
    # lines do not come back as mojibake in the desktop transcript.
    assert live[live.index("-X") + 1] == "utf8"
    assert "--tray" not in live
    assert "--privacy-window" in live and "notepad" in live
    drive = ctrl._command(False, mode="drive", text="打开计算器", privacy_window="calc")
    assert "run" in drive and "--live" in drive and "--yes-live" in drive
    assert drive[-2:] == ["--text", "打开计算器"]
    assert "--privacy-window" in drive and "calc" in drive
    guide = ctrl._command(False, mode="guide", text="教我", privacy_window="notepad")
    assert "run" in guide and "--guide" in guide and "--live" not in guide
    assert "--privacy-window" in guide and "notepad" in guide
    dry = ctrl._command(False, mode="dry-run", text="看看", privacy_window="notepad")
    assert "run" in dry and "--dry-run" in dry
    assert "--privacy-window" in dry and "notepad" in dry


def test_desktop_send_text_enforces_consent_when_starting_a_new_task_and_run_enters_active_phase(tmp_path):
    from freefall.desktop import render_desktop_page

    ctrl = DesktopController(str(_config(tmp_path)), child_argv=[sys.executable, "-c", "pass"])
    ctrl._mode = "drive"
    ok, error = ctrl.send_text("打开计算器")
    assert not ok and "允许" in error
    assert ctrl.snapshot()["phase"] == "idle"

    page = render_desktop_page("tok123")
    send_block = page.split("$('sendTask').addEventListener", 1)[1]
    assert "!$('consent').checked" in send_block

    ctrl._phase = "starting"
    ctrl._handle_line("capture: mss display 1 2560x1600 px @1x")
    assert ctrl.snapshot()["phase"] == "live"


def test_desktop_send_text_appends_jsonl_without_touching_stdin(tmp_path):
    ctrl = DesktopController(str(_config(tmp_path)))
    path = tmp_path / "input.jsonl"
    path.write_text("", encoding="utf-8")
    ctrl._mode = "live"
    ctrl._phase = "live"
    ctrl._input_jsonl = path
    ok, error = ctrl.send_text("把窗口缩小一点")
    assert ok and error == ""
    assert json.loads(path.read_text(encoding="utf-8").splitlines()[0]) == {
        "text": "把窗口缩小一点"
    }


def test_desktop_api_lists_windows_only_with_token(tmp_path, monkeypatch):
    import freefall.desktop as desktop

    ctrl = DesktopController(str(_config(tmp_path)))
    monkeypatch.setattr(desktop, "list_desktop_windows", lambda: [{"exe": "calc", "title": "计算器"}])
    server = make_desktop_server(ctrl, port=0)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request("GET", "/api/windows")
        assert conn.getresponse().status == 403
        conn.close()
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request("GET", "/api/windows", headers={"X-Freefall-Token": server.token})
        response = conn.getresponse()
        assert response.status == 200
        assert json.loads(response.read())["windows"][0]["exe"] == "calc"
        conn.close()
    finally:
        server.shutdown()
        server.server_close()


def test_desktop_consent_is_prechecked_and_safety_toggle_persists_to_config(tmp_path):
    from freefall.config import load_config
    from freefall.desktop import render_desktop_page

    page = render_desktop_page("tok123")
    assert 'id="consent" checked' in page
    assert 'id="noSafety"' in page

    cfg_path = _config(tmp_path)
    ctrl = DesktopController(str(cfg_path))
    server = make_desktop_server(ctrl, port=0)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        headers = {"X-Freefall-Token": server.token, "Content-Type": "application/json"}
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request("POST", "/api/safety", json.dumps({"enabled": False}).encode(), headers=headers)
        res = conn.getresponse()
        body = json.loads(res.read())
        conn.close()
        assert res.status == 200 and body["state"]["config"]["safety_checks"] is False
        reloaded = load_config(cfg_path)
        assert reloaded.safety_checks is False and reloaded.confirmations is False and reloaded.risk_check == "off"

        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request("POST", "/api/safety", json.dumps({"enabled": True}).encode(), headers=headers)
        res2 = conn.getresponse()
        body2 = json.loads(res2.read())
        conn.close()
        assert res2.status == 200 and body2["state"]["config"]["safety_checks"] is True
        reloaded2 = load_config(cfg_path)
        assert reloaded2.safety_checks is True and reloaded2.confirmations is True and reloaded2.risk_check == "mutating"
    finally:
        server.shutdown()
        server.server_close()


def test_desktop_model_picker_markup_and_choices_are_exposed(tmp_path):
    from freefall.desktop import render_desktop_page

    page = render_desktop_page("tok123")
    assert 'id="liveModelPick"' in page
    assert 'id="taskModelPick"' in page
    assert 'id="escalationModelPick"' in page
    assert 'class="modelpanel"' in page and "模型选择" in page
    assert "fillModelPicker" in page and "/api/model" in page
    assert 'class="playground"' in page and "新手游乐场" in page
    assert page.count("data-task=") == 3
    assert "7 加 8" in page and "不会自动执行" in page
    assert 'id="ollamaTitle"' in page and "/api/ollama" in page
    assert 'id="ollamaProbe"' in page and "检查本机 Ollama" in page

    ctrl = DesktopController(str(_config(tmp_path)))
    state = ctrl.snapshot()
    assert state["config"]["live_provider"] == "fake:live"
    assert state["model_choices"]["live_provider"][0]["value"].startswith("qwen-webrtc:")
    assert any(
        row["value"] == "openai-compatible:qwen3.8-max-0902"
        for row in state["model_choices"]["provider"]
    )
    assert state["model_choices"]["escalation_provider"][0]["value"] == ""


def test_desktop_model_change_persists_through_api_and_is_validated(tmp_path):
    from freefall.config import load_config

    cfg_path = _config(tmp_path)
    ctrl = DesktopController(str(cfg_path))
    server = make_desktop_server(ctrl, port=0)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()

    def post(body):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        try:
            conn.request(
                "POST",
                "/api/model",
                json.dumps(body).encode(),
                {"X-Freefall-Token": server.token, "Content-Type": "application/json"},
            )
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    try:
        status, body = post(
            {"field": "provider", "value": "openai-compatible:qwen3.8-max-0902"}
        )
        assert status == 200
        assert body["state"]["config"]["provider"] == "openai-compatible:qwen3.8-max-0902"
        reloaded = load_config(cfg_path)
        assert reloaded.provider == "openai-compatible:qwen3.8-max-0902"

        status, body = post(
            {"field": "live_provider", "value": "qwen-webrtc:qwen3.8-omni-flash-realtime"}
        )
        assert status == 200
        assert load_config(cfg_path).live_provider == "qwen-webrtc:qwen3.8-omni-flash-realtime"

        status, body = post(
            {"field": "escalation_provider", "value": "openai-compatible:qwen3.8-max-0902"}
        )
        assert status == 200 and load_config(cfg_path).escalation_provider.endswith("qwen3.8-max-0902")

        status, body = post({"field": "escalation_provider", "value": ""})
        assert status == 200 and load_config(cfg_path).escalation_provider == ""

        status, body = post({"field": "provider", "value": "not-a-vendor:foo"})
        assert status == 400 and "供应商" in body["error"]
        assert load_config(cfg_path).provider == "openai-compatible:qwen3.8-max-0902"

        ctrl._phase = "live"
        assert ctrl.set_model("provider", "openai-compatible:qwen3.8-flash")[0] is False
    finally:
        server.shutdown()
        server.server_close()


def test_desktop_api_key_fields_are_mask_only_and_route_exists(tmp_path, monkeypatch):
    from freefall.desktop import render_desktop_page

    page = render_desktop_page("tok123")
    assert 'id="key_dashscope"' in page and 'id="key_deepseek"' in page
    assert 'id="key_gemini"' in page and 'id="key_openai"' in page
    assert 'id="saveApiKeys"' in page and "/api/key" in page
    assert "API 密钥" in page and "Windows 加密" in page
    assert 'id="key_dashscope" class="keyinput"' in page and 'type="password"' in page
    assert "fillApiKeyState" in page

    monkeypatch.setenv("FREEFALL_KEY_STORE", str(tmp_path / "keys.json"))
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    ctrl = DesktopController(str(_config(tmp_path)))
    state = ctrl.snapshot()
    assert state["config"]["api_keys"]["dashscope"] is False
    assert [row["env"] for row in state["api_key_fields"]] == [
        "DASHSCOPE_API_KEY",
        "DEEPSEEK_API_KEY",
        "GEMINI_API_KEY",
        "OPENAI_API_KEY",
    ]


def test_desktop_api_key_save_uses_protected_store_and_never_returns_secret(tmp_path, monkeypatch):
    from freefall.config import load_config

    monkeypatch.setenv("FREEFALL_KEY_STORE", str(tmp_path / "keys.json"))
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    secret = "sk-desktop-test-NEVER-A-REAL-KEY"
    cfg_path = _config(tmp_path)
    ctrl = DesktopController(str(cfg_path))
    server = make_desktop_server(ctrl, port=0)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request(
            "POST",
            "/api/key",
            json.dumps({"env": "DASHSCOPE_API_KEY", "value": secret}).encode(),
            {"X-Freefall-Token": server.token, "Content-Type": "application/json"},
        )
        response = conn.getresponse()
        body = json.loads(response.read())
        conn.close()
        assert response.status == 200 and body["ok"] is True
        assert body["state"]["config"]["api_keys"]["dashscope"] is True
        assert secret not in json.dumps(body, ensure_ascii=False)
        assert load_config(cfg_path).api_key("dashscope") == secret
        on_disk = (tmp_path / "keys.json").read_text(encoding="utf-8")
        assert secret not in on_disk and "dpapi:" in on_disk

        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request(
            "GET", "/api/state", headers={"X-Freefall-Token": server.token}
        )
        state_body = conn.getresponse().read()
        conn.close()
        assert secret.encode() not in state_body

        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request(
            "POST",
            "/api/key",
            json.dumps({"env": "PATH", "value": "nope"}).encode(),
            {"X-Freefall-Token": server.token, "Content-Type": "application/json"},
        )
        response = conn.getresponse()
        conn.close()
        assert response.status == 400
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request(
            "POST",
            "/api/key",
            json.dumps({"env": "DASHSCOPE_API_KEY", "value": "bad key"}).encode(),
            {"X-Freefall-Token": server.token, "Content-Type": "application/json"},
        )
        response = conn.getresponse()
        conn.close()
        assert response.status == 400 and load_config(cfg_path).api_key("dashscope") == secret
        ctrl._phase = "live"
        assert ctrl.set_api_key("DASHSCOPE_API_KEY", "sk-replacement")[0] is False
    finally:
        server.shutdown()
        server.server_close()
