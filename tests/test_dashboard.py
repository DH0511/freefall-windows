"""The local dashboard is a read-only snapshot with escaped dynamic text."""

import freefall.cli as cli
from freefall.config import Config
from freefall.dashboard import build_dashboard, snapshot


def _fake_config() -> Config:
    cfg = Config()
    cfg.provider = "fake:demo"
    cfg.decider = "local"
    cfg.stt = "deepseek:asr"
    cfg.live_provider = "qwen:qwen3.8-omni-flash-realtime"
    cfg.confirmations = True
    cfg.action_pause_s = 0.2
    cfg.custom_instructions = "<b>Always answer briefly</b> & in Chinese"
    return cfg


def _snapshot(monkeypatch):
    monkeypatch.setattr(cli, "_port_open", lambda host, port: True)
    return snapshot(_fake_config())


def test_dashboard_command_writes_readonly_html_and_escapes_content(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "_config_from_args", lambda args: _fake_config())
    monkeypatch.setattr(cli, "_port_open", lambda host, port: True)
    out = tmp_path / "dashboard.html"
    args = cli.build_parser().parse_args(
        ["dashboard", "--runs", str(tmp_path / "no-runs"), "--output", str(out)]
    )
    assert args.func(args) == 0
    assert f"dashboard written to {out}" in capsys.readouterr().out
    text = out.read_text(encoding="utf-8")
    assert "fake:demo" in text
    assert "qwen:qwen3.8-omni-flash-realtime" in text
    assert "&lt;b&gt;Always answer briefly&lt;/b&gt; &amp; in Chinese" in text
    assert "No recorded runs yet." in text


def test_dashboard_renders_escaped_run_rows(monkeypatch):
    html = build_dashboard(
        _snapshot(monkeypatch),
        [
            {
                "status": "done",
                "task": "Inspect <script>alert(1)</script> & report",
                "turns": 2,
                "commands": 8,
                "duration": 12.34,
            },
            {"status": "stopped", "task": "中断", "turns": 1, "commands": 0, "duration": None},
        ],
    )
    assert "Inspect &lt;script&gt;alert(1)&lt;/script&gt; &amp; report" in html
    assert "<script>alert(1)</script>" not in html
    assert "12.3s" in html
    assert ">done<" in html and ">stopped<" in html
    assert "no api keys" in html.lower()


def test_dashboard_limit_must_be_positive(monkeypatch, capsys):
    args = cli.build_parser().parse_args(["dashboard", "-n", "0"])
    assert args.func(args) == 2
    assert "--limit must be at least 1" in capsys.readouterr().err
