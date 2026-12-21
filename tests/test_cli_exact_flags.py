"""The CLI takes whole flag names only (public #63 follow-up): before,
argparse read `--yes` as --yes-live and `--no-c` as --no-confirm, so a short
typed command could turn a new agent's checks off."""

import pytest

from freefall.cli import asks_to_be_taught, build_parser, handoff_task_text, wants_to_hand_off


@pytest.mark.parametrize(
    "argv",
    [
        ["run", "--text", "x", "--li"],
        ["run", "--text", "x", "--live", "--yes"],
        ["run", "--text", "x", "--no-c"],
        ["run", "--te", "x"],
        ["notes", "add", "Mail", "x", "--j"],
    ],
)
def test_a_flag_prefix_is_an_error(argv, capsys):
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(argv)
    assert exc.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err


def test_whole_flags_still_parse():
    args = build_parser().parse_args(["run", "--text", "x", "--live", "--yes-live", "--no-confirm"])
    assert args.live and args.yes_live and args.text == "x"


def test_guide_is_an_explicit_never_act_flag():
    args = build_parser().parse_args(["run", "--text", "teach me", "--guide"])
    assert args.guide and not args.live


def test_the_tray_icon_is_opt_in():
    plain = build_parser().parse_args(["run", "--text", "x"])
    with_tray = build_parser().parse_args(["run", "--text", "x", "--tray"])
    assert plain.tray is False
    assert with_tray.tray is True


def test_always_ready_tray_is_a_top_level_command():
    args = build_parser().parse_args(["tray"])
    assert args.func.__name__ == "cmd_tray"


def test_live_local_log_is_opt_in():
    plain = build_parser().parse_args(["live", "--yes-live"])
    logged = build_parser().parse_args(["live", "--yes-live", "--log", "--runs-dir", "logs"])
    assert plain.log is False
    assert logged.log is True and logged.runs_dir == "logs"


@pytest.mark.parametrize(
    "text",
    ["教我在计算器里算 7 加 8", "请告诉我如何新建记事本", "Teach me how to do 7 + 8", "怎么打开设置"],
)
def test_a_teaching_request_is_recognised(text):
    assert asks_to_be_taught(text)


@pytest.mark.parametrize(
    "text",
    ["", "打开计算器，计算 7 加 8，显示出结果后结束", "帮我新建一个备忘录", "不要点任何东西，教完我再说"],
)
def test_a_direct_task_is_not_turned_into_guide(text):
    assert not asks_to_be_taught(text)


@pytest.mark.parametrize("answer", ["你来", "你来。", " 你来操作 ", "Do it", "you do it!"])
def test_only_an_explicit_you_do_it_hands_over(answer):
    assert wants_to_hand_off(answer)


@pytest.mark.parametrize("answer", ["", "不要", "教我", "你来吧好吗", "yes"])
def test_other_answers_leave_the_guide_non_acting(answer):
    assert not wants_to_hand_off(answer)


def test_handoff_turns_the_teaching_request_into_the_action():
    assert handoff_task_text("教我在计算器里算出 7 加 8，不要真的点任何东西。") == "请直接操作完成：在计算器里算出 7 加 8"
