"""A small self-contained local dashboard for Freefall's state and recent runs.

This is deliberately static HTML: it opens from disk, needs no server, and
contains no API keys or screenshots.  Run ``freefall dashboard`` again to
refresh the snapshot (or leave the page open and press Refresh).
"""

from __future__ import annotations

import html
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any


def snapshot(cfg, no_screen_watch: bool = False) -> dict[str, Any]:
    """The same read-only facts as ``freefall status --json`` plus a little UI data."""
    import platform

    from . import __version__
    from .cli import _port_open

    return {
        "version": __version__,
        "platform": sys.platform,
        "python": platform.python_version(),
        "brain_running": _port_open("127.0.0.1", 8765),
        "config": {
            "provider": cfg.provider,
            "decider": cfg.decider,
            "stt": cfg.stt,
            "live_provider": cfg.live_provider,
            "confirmations": cfg.confirmations,
            "continuous_watch": not no_screen_watch,
            "action_pause_s": cfg.action_pause_s,
            "custom_instructions": cfg.custom_instructions,
        },
        "data_dir": str(cfg.data_dir),
    }


def _rows(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return '<tr><td colspan="5" class="empty">No recorded runs yet.</td></tr>'
    out: list[str] = []
    for row in rows:
        status = str(row.get("status") or "?")
        cls = "ok" if status == "done" else ("bad" if status in {"error", "failed", "stuck"} else "warn")
        duration = row.get("duration")
        dur = f"{duration:.1f}s" if isinstance(duration, (int, float)) else "—"
        out.append(
            "<tr>"
            f'<td><span class="badge {cls}">{html.escape(status)}</span></td>'
            f"<td class=\"task\">{html.escape(str(row.get('task') or '—'))}</td>"
            f"<td>{html.escape(str(row.get('turns') or 0))}</td>"
            f"<td>{html.escape(str(row.get('commands') or 0))}</td>"
            f"<td>{html.escape(dur)}</td>"
            "</tr>"
        )
    return "".join(out)


def build_dashboard(summary: dict[str, Any], runs: list[dict[str, Any]]) -> str:
    """Return one self-contained HTML page.  All dynamic text is escaped."""
    config = summary.get("config", {})
    c = config
    brain = "running" if summary.get("brain_running") else "not running"
    custom = c.get("custom_instructions") or ""
    custom_show = html.escape(custom if custom else "—")
    generated = html.escape(datetime.now().astimezone().isoformat(timespec="seconds"))
    # No remote fonts, scripts or styles: the file works offline and carries no data out.
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="refresh" content="5">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Freefall · local dashboard</title>
<style>
:root{{color-scheme:dark;--bg:#0e1117;--card:#171c25;--muted:#8b98aa;--line:#273142;--fg:#e8eef7;--accent:#5cc8ff}}
*{{box-sizing:border-box}} body{{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 "Segoe UI",system-ui,sans-serif}}
main{{max-width:980px;margin:0 auto;padding:36px 24px 56px}} h1{{font-size:26px;margin:0 0 4px}} h2{{font-size:15px;text-transform:uppercase;letter-spacing:.09em;color:var(--muted);margin:0 0 14px}}
.sub{{color:var(--muted);margin:0 0 24px}} .grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(270px,1fr));gap:16px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin-bottom:16px}}
.kv{{display:grid;grid-template-columns:max-content 1fr;gap:6px 18px}} .k{{color:var(--muted)}} .v{{overflow-wrap:anywhere}}
.pill{{display:inline-block;border:1px solid var(--line);border-radius:999px;padding:2px 10px;margin:0 6px 6px 0;color:var(--accent)}}
table{{width:100%;border-collapse:collapse}} td,th{{padding:9px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}} th{{color:var(--muted);font-weight:500;font-size:12px;text-transform:uppercase;letter-spacing:.06em}}
.task{{max-width:460px;overflow-wrap:anywhere}} .badge{{padding:2px 8px;border-radius:999px;background:#293446}} .ok{{background:#174b35;color:#8cf3bf}} .bad{{background:#5a2630;color:#ffb3bb}} .warn{{background:#4d3f21;color:#ffdc8e}}
.empty{{color:var(--muted)}} pre{{white-space:pre-wrap;margin:0}} footer{{color:var(--muted);font-size:12px;margin-top:24px}}
</style></head><body><main>
<h1>Freefall <span class="pill">v{html.escape(str(summary.get("version", "?")))}</span></h1>
<p class="sub">Local dashboard · {generated} · read-only, no API keys or screenshots included</p>
<div class="grid">
<section class="card"><h2>Status</h2><div class="kv">
<span class="k">Brain</span><span class="v">{html.escape(brain)}</span>
<span class="k">Platform</span><span class="v">{html.escape(str(summary.get("platform", "?")))} · Python {html.escape(str(summary.get("python", "?")))}</span>
<span class="k">Data directory</span><span class="v">{html.escape(str(summary.get("data_dir", "?")))}</span>
</div></section>
<section class="card"><h2>Models</h2><div class="kv">
<span class="k">Planner</span><span class="v">{html.escape(str(c.get("provider", "?")))}</span>
<span class="k">Safety checker</span><span class="v">{html.escape(str(c.get("decider", "?")))}</span>
<span class="k">Speech-to-text</span><span class="v">{html.escape(str(c.get("stt", "?")))}</span>
<span class="k">Live voice</span><span class="v">{html.escape(str(c.get("live_provider", "?")))}</span>
</div></section>
<section class="card"><h2>Safety</h2><div class="kv">
<span class="k">Confirmation required</span><span class="v">{html.escape(str(c.get("confirmations", "?")))}</span>
<span class="k">Continuous watch</span><span class="v">{html.escape(str(c.get("continuous_watch", "?")))}</span>
<span class="k">Action pause</span><span class="v">{html.escape(str(c.get("action_pause_s", "?")))} s</span>
</div></section>
</div>
<section class="card"><h2>Standing instructions</h2><pre>{custom_show}</pre></section>
<section class="card"><h2>Recent runs</h2><table>
<thead><tr><th>Result</th><th>Task</th><th>Turns</th><th>Commands</th><th>Duration</th></tr></thead>
<tbody>{_rows(runs)}</tbody></table></section>
<footer>Snapshot generated locally by <code>freefall dashboard</code>. Refreshes every 5 seconds; run the command again to rebuild the snapshot.</footer>
</main></body></html>
"""


def write_dashboard(path: Path, summary: dict[str, Any], runs: list[dict[str, Any]]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(build_dashboard(summary, runs), encoding="utf-8", newline="\n")
    tmp.replace(path)
    return path


def rows_from_history(directory, limit: int) -> list[dict[str, Any]]:
    from .history import collect_history

    return [row.as_dict() for row in collect_history(directory, limit)]


def dumps(summary: dict[str, Any]) -> str:
    return json.dumps(summary, ensure_ascii=False, indent=2)
