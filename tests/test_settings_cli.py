"""The settings surface exposes the effective configuration and safely edits
one scalar top-level key in the user TOML file."""

from __future__ import annotations

import json

from freefall.cli import main
from freefall.config import load_config


def test_settings_json_shows_effective_values(tmp_path, capsys):
    p = tmp_path / "config.toml"
    p.write_text('provider = "fake:demo"\nconfirmations = false\n', encoding="utf-8")
    rc = main(["settings", "--config", str(p), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["config_path"] == str(p)
    assert out["effective"]["provider"] == "fake:demo"
    assert out["effective"]["confirmations"] is False
    assert "max_turns" in out["effective"]


def test_settings_set_preserves_other_content_and_survives_reload(tmp_path, capsys):
    p = tmp_path / "config.toml"
    before = (
        'provider = "fake:demo"\n'
        "confirmations = true\n\n"
        "[keys]\nopenai-compatible = \"DASHSCOPE_API_KEY\"\n"
    )
    p.write_text(before, encoding="utf-8")
    rc = main(["settings", "--config", str(p), "set", "max_turns", "7"])
    assert rc == 0
    text = p.read_text(encoding="utf-8")
    assert 'provider = "fake:demo"' in text and "[keys]" in text
    assert "max_turns = 7" in text
    cfg = load_config(path=p)
    assert cfg.max_turns == 7
    assert "saved max_turns" in capsys.readouterr().out


def test_settings_set_rejects_bad_value_without_touching_the_file(tmp_path, capsys):
    p = tmp_path / "config.toml"
    before = 'provider = "fake:demo"\nconfirmations = true\n'
    p.write_text(before, encoding="utf-8")
    rc = main(["settings", "--config", str(p), "set", "confirmations", "banana"])
    assert rc == 2
    assert p.read_text(encoding="utf-8") == before
    assert "expects true or false" in capsys.readouterr().err


def test_settings_set_rejects_unknown_key_without_creating_the_file(tmp_path, capsys):
    p = tmp_path / "config.toml"
    rc = main(["settings", "--config", str(p), "set", "not_a_setting", "1"])
    assert rc == 2
    assert not p.exists()
    assert "unknown or unsupported setting" in capsys.readouterr().err


def test_action_pause_is_an_editable_bounded_setting(tmp_path, capsys):
    p = tmp_path / "config.toml"
    p.write_text('provider = "fake:demo"\nconfirmations = false\n', encoding="utf-8")
    assert main(["settings", "--config", str(p), "set", "action_pause_s", "0.25"]) == 0
    assert load_config(path=p).action_pause_s == 0.25
    assert "saved action_pause_s" in capsys.readouterr().out
    saved = p.read_text(encoding="utf-8")
    assert main(["settings", "--config", str(p), "set", "action_pause_s", "11"]) == 2
    assert "between 0 and 10 seconds" in capsys.readouterr().err
    assert p.read_text(encoding="utf-8") == saved


def test_custom_instructions_round_trip_with_newlines_and_quotes(tmp_path, capsys):
    p = tmp_path / "config.toml"
    p.write_text('provider = "fake:demo"\nconfirmations = false\n', encoding="utf-8")
    instructions = 'Always reply in 简体中文.\nPrefer keyboard shortcuts; say "done" when finished.'
    assert main(["settings", "--config", str(p), "set", "custom_instructions", instructions]) == 0
    capsys.readouterr()
    assert load_config(path=p).custom_instructions == instructions
    saved = p.read_text(encoding="utf-8")
    assert 'custom_instructions = "Always reply in 简体中文.\\nPrefer keyboard shortcuts; say \\"done\\" when finished."' in saved
    assert main(["settings", "--config", str(p), "set", "custom_instructions", "x" * 4001]) == 2
    assert "at most 4000 characters" in capsys.readouterr().err
    assert p.read_text(encoding="utf-8") == saved
