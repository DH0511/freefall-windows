from freefall.live.voice_confirm import voice_confirmation


def test_short_spoken_answers_are_explicit_yes_or_no():
    assert voice_confirmation("确认") is True
    assert voice_confirmation("可以！") is True
    assert voice_confirmation("yes") is True
    assert voice_confirmation("不对") is False
    assert voice_confirmation("取消吧") is False
    assert voice_confirmation("不要执行") is None
    assert voice_confirmation("确认一下这个文件里的内容") is None
    assert voice_confirmation("") is None
