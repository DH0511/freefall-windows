"""Chinese Windows UIA titles must be first-class in live AX matching."""

from freefall.live.resolve import match_ax, words


def _button(title, y=0, x=10):
    return {"role": "AXButton", "title": title, "x": x, "y": y, "w": 60, "h": 28}


def test_words_tokenizes_chinese_content_and_role_words():
    toks = words("点击保存按钮")
    assert "保存" in toks
    assert "按钮" in toks


def test_chinese_instruction_matches_button_title():
    hit = match_ax("点击保存按钮", [_button("保存(S)"), _button("取消")])
    assert hit is not None
    candidate, score = hit
    assert candidate["title"] == "保存(S)"
    assert score >= 0.7


def test_chinese_long_title_uses_shingles():
    hit = match_ax("点击立即保存按钮", [_button("立即保存"), _button("另存为")])
    assert hit is not None and hit[0]["title"] == "立即保存"


def test_chinese_ordinal_selects_the_nth_control():
    candidates = [_button("结果", y=i * 40) for i in range(3)]
    hit = match_ax("第二个结果", candidates)
    assert hit is not None and hit[0]["y"] == 40
    hit = match_ax("最后一个结果", candidates)
    assert hit is not None and hit[0]["y"] == 80


def test_english_match_still_works_after_chinese_tokenizer():
    candidates = [_button("Save"), _button("Cancel")]
    hit = match_ax("Save button", candidates)
    assert hit is not None and hit[0]["title"] == "Save"
