"""Offline coverage for the local browser research workflow."""

from freefall import browser_research as br


def test_english_search_uses_the_model_normalized_keywords(monkeypatch):
    seen = []
    monkeypatch.setattr(br, "_english_query", lambda q: "Shanghai weather today temperature")
    monkeypatch.setattr(br, "browser_dom", lambda url: "<html></html>")
    monkeypatch.setattr(
        br, "_rss_hits",
        lambda q: seen.append(q) or [br.SearchHit("Shanghai", "https://a.example/weather", "snippet")],
    )
    hits = br.search("上海今天天气 气温", limit=2)
    assert seen == ["Shanghai weather today temperature"]
    assert [h.title for h in hits] == ["Shanghai"]


def test_search_deduplicates_by_url_and_honors_the_limit(monkeypatch):
    monkeypatch.setattr(br, "_english_query", lambda q: q)
    monkeypatch.setattr(br, "browser_dom", lambda url: "<html></html>")
    monkeypatch.setattr(
        br, "_rss_hits",
        lambda q: [
            br.SearchHit("One", "https://one.example/", "a"),
            br.SearchHit("One again", "https://one.example/", "b"),
            br.SearchHit("Two", "https://two.example/", "c"),
        ],
    )
    assert [h.title for h in br.search("weather", limit=2)] == ["One", "Two"]


def test_research_requests_are_recognised_in_chinese_and_english():
    for text in (
        "帮我搜索一下上海今天的天气并整理出来",
        "网上查资料，调研 Freefall 的功能",
        "search the web for Shanghai weather today and summarize it",
        "look it up and find sources",
    ):
        assert br.asks_to_research(text)
    for text in ("打开计算器算 7 加 8", "帮我打开 Chrome", "", None):
        assert not br.asks_to_research(text)
