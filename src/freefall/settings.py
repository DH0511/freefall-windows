"""Readable settings and a small, conservative settings-file writer.

This is deliberately a terminal surface rather than a GUI: one command shows
what the brain will actually use after defaults, config files and environment
overrides; ``set`` edits a scalar top-level key in the user's TOML file and
validates the result before replacing the file.
"""

from __future__ import annotations

import json
import math
import re
import tempfile
import tomllib
from dataclasses import fields
from pathlib import Path
from typing import Any

from .config import Config, INTERNAL_FIELDS, load_config


def _editable() -> frozenset[str]:
    """Scalar settings that can be safely spelled as one TOML value."""
    defaults = Config()
    return frozenset(
        f.name
        for f in fields(Config)
        if f.name not in INTERNAL_FIELDS
        and isinstance(getattr(defaults, f.name), (str, int, float, bool))
    )


EDITABLE = _editable()


def _toml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("settings values must be finite")
        return repr(value)
    raise ValueError("unsupported settings value")


def parse_setting(name: str, raw: str) -> Any:
    """Convert and return the default-typed value for ``name``.

    Unknown/structured settings are refused: this command only edits scalar
    top-level TOML values, never key providers, base URLs or table contents.
    """
    if name not in EDITABLE:
        raise ValueError(f"unknown or unsupported setting: {name}")
    current = getattr(Config(), name)
    if isinstance(current, bool):
        lowered = raw.strip().lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off"):
            return False
        raise ValueError(f"{name} expects true or false")
    try:
        if isinstance(current, int):
            value: Any = int(raw.strip())
        elif isinstance(current, float):
            value = float(raw.strip())
        else:
            value = raw
    except ValueError as exc:
        raise ValueError(f"{name} expects a number") from exc
    _toml_scalar(value)
    return value


def write_setting(path: str | Path, name: str, raw: str) -> Any:
    """Set a scalar top-level key in ``path``, preserving every other line.

    The file is only replaced after the new bytes parse as TOML. No process is
    restarted and no file is touched for an unknown key or invalid value.
    """
    value = parse_setting(name, raw)
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    original = target.read_text(encoding="utf-8-sig") if target.exists() else ""
    lines = original.splitlines()
    first_table = next((i for i, line in enumerate(lines) if line.lstrip().startswith("[")), len(lines))
    assignment = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=")
    replaced = False
    for i in range(first_table):
        m = assignment.match(lines[i])
        if m and m.group(1) == name:
            lines[i] = f"{name} = {_toml_scalar(value)}"
            replaced = True
            break
    if not replaced:
        lines.insert(first_table, f"{name} = {_toml_scalar(value)}")
        if first_table + 1 < len(lines) and lines[first_table + 1].lstrip().startswith("["):
            lines.insert(first_table + 1, "")
    updated = "\n".join(lines) + "\n"
    try:
        tomllib.loads(updated)
    except ValueError as exc:
        raise ValueError(f"that value would make an invalid config: {exc}") from exc
    # Validate the candidate on a sibling temp file BEFORE replacing the
    # user's file. This catches type/range mistakes that TOML alone would
    # accept (for example action_pause_s = 11) without destroying a good file.
    trial: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="\n", dir=target.parent, prefix=f".{target.name}.", suffix=".check", delete=False
        ) as handle:
            handle.write(updated)
            trial = Path(handle.name)
        load_config(path=trial)
        trial.replace(target)
        trial = None
    finally:
        if trial is not None:
            trial.unlink(missing_ok=True)
    return value


def effective_settings(path: str | Path | None = None) -> tuple[Config, str]:
    """Effective config plus the user file a ``set`` would change."""
    cfg = load_config(path) if path else load_config()
    where = str(Path(path).expanduser()) if path else str(Path.home() / ".config" / "freefall" / "config.toml")
    return cfg, where
