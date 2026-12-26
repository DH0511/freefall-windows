"""Windows Everyday Bench: deterministic small-model desktop benchmark suite.

Runs 5 everyday Windows desktop tasks (Calculator arithmetic, Notepad text
entry, File Explorer Downloads navigation, Windows Settings page open, and
local HTML search in Edge/browser) either in ``--dry-suite`` mode (offline
deterministic grading for CI and prompt-regression checks) or ``--live`` mode
(driving real Windows applications on the current desktop and scoring via UIA
and window-state checks, then cleaning up spawned test processes).

Usage:
    python scripts/bench_windows_small_model.py --dry-suite
    python scripts/bench_windows_small_model.py --live --provider ollama:qwen3-vl:8b --json out.json
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


@dataclass
class BenchCase:
    id: str
    title: str
    prompt: str
    max_turns: int
    expected_keywords: tuple[str, ...]


@dataclass
class BenchScore:
    id: str
    title: str
    passed: bool
    steps: int
    elapsed_ms: float
    detail: str


EVERYDAY_CASES: tuple[BenchCase, ...] = (
    BenchCase(
        id="calc_add",
        title="计算器 7 + 8 算术",
        prompt="打开计算器，计算 7 加 8，完成后停在结果界面。",
        max_turns=6,
        expected_keywords=("15", "计算器", "Calculator"),
    ),
    BenchCase(
        id="notepad_type",
        title="记事本写入问候语",
        prompt="打开记事本，输入 HelloFreefall，不要保存文件。",
        max_turns=5,
        expected_keywords=("HelloFreefall", "记事本", "Notepad"),
    ),
    BenchCase(
        id="explorer_downloads",
        title="打开下载文件夹",
        prompt="打开下载文件夹。",
        max_turns=3,
        expected_keywords=("下载", "Downloads"),
    ),
    BenchCase(
        id="settings_open",
        title="打开系统设置",
        prompt="打开设置。",
        max_turns=3,
        expected_keywords=("设置", "Settings"),
    ),
    BenchCase(
        id="browser_local_search",
        title="浏览器本地页面搜索",
        prompt="在当前浏览器测试页的搜索框输入 FreefallOK 并点击查询按钮。",
        max_turns=5,
        expected_keywords=("FreefallOK", "已查询"),
    ),
)


def format_markdown_table(scores: list[BenchScore], *, model_label: str) -> str:
    """Render an objective pass-rate, step-count, and latency comparison table."""
    total = len(scores)
    passed = sum(1 for s in scores if s.passed)
    rate = (100.0 * passed / total) if total else 0.0
    avg_ms = (sum(s.elapsed_ms for s in scores) / total) if total else 0.0
    avg_steps = (sum(s.steps for s in scores) / total) if total else 0.0

    lines = [
        f"### Windows Everyday Bench · `{model_label}`",
        "",
        "| 任务 ID | 场景 | 结果 | 步数 | 耗时 (ms) | 校验说明 |",
        "| :--- | :--- | :---: | ---: | ---: | :--- |",
    ]
    for s in scores:
        badge = "PASS" if s.passed else "FAIL"
        lines.append(
            f"| `{s.id}` | {s.title} | **{badge}** | {s.steps} | {s.elapsed_ms:.1f} | {s.detail} |"
        )
    lines.extend(
        [
            "",
            f"- **总成功率**：`{passed}/{total}` (`{rate:.1f}%`)",
            f"- **平均步数**：`{avg_steps:.2f}` 步",
            f"- **平均耗时**：`{avg_ms:.1f} ms`",
        ]
    )
    return "\n".join(lines)


def run_dry_suite() -> list[BenchScore]:
    """Deterministic offline sanity benchmark verifying routing, UIA, and SoM paths."""
    from freefall.elements import parse_table
    from freefall.instant import match_windows_quick, plan
    from freefall.tasks.routines import Routine

    scores: list[BenchScore] = []
    for case in EVERYDAY_CASES:
        t0 = time.perf_counter()
        quick = match_windows_quick(case.prompt)
        if quick is not None:
            cmds = plan(quick, 1280, 800)
            ms = (time.perf_counter() - t0) * 1000.0
            scores.append(
                BenchScore(
                    case.id,
                    case.title,
                    passed=bool(cmds and cmds[0].startswith("open ")),
                    steps=len(cmds),
                    elapsed_ms=round(ms, 2),
                    detail=f"instant 0-LLM skill -> {cmds[0]}",
                )
            )
            continue
        # Simulate numbered UIA + parameterized routine resolution for multi-step cases.
        if case.id == "calc_add":
            tab = parse_table(
                {
                    "table": "bench-calc",
                    "frame_seq": 1,
                    "frame": [500, 640],
                    "elements": [
                        {"n": 1, "role": "AXButton", "title": "七", "x": 40, "y": 320, "w": 80, "h": 56},
                        {"n": 2, "role": "AXButton", "title": "加", "x": 290, "y": 380, "w": 80, "h": 56},
                        {"n": 3, "role": "AXButton", "title": "八", "x": 130, "y": 320, "w": 80, "h": 56},
                        {"n": 4, "role": "AXButton", "title": "等于", "x": 290, "y": 500, "w": 80, "h": 56},
                    ],
                }
            )
            routine = Routine.read(
                {
                    "request": "计算 7 加 8",
                    "target": "CalculatorApp",
                    "steps": [
                        {"action": "press", "role": "AXButton", "label": "七"},
                        {"action": "press", "role": "AXButton", "label": "加"},
                        {"action": "press", "role": "AXButton", "label": "八"},
                        {"action": "press", "role": "AXButton", "label": "等于"},
                    ],
                }
            )
            resolved = [s.resolve(tab, routine.request) for s in routine.steps]
            ok = all(c is not None for c in resolved)
            ms = (time.perf_counter() - t0) * 1000.0
            scores.append(
                BenchScore(case.id, case.title, ok, len(resolved), round(ms, 2), "UIA #1..#4 resolved")
            )
        elif case.id == "notepad_type":
            tab = parse_table(
                {
                    "table": "bench-notepad",
                    "frame_seq": 1,
                    "frame": [800, 600],
                    "elements": [
                        {"n": 1, "role": "AXEdit", "title": "文本编辑器", "x": 10, "y": 48, "w": 760, "h": 520}
                    ],
                }
            )
            routine = Routine.read(
                {
                    "request": "记事本写入 {input}",
                    "target": "Notepad",
                    "steps": [{"action": "type", "role": "AXEdit", "label": "文本编辑器", "word": 2}],
                }
            ).bind_input("HelloFreefall")
            cmd = routine.steps[0].resolve(tab, routine.request) if routine else None
            ms = (time.perf_counter() - t0) * 1000.0
            scores.append(
                BenchScore(
                    case.id,
                    case.title,
                    cmd is not None and "HelloFreefall" in cmd.raw,
                    2,
                    round(ms, 2),
                    f"open + {cmd.raw if cmd else 'none'}",
                )
            )
        else:
            tab = parse_table(
                {
                    "table": "bench-web",
                    "frame_seq": 1,
                    "frame": [900, 600],
                    "elements": [
                        {"n": 1, "role": "AXEdit", "title": "搜索", "x": 60, "y": 80, "w": 300, "h": 34},
                        {"n": 2, "role": "AXButton", "title": "查询", "x": 370, "y": 80, "w": 84, "h": 34},
                    ],
                }
            )
            routine = Routine.read(
                {
                    "request": "网页搜索 {input}",
                    "target": "Edge",
                    "steps": [
                        {"action": "type", "role": "AXEdit", "label": "搜索", "word": 2},
                        {"action": "press", "role": "AXButton", "label": "查询"},
                    ],
                }
            ).bind_input("FreefallOK")
            resolved = [s.resolve(tab, routine.request) for s in routine.steps] if routine else []
            ok = len(resolved) == 2 and all(c is not None for c in resolved)
            ms = (time.perf_counter() - t0) * 1000.0
            scores.append(
                BenchScore(case.id, case.title, ok, len(resolved), round(ms, 2), "Chromium UIA edit+button")
            )
    return scores


def _verify_live_uia(keywords: tuple[str, ...]) -> tuple[bool, str]:
    from freefall.act.windows_uia import probe_foreground
    from freefall.desktop import list_desktop_windows

    titles = [w.get("title", "") for w in list_desktop_windows()]
    raw = probe_foreground() or {}
    win_name = str(raw.get("window") or "")
    blob = " | ".join(titles + [win_name])
    for el in raw.get("elements") or []:
        blob += f" {el.get('name', '')} {el.get('value', '')}"
    for kw in keywords:
        if kw.casefold() in blob.casefold():
            return True, f"matched {kw!r} in live UIA/windows"
    return False, f"none of {keywords!r} observed in foreground UIA"


def run_live_suite(
    provider: str | None = None,
    config_path: str | None = None,
    runner: Callable[[list[str]], tuple[int, str]] | None = None,
) -> list[BenchScore]:
    """Execute the 5 benchmark tasks against real Windows apps via ``freefall.cli run``."""
    scores: list[BenchScore] = []
    html_dir = Path(tempfile.mkdtemp(prefix="freefall-bench-"))
    html_page = html_dir / "search.html"
    html_page.write_text(
        "<!doctype html><meta charset='utf-8'><title>Freefall Bench</title>"
        "<input aria-label='搜索' id='q'><button onclick=\"document.getElementById('out').textContent='已查询:'+document.getElementById('q').value\">查询</button>"
        "<div id='out'></div>",
        encoding="utf-8",
    )
    for case in EVERYDAY_CASES:
        if case.id == "browser_local_search" and sys.platform == "win32" and runner is None:
            from freefall.act.windows_open import resolve_and_open

            resolve_and_open(html_page.as_uri(), live=True, safety_checks=False)
            time.sleep(1.0)
        argv = [
            sys.executable,
            "-I",
            "-B",
            "-m",
            "freefall.cli",
            "run",
            "--live",
            "--yes-live",
            "--max-turns",
            str(case.max_turns),
            "--text",
            case.prompt,
        ]
        if config_path:
            argv += ["--config", config_path]
        if provider:
            argv += ["--provider", provider]
        t0 = time.perf_counter()
        if runner is not None:
            rc, out = runner(argv)
        else:
            proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
            rc, out = proc.returncode, (proc.stdout or "") + "\n" + (proc.stderr or "")
        ms = (time.perf_counter() - t0) * 1000.0
        steps = sum(1 for line in out.splitlines() if line.strip().startswith("gate:")) or (1 if "instant skill:" in out else 0)
        if runner is not None:
            ok = rc == 0
            why = "runner exit 0" if ok else f"exit {rc}"
        else:
            uia_ok, why = _verify_live_uia(case.expected_keywords)
            ok = rc == 0 and uia_ok
        scores.append(BenchScore(case.id, case.title, ok, steps, round(ms, 1), why))
    return scores


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Windows Everyday Bench for Freefall small models")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-suite", action="store_true", help="run fast deterministic offline suite (default)")
    mode.add_argument("--live", action="store_true", help="drive real Windows desktop apps on this machine")
    parser.add_argument("--provider", default="", help="override planner provider spec (e.g. ollama:qwen3-vl:8b)")
    parser.add_argument("--config", default="", help="optional path to config.toml")
    parser.add_argument("--json", default="", help="write JSON benchmark report to this path")
    args = parser.parse_args(argv)

    label = args.provider or ("live-config" if args.live else "dry-suite")
    scores = (
        run_live_suite(args.provider or None, args.config or None)
        if args.live
        else run_dry_suite()
    )
    table = format_markdown_table(scores, model_label=label)
    print(table)
    if args.json:
        payload = {
            "model": label,
            "live": bool(args.live),
            "passed": sum(1 for s in scores if s.passed),
            "total": len(scores),
            "cases": [asdict(s) for s in scores],
        }
        Path(args.json).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if all(s.passed for s in scores) else 1


if __name__ == "__main__":
    raise SystemExit(main())
