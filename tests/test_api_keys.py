"""The desktop API-key store: protected on disk, never in config.toml."""

from __future__ import annotations

import pytest

from freefall import api_keys
from freefall.config import load_config


def _store(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEFALL_KEY_STORE", str(tmp_path / "keys.json"))
    return tmp_path / "keys.json"


def test_saved_key_roundtrip_is_encrypted_and_not_in_config(tmp_path, monkeypatch):
    path = _store(tmp_path, monkeypatch)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    secret = "sk-test-NOT-A-REAL-KEY-12345"
    api_keys.set_key("DASHSCOPE_API_KEY", secret)
    assert api_keys.get_key("DASHSCOPE_API_KEY") == secret
    assert secret not in path.read_text(encoding="utf-8")
    assert "dpapi:" in path.read_text(encoding="utf-8") or "plain:" in path.read_text(
        encoding="utf-8"
    )
    assert secret in api_keys.stored_values()


def test_saved_key_beats_inherited_environment_value(tmp_path, monkeypatch):
    _store(tmp_path, monkeypatch)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-old-environment-value")
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text("provider = \"fake:planner\"\n", encoding="utf-8")
    assert load_config(cfg_path).api_key("dashscope") == "sk-old-environment-value"
    api_keys.set_key("DASHSCOPE_API_KEY", "sk-new-desktop-value")
    assert load_config(cfg_path).api_key("dashscope") == "sk-new-desktop-value"
    assert load_config(cfg_path).api_key_source("dashscope") == "DASHSCOPE_API_KEY"


def test_key_store_validation_and_clear(tmp_path, monkeypatch):
    _store(tmp_path, monkeypatch)
    for bad_env in ("", "lower", "1BAD", "A B"):
        with pytest.raises(ValueError):
            api_keys.set_key(bad_env, "sk-test")
    for bad_key in ("", "   ", "bad key", "line" + chr(10) + "break"):
        with pytest.raises(ValueError):
            api_keys.set_key("DASHSCOPE_API_KEY", bad_key)
    api_keys.set_key("DEEPSEEK_API_KEY", "sk-deep-test")
    assert api_keys.get_key("DEEPSEEK_API_KEY") == "sk-deep-test"
    api_keys.clear_key("DEEPSEEK_API_KEY")
    assert api_keys.get_key("DEEPSEEK_API_KEY") is None
    (tmp_path / "keys.json").write_text("{oops", encoding="utf-8")
    assert api_keys.get_key("DEEPSEEK_API_KEY") is None
