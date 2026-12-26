import json

import pytest

from freefall.desktop import DesktopController


def test_probe_ollama_lists_local_models(monkeypatch):
    from freefall import ollama_wizard

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _limit):
            return json.dumps({"models": [{"name": "qwen3:8b"}, {"name": "qwen3:8b"}]}).encode()

    monkeypatch.setattr(ollama_wizard.urllib.request, "urlopen", lambda *a, **k: Reply())
    got = ollama_wizard.probe_ollama()
    assert got["ok"] is True
    assert got["models"] == ["qwen3:8b"]
    assert got["vision_models"] == []


def test_probe_ollama_marks_vision_models_from_show_or_name(monkeypatch):
    from freefall import ollama_wizard

    class Reply:
        def __init__(self, payload):
            self._payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _limit):
            return json.dumps(self._payload).encode()

    def fake_urlopen(req, timeout=1.0):
        if req.full_url.endswith("/api/tags"):
            return Reply({"models": [{"name": "qwen3:8b"}, {"name": "qwen3-vl:8b"}, {"name": "custom-model:latest"}]})
        body = json.loads(req.data.decode("utf-8"))
        if body["model"] == "custom-model:latest":
            return Reply({"capabilities": ["completion", "vision"]})
        if body["model"] == "qwen3:8b":
            return Reply({"capabilities": ["completion"]})
        raise OSError("older ollama without capabilities")

    monkeypatch.setattr(ollama_wizard.urllib.request, "urlopen", fake_urlopen)
    got = ollama_wizard.probe_ollama()
    assert got["models"] == ["qwen3:8b", "qwen3-vl:8b", "custom-model:latest"]
    assert got["vision_models"] == ["qwen3-vl:8b", "custom-model:latest"]


def test_ollama_spec_and_connect_persist_fake_or_real_model(tmp_path):
    from freefall.config import load_config
    from freefall.ollama_wizard import ollama_spec

    assert ollama_spec("qwen3:8b") == "ollama:qwen3:8b"
    with pytest.raises(ValueError):
        ollama_spec("ollama:qwen3:8b")
    cfg = tmp_path / "config.toml"
    cfg.write_text('live_provider = "fake:live"\nprovider = "fake:planner"\n', encoding="utf-8")
    ctrl = DesktopController(str(cfg))
    ok, err = ctrl.connect_ollama("qwen3:8b")
    assert ok and err == ""
    assert load_config(cfg).provider == "ollama:qwen3:8b"
