"""Tests for Windows Everyday Bench script and MSI pruning compliance."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_bench():
    spec = importlib.util.spec_from_file_location(
        "bench_windows_small_model", ROOT / "scripts" / "bench_windows_small_model.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys_mod = __import__("sys")
    sys_mod.modules["bench_windows_small_model"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_windows_everyday_bench_dry_suite_and_report_export(tmp_path, capsys):
    bench = _load_bench()
    out_json = tmp_path / "bench.json"
    rc = bench.main(["--dry-suite", "--json", str(out_json)])
    assert rc == 0
    stdout = capsys.readouterr().out
    assert "Windows Everyday Bench" in stdout
    assert "`5/5` (`100.0%`)" in stdout

    report = json.loads(out_json.read_text(encoding="utf-8"))
    assert report["passed"] == 5 and report["total"] == 5
    assert [c["id"] for c in report["cases"]] == [
        "calc_add",
        "notepad_type",
        "explorer_downloads",
        "settings_open",
        "browser_local_search",
    ]
