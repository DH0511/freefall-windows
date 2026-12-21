"""`freefall history`: a safe overview over local run JSONL files only."""

from __future__ import annotations

import json
import os

from freefall.cli import main
from freefall.history import collect_history, format_history, summarize_run


def _write_run(path, task, *, status="done", summary="ok", turns=2, commands=5, t=7.5):
    lines = [
        {"t": 0.0, "type": "session", "live": True},
        {"t": 0.1, "type": "turn", "turn": 1, "context": f"Task: {task}\nTasks:\n#1 [queued] x"},
        {"t": 0.2, "type": "turn_done", "turn": 1, "text": "click 1 1\n"},
        {"t": t, "type": "run_done", "status": status, "summary": summary, "turns": turns, "commands": commands},
    ]
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return path


def test_history_summary_extracts_task_status_and_timing(tmp_path):
    path = _write_run(tmp_path / "a.jsonl", "打开计算器，计算 7 加 8")
    row = summarize_run(path)
    assert row.status == "done" and row.task == "打开计算器，计算 7 加 8"
    assert row.turns == 2 and row.commands == 5 and row.duration == 7.5
    text = format_history([row])
    assert "done" in text and "7.5s" in text and "打开计算器" in text


def test_history_is_newest_first_and_honors_limit(tmp_path):
    old = _write_run(tmp_path / "old.jsonl", "one")
    new = _write_run(tmp_path / "new.jsonl", "two")
    os.utime(old, (1_800_000_000, 1_800_000_000))
    os.utime(new, (1_800_000_100, 1_800_000_100))
    rows = collect_history(tmp_path, limit=1)
    assert [row.path.name for row in rows] == ["new.jsonl"]
    assert len(collect_history(tmp_path, 10)) == 2


def test_history_cli_json_and_partial_log(tmp_path, capsys):
    _write_run(tmp_path / "ok.jsonl", "do a thing", status="stuck", summary="stuck summary", turns=3)
    partial = tmp_path / "partial.jsonl"
    partial.write_text('{"t": 0, "type": "session"}\n{"t": 1, "type": "turn", "context": "Task: half"}\n{', encoding="utf-8")
    assert main(["history", str(tmp_path), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert {item["status"] for item in data} == {"stuck", "incomplete"}
    assert all("path" in item for item in data)
    assert main(["history", str(tmp_path), "-n", "2"]) == 0
    assert "turns" in capsys.readouterr().out
    assert main(["history", str(tmp_path), "--limit", "0"]) == 2
    assert "--limit must be at least 1" in capsys.readouterr().err
    assert main(["history", str(tmp_path / "missing")]) == 1
    assert "no runs in" in capsys.readouterr().err


def _write_live(path, *, ended=True, errors=None):
    lines = [
        {"t": 0.0, "type": "live.start", "provider": "qwen:qwen3.8-omni-flash-realtime"},
        {"t": 1.0, "type": "live.transcript", "role": "user", "text": "打开", "final": False},
        {"t": 1.2, "type": "live.transcript", "role": "user", "text": "打开计算器", "final": True},
        {"t": 1.4, "type": "live.transcript", "role": "user", "text": "算 7 加 8", "final": True},
        {"t": 2.0, "type": "live.transcript", "role": "agent", "text": "好", "final": False},
        {"t": 2.2, "type": "live.transcript", "role": "agent", "text": "结果是 15", "final": True},
        {"t": 3.0, "type": "live.summary", "tool_calls": 2, "errors": list(errors or [])},
        {"t": 3.2, "type": "live.end"},
    ]
    if not ended:
        lines.pop()
    path.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n", encoding="utf-8")
    return path


def test_live_session_is_read_as_one_overview_not_an_incomplete_task(tmp_path):
    row = summarize_run(_write_live(tmp_path / "live.jsonl"))
    assert row.status == "done"
    assert row.task == "[Live] 打开计算器 算 7 加 8"
    assert row.summary == "结果是 15"
    assert row.turns == 1 and row.commands == 2 and row.duration == 3.2
    assert "done" in format_history([row]) and "Live" in format_history([row])


def test_live_summary_warnings_and_partial_live_sessions(tmp_path):
    warned = summarize_run(_write_live(tmp_path / "warn.jsonl", errors=["one", "two"]))
    assert warned.status == "warn" and "2 warnings" in warned.summary
    partial = summarize_run(_write_live(tmp_path / "partial.jsonl", ended=False))
    assert partial.status == "incomplete" and partial.task.startswith("[Live]")
