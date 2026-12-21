"""Small, local-only summaries of recent JSONL run logs.

Unlike ``freefall replay`` (one run in full), this is the overview a user
needs after several tasks: when, what task, how it ended and how long it
took. The logs already exist; nothing here sends data anywhere.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from .telemetry import RunRecordError, iter_run


@dataclass(frozen=True)
class RunSummary:
    path: Path
    modified: float
    status: str = "incomplete"
    task: str = ""
    summary: str = ""
    turns: int = 0
    commands: int = 0
    duration: float = 0.0

    def as_dict(self) -> dict:
        result = asdict(self)
        result["path"] = str(self.path)
        return result


def summarize_run(path: str | Path) -> RunSummary:
    """Read one log, tolerating an interrupted/unterminated last record."""
    path = Path(path)
    modified = path.stat().st_mtime
    task = ""
    status = "incomplete"
    summary = ""
    turns = 0
    commands = 0
    duration = 0.0
    is_live = False
    live_questions: list[str] = []
    live_answer = ""
    live_tool_calls = 0
    live_errors = 0
    live_ended = False
    saw_agent = False
    try:
        for event in iter_run(path):
            t = event.get("t")
            if isinstance(t, (int, float)) and t >= duration:
                duration = float(t)
            kind = event.get("type")
            if kind == "live.start":
                is_live = True
            elif kind == "live.transcript" and event.get("final"):
                role = str(event.get("role") or "")
                text = str(event.get("text") or "").strip()
                if role == "user" and text and not saw_agent:
                    if not live_questions or live_questions[-1] != text:
                        live_questions.append(text)
                elif role == "agent" and text:
                    saw_agent = True
                    live_answer = text
                    turns += 1
            elif kind == "live.summary":
                live_tool_calls = int(event.get("tool_calls") or 0)
                live_errors = len(event.get("errors") or [])
            elif kind == "live.summary_error":
                live_errors += 1
            elif kind == "live.end":
                live_ended = True
            elif kind == "turn" and not task:
                for line in str(event.get("context") or "").splitlines():
                    if line.startswith("Task: "):
                        task = line[len("Task: "):].strip()
                        break
            elif kind == "run_done":
                status = str(event.get("status") or "done")
                summary = str(event.get("summary") or "")
                turns = int(event.get("turns") or 0)
                commands = int(event.get("commands") or 0)
    except (OSError, RunRecordError):
        # A killed process can leave a partial final JSON line. The list is
        # still useful: show what completed before it, marked incomplete.
        pass
    if is_live:
        if live_questions:
            task = "[Live] " + " ".join(live_questions)
        if live_ended:
            status = "done" if live_errors == 0 else "warn"
        summary = live_answer
        if live_errors:
            note = f"{live_errors} warning" + ("s" if live_errors != 1 else "")
            summary = f"{summary} ({note})".strip()
        commands = live_tool_calls
    return RunSummary(
        path=path,
        modified=modified,
        status=status,
        task=task,
        summary=summary,
        turns=turns,
        commands=commands,
        duration=duration,
    )


def collect_history(directory: str | Path, limit: int = 10) -> list[RunSummary]:
    """Newest first. Missing/unreadable files are skipped, never fatal."""
    directory = Path(directory)
    if not directory.is_dir():
        return []
    files = []
    for path in directory.glob("*.jsonl"):
        try:
            files.append((path.stat().st_mtime_ns, path.name, path))
        except OSError:
            continue
    files.sort(reverse=True)
    rows = []
    for _, _, path in files[: max(0, limit)]:
        try:
            rows.append(summarize_run(path))
        except OSError:
            continue
    return rows


def format_history(rows: list[RunSummary]) -> str:
    """A compact terminal table, one line per run."""
    lines = []
    for row in rows:
        when = datetime.fromtimestamp(row.modified).strftime("%m-%d %H:%M")
        task = " ".join(row.task.split())
        if len(task) > 60:
            task = task[:57] + "..."
        lines.append(
            f"{when}  {row.status:<10} {row.duration:6.1f}s "
            f"{row.turns:2d} turns {row.commands:3d} cmds  {task or '-'}"
        )
    return "\n".join(lines)
