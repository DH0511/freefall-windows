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


def test_all_windows_quick_open_targets_resolve_and_tolerate_chinese_punctuation():
    from freefall.act import windows_open as wo
    from freefall.instant import _WINDOWS_QUICK, match_windows_quick

    assert match("打开计算器。", platform="windows") is not None
    assert match_windows_quick("打开设置！") is not None
    for phrase, (kind, target) in _WINDOWS_QUICK.items():
        intent = match(phrase, platform="windows")
        assert intent is not None, phrase
        lines = plan(intent, 1280, 800)
        assert len(lines) == 1
        if kind == "open":
            app, opened_kind, err = wo.resolve_and_open(target, live=False)
            assert err is None and app and opened_kind in ("app", "folder"), (phrase, target, err)
