"""Local routine-library persistence for the CLI/desktop task path."""

import json

import pytest

from freefall.cli import build_parser
from freefall.server.routines import match
from freefall.skills import RoutineLibraryError, delete, listing, load, save
from test_routine_steps import search


def test_save_load_match_and_delete_round_trip(tmp_path):
    path = tmp_path / "routines.json"
    assert load(path) == {}
    assert listing(path) == []

    routine = search().candidate("done")
    assert routine is not None
    save(path, "Weekly report", routine)

    loaded = load(path)
    assert match(loaded, "run weekly report") == routine
    assert listing(path) == [{"name": "Weekly report", "steps": len(routine.steps)}]
    assert delete(path, "WEEKLY REPORT") is True
    assert delete(path, "not there") is False
    assert load(path) == {}


def test_update_same_name_preserves_other_entries(tmp_path):
    path = tmp_path / "routines.json"
    routine = search().candidate("done")
    save(path, "first", routine)
    save(path, "second", routine)
    save(path, "first", routine)
    assert [row["name"] for row in listing(path)] == ["first", "second"]
    assert len(load(path)) == 2
    assert json.loads(path.read_text(encoding="utf-8"))["routines"][0]["name"] == "first"


def test_bad_file_is_refused_and_not_overwritten(tmp_path):
    path = tmp_path / "routines.json"
    bad = '{"routines": [{"name": "x", "plan": {"steps": "secret"}}]}'
    path.write_text(bad, encoding="utf-8")
    with pytest.raises(RoutineLibraryError):
        load(path)
    with pytest.raises(RoutineLibraryError):
        save(path, "new", search().candidate("done"))
    assert path.read_text(encoding="utf-8") == bad
    assert listing(path) == []


def test_bad_name_is_refused(tmp_path):
    path = tmp_path / "routines.json"
    routine = search().candidate("done")
    with pytest.raises(RoutineLibraryError):
        save(path, "", routine)
    with pytest.raises(RoutineLibraryError):
        save(path, "x" * 81, routine)
    assert not path.exists()


def test_run_options_advertise_local_routines():
    args = build_parser().parse_args(
        ["run", "--text", "x", "--routines-file", "my.json", "--save-routine", "weekly report"]
    )
    assert args.routines_file == "my.json"
    assert args.save_routine == "weekly report"
    plain = build_parser().parse_args(["run", "--text", "x"])
    assert plain.routines_file is None and plain.save_routine is None
