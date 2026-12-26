"""User-owned reusable routines for the terminal and desktop task paths.

The wire protocol has its own routine catalogue because the client owns that
file.  The CLI and the desktop app are such local clients, so they keep the
same small, validated JSON shape:

    {"routines": [{"name": "sort the folder", "plan": {...}}]}

No raw command, screen-coordinate or accessibility value is ever stored here:
``tasks.routines.Routine`` already describes actions by role and visible name.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .tasks.routines import Routine, RoutineError
from .server.routines import catalog, MAX_ROUTINES


class RoutineLibraryError(ValueError):
    """A local routine file could not be read or safely updated."""


def _path(path: str | os.PathLike[str]) -> Path:
    return Path(path).expanduser()


def _rows(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, dict) and set(data) == {"routines"}:
        rows = data["routines"]
    elif isinstance(data, list):
        rows = data
    else:
        raise RoutineLibraryError("routine file: expected {'routines': [...]}")
    if not isinstance(rows, list):
        raise RoutineLibraryError("routine file: routines must be a list")
    return rows


def load(path: str | os.PathLike[str]) -> dict[str, Routine]:
    """Return a validated name→Routine map. A missing file is an empty library."""
    target = _path(path)
    if not target.exists():
        return {}
    try:
        if target.stat().st_size > 1_000_000:
            raise RoutineLibraryError("routine file is larger than 1 MB")
        data = json.loads(target.read_text(encoding="utf-8-sig"))
    except RoutineLibraryError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RoutineLibraryError(f"cannot read {target.name}: {exc}") from exc
    try:
        return catalog({"routines": _rows(data)})
    except RoutineError as exc:
        raise RoutineLibraryError(str(exc)) from exc


def listing(path: str | os.PathLike[str], *, include_meta: bool = False) -> list[dict[str, Any]]:
    """Public names and sizes for a UI. Never expose the stored plan."""
    target = _path(path)
    if not target.exists():
        return []
    try:
        data = json.loads(target.read_text(encoding="utf-8-sig"))
        rows = _rows(data)
        # Validate the whole file before showing any of it.
        found = catalog({"routines": rows})
    except Exception:
        return []
    out = []
    for key, routine in found.items():
        name = next((row.get("name") for row in rows if _key(row.get("name", "")) == key), key)
        item: dict[str, Any] = {"name": name, "steps": len(routine.steps)}
        if include_meta:
            item["accepts_input"] = routine.accepts_input
            item["has_input_slot"] = routine.has_input_slot
        out.append(item)
    return out


def _key(name: Any) -> str:
    return " ".join(str(name).split()).casefold()


def _checked_name(name: str) -> str:
    name = str(name or "").strip()
    if not name or not name.isprintable() or not _key(name):
        raise RoutineLibraryError("routine name: enter printable text with at least one word")
    if len(name) > 80:
        raise RoutineLibraryError("routine name: at most 80 characters")
    return name


def _write(path: Path, rows: list[dict[str, Any]]) -> None:
    # Validate before touching the existing file, then replace atomically.
    try:
        catalog({"routines": rows})
    except RoutineError as exc:
        raise RoutineLibraryError(str(exc)) from exc
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps({"routines": rows}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(temporary, path)


def save(path: str | os.PathLike[str], name: str, routine: Routine) -> None:
    """Add or replace a named routine in *path*, preserving all others."""
    target = _path(path)
    if target.exists():
        try:
            data = json.loads(target.read_text(encoding="utf-8-sig"))
            rows = list(_rows(data))
        except RoutineLibraryError:
            raise
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise RoutineLibraryError(f"cannot read {target.name}: {exc}") from exc
    else:
        rows = []
    name = _checked_name(name)
    key = _key(name)
    if not any(_key(row.get("name", "")) == key for row in rows if isinstance(row, dict)):
        if len(rows) >= MAX_ROUTINES:
            raise RoutineLibraryError(
                f"routine library is full ({MAX_ROUTINES}); delete one before adding another"
            )
    replacement = {"name": name, "plan": routine.payload()}
    replaced = False
    for index, row in enumerate(rows):
        if isinstance(row, dict) and _key(row.get("name", "")) == key:
            rows[index] = replacement
            replaced = True
            break
    if not replaced:
        rows.append(replacement)
    _write(target, rows)


def delete(path: str | os.PathLike[str], name: str) -> bool:
    """Remove a named routine. Returns False if it was not present."""
    target = _path(path)
    try:
        data = json.loads(target.read_text(encoding="utf-8-sig"))
        rows = list(_rows(data))
    except FileNotFoundError:
        return False
    except (OSError, UnicodeError, json.JSONDecodeError, RoutineLibraryError) as exc:
        raise RoutineLibraryError(f"cannot read {target.name}: {exc}") from exc
    key = _key(name)
    kept = [row for row in rows if not (isinstance(row, dict) and _key(row.get("name", "")) == key)]
    if len(kept) == len(rows):
        return False
    _write(target, kept)
    return True
