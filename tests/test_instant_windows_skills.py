from freefall.instant import match, plan


def test_windows_desktop_phrases_are_zero_model_instant_actions():
    assert plan(match("打开计算器", platform="windows"), 1280, 800) == ['open "计算器"']
    assert plan(match("显示桌面", platform="windows"), 1280, 800) == ["press win+d"]
    assert plan(match("复制", platform="windows"), 1280, 800) == ["press control+c"]
    assert plan(match("全选", platform="windows"), 1280, 800) == ["press control+a"]
    assert plan(match("关闭窗口", platform="windows"), 1280, 800) == ["press alt+F4"]
    assert plan(match("截图", platform="windows"), 1280, 800) == ["press win+shift+s"]


def test_windows_only_skills_do_not_match_other_platforms():
    assert match("打开计算器", platform="macos") is None
    assert match("显示桌面", platform="macos") is None
