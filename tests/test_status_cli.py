"""The read-only status command reports configuration without calling a model."""

import json

import freefall.cli as cli
from freefall.config import Config


def _fake_config() -> Config:
    cfg = Config()
    cfg.provider = "fake:demo"
    cfg.decider = "local"
    cfg.stt = "deepseek:asr"
    cfg.confirmations = True
    cfg.action_pause_s = 0.2
    return cfg


def test_status_json_is_machine_readable_and_local(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_config_from_args", lambda args: _fake_config())
    monkeypatch.setattr(cli, "_port_open", lambda host, port: True)
    args = cli.build_parser().parse_args(["status", "--json"])
    assert args.func(args) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["version"] == cli.__version__
    assert data["brain_running"] is True
    assert data["config"] == {
        "provider": "fake:demo",
        "decider": "local",
        "stt": "deepseek:asr",
        "confirmations": True,
        "continuous_watch": True,
        "action_pause_s": 0.2,
    }


def test_status_text_reports_brain_and_provider(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_config_from_args", lambda args: _fake_config())
    monkeypatch.setattr(cli, "_port_open", lambda host, port: False)
    args = cli.build_parser().parse_args(["status"])
    assert args.func(args) == 0
    out = capsys.readouterr().out
    assert "provider: fake:demo" in out
    assert "brain: not running" in out
