"""Bounded, local Chrome browser research: search, read pages, and summarize.

This is deliberately separate from the screen-input agent: it cannot submit
forms, log in, or spend money.  Chrome is launched headless with a throwaway
profile, so it never attaches to the user's normal browser session.
"""
from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, asdict
from html.parser import HTMLParser
from pathlib import Path
from typing import Any


@dataclass
class SearchHit:
    title: str
    url: str
    snippet: str
    excerpt: str = ""


def chrome_path() -> str | None:
    candidates = [
        os.environ.get("FREEFALL_CHROME"),
        os.path.join(os.environ.get("PROGRAMFILES", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("PROGRAMFILES", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
        shutil.which("chrome"), shutil.which("google-chrome"), shutil.which("msedge"),
    ]
    return next((c for c in candidates if c and Path(c).is_file()), None)


def browser_dom(url: str, timeout: float = 45.0) -> str:
    """Load a URL in headless Chrome and return its rendered HTML."""
    chrome = chrome_path()
    if not chrome:
        raise RuntimeError("Chrome or Edge was not found")
    with tempfile.TemporaryDirectory(prefix="freefall-browse-") as profile:
        args = [
            chrome, "--headless=new", "--disable-gpu", "--no-first-run",
            "--no-default-browser-check", "--hide-scrollbars", "--disable-extensions",
            f"--user-data-dir={profile}", "--dump-dom", url,
        ]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=flags)
        text = proc.stdout.decode("utf-8", "replace")
        if not text.strip():
            err = proc.stderr.decode("utf-8", "replace")[-500:]
            raise RuntimeError(f"Chrome returned no page ({proc.returncode}): {err}")
        return text


class _VisibleText(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "iframe"}
    BREAK = {"p", "div", "li", "h1", "h2", "h3", "h4", "tr", "section", "article", "br"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BREAK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in self.BREAK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.parts.append(data)


def visible_text(html_text: str) -> str:
    p = _VisibleText()
    p.feed(html_text)
    lines = [re.sub(r"\s+", " ", x).strip() for x in "".join(p.parts).splitlines()]
    return "\n".join(x for x in lines if x)


def _excerpt(page_html: str, limit: int = 1400) -> str:
    lines = visible_text(page_html).splitlines()
    # Prefer prose-like lines; keeps navigation and cookie banners out.
    useful = [x for x in lines if len(x) >= 30 and not re.search(r"cookie|privacy|登录|注册", x, re.I)]
    out: list[str] = []
    for line in useful:
        if line not in out:
            out.append(line)
        if sum(len(x) for x in out) >= limit:
            break
    return "\n".join(out)[:limit]


def _rss_hits(question: str) -> list[SearchHit]:
    q = urllib.parse.quote_plus(question)
    url = f"https://www.bing.com/search?format=rss&q={q}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 Freefall browser-research"})
    with urllib.request.urlopen(req, timeout=20) as r:
        root = ET.fromstring(r.read())
    out: list[SearchHit] = []
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        snippet = html.unescape(item.findtext("description") or "").strip()
        if title and link:
            out.append(SearchHit(title, link, snippet))
    return out


def _html_hits(page: str) -> list[SearchHit]:
    out: list[SearchHit] = []
    for m in re.finditer(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page, re.S | re.I):
        url = html.unescape(m.group(1))
        title = re.sub(r"<[^>]+>", "", m.group(2))
        title = html.unescape(re.sub(r"\s+", " ", title)).strip()
        if title and url.startswith("http"):
            out.append(SearchHit(title, url, ""))
    return out


def search(question: str, limit: int = 3) -> list[SearchHit]:
    # Bing's RSS answer is unreliable for CJK text on some networks.  If the
    # user wrote Chinese/Japanese/Korean, ask the configured model for a short
    # English query first; the article and report still use the user's language.
    search_question = _english_query(question)
    q = urllib.parse.quote_plus(search_question)
    search_url = f"https://www.bing.com/search?q={q}&setlang=zh-hans"
    try:
        browser_dom(search_url)  # prove the real browser can load the search.
    except Exception:
        pass
    try:
        hits = _rss_hits(search_question)
    except Exception:
        hits = _html_hits(browser_dom(search_url))
    seen: set[str] = set()
    unique = []
    for h in hits:
        if h.url not in seen:
            seen.add(h.url)
            unique.append(h)
    return unique[:limit]


def _english_query(question: str) -> str:
    """Best-effort query transliteration so CJK questions hit relevant Bing results."""
    try:
        import tomllib
        cfg = tomllib.loads((Path.home() / ".config" / "freefall" / "config.toml").read_text("utf-8"))
        provider = str(cfg.get("provider", ""))
        if not provider.startswith("openai-compatible:"):
            return question
        model = provider.split(":", 1)[1]
        base = str(cfg.get("base_urls", {}).get("openai-compatible", "")).rstrip("/")
        key_env = str(cfg.get("keys", {}).get("openai-compatible", ""))
        key = os.environ.get(key_env, "")
        if not (base and key):
            return question
        payload = {
            "model": model, "max_tokens": 60, "temperature": 0, "reasoning_effort": "none",
            "messages": [
                {"role": "system", "content": "Translate the user's search question to concise English search keywords. Reply with the query only, no quotes or explanation."},
                {"role": "user", "content": question},
            ],
        }
        req = urllib.request.Request(
            base + "/chat/completions", data=json.dumps(payload).encode(),
            headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=45) as r:
            data = json.loads(r.read())
        answer = (data["choices"][0]["message"]["content"] or "").strip()
        return answer.splitlines()[0].strip()[:200] or question
    except Exception:
        return question


def read_hit(hit: SearchHit) -> SearchHit:
    try:
        hit.excerpt = _excerpt(browser_dom(hit.url))
    except Exception as exc:
        hit.excerpt = f"(could not read page: {exc})"
    return hit


def _provider_summary(question: str, hits: list[SearchHit]) -> str | None:
    """Use the configured OpenAI-compatible planner, if present; never raise."""
    try:
        import tomllib
        cfg = tomllib.loads((Path.home() / ".config" / "freefall" / "config.toml").read_text("utf-8"))
        provider = str(cfg.get("provider", ""))
        if not provider.startswith("openai-compatible:"):
            return None
        model = provider.split(":", 1)[1]
        base = str(cfg.get("base_urls", {}).get("openai-compatible", "")).rstrip("/")
        key_env = str(cfg.get("keys", {}).get("openai-compatible", ""))
        key = os.environ.get(key_env, "")
        if not (base and key):
            return None
        sources = "\n\n".join(
            f"[{i+1}] {h.title}\n{h.url}\n{h.snippet}\n{h.excerpt}" for i, h in enumerate(hits)
        )
        payload = {
            "model": model, "max_tokens": 900, "temperature": 0.2,
            "reasoning_effort": "none",
            "messages": [
                {"role": "system", "content": "你是研究助手。只依据给出的网页资料，用中文给出简洁、可核对要点，附 [编号] 来源；资料不足就说不足，不要编造。"},
                {"role": "user", "content": f"问题：{question}\n\n资料：\n{sources}"},
            ],
        }
        req = urllib.request.Request(
            base + "/chat/completions", data=json.dumps(payload).encode(),
            headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=90) as r:
            data = json.loads(r.read())
        text = data["choices"][0]["message"]["content"].strip()
        return text or None
    except Exception:
        return None


def research(question: str, limit: int = 3, read: int = 2) -> dict[str, Any]:
    hits = search(question, limit)
    if not hits:
        raise RuntimeError("no search results")
    with ThreadPoolExecutor(max_workers=max(1, min(read, len(hits)))) as pool:
        list(pool.map(read_hit, hits[:read]))
    return {"question": question, "hits": [asdict(h) for h in hits],
            "summary": _provider_summary(question, hits)}


def render_report(result: dict[str, Any]) -> str:
    lines = [f"# 浏览器调研：{result['question']}", ""]
    if result.get("summary"):
        lines += ["## 整理", result["summary"], ""]
    lines += ["## 来源与页面摘录", ""]
    for i, h in enumerate(result["hits"], 1):
        lines += [f"{i}. [{h['title']}]({h['url']})", f"   {h['snippet']}"]
        if h.get("excerpt"):
            lines += ["   " + h["excerpt"].replace("\n", "\n   ")[:1400]]
        lines.append("")
    report = "\n".join(lines).rstrip()
    for mark in ("\u2060", "\u200b", "\ufeff"):
        report = report.replace(mark, "")
    return report


def asks_to_research(text: str | None) -> bool:
    """Say whether a plain-language request asks for autonomous web research."""
    t = (text or "").strip().lower()
    if not t:
        return False
    return bool(re.search(
        r"(搜索|搜一下|搜一搜|查一下|查资料|查一查|调研|找资料|网上查|网上找|帮我查|研究一下|"
        r"search the web|search online|look up|look this up|find sources|research this|do a web search)",
        t, re.I,
    ))
