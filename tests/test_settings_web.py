"""The optional settings browser UI is loopback-only and edits the same safe
scalar TOML keys as `freefall settings set`."""

from __future__ import annotations

import http.client
import re
from threading import Thread
from urllib.parse import urlencode

from freefall.cli import build_parser, main
from freefall.config import load_config
from freefall.settings_web import make_settings_server


def _start(path):
    server = make_settings_server(path, port=0)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    return server


def _request(server, method, target, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    try:
        conn.request(method, target, body=body, headers=headers or {})
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        conn.close()


def _token(page):
    return re.search(rb'name="csrf" value="([^"]+)"', page).group(1).decode("ascii")


def test_settings_web_form_escapes_values_and_exposes_no_secret(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(
        'provider = "fake:demo"\nconfirmations = true\ncustom_instructions = "<script>alert(1)</script>"\n',
        encoding="utf-8",
    )
    server = _start(p)
    try:
        status, headers, page = _request(server, "GET", "/")
        assert status == 200 and headers["Cache-Control"] == "no-store"
        assert b"<title>Freefall settings</title>" in page
        assert b"&lt;script&gt;alert(1)&lt;/script&gt;" in page
        assert b"<script>alert(1)</script>" not in page
        assert b'name="s__provider"' in page and b'value="fake:demo"' in page
        assert b'name="s__confirmations"' in page and b"<option value=\"true\" selected>" in page
        assert len(_token(page)) >= 32
    finally:
        server.shutdown()
        server.server_close()


def test_settings_web_post_saves_changes_atomically_without_rewriting_tables(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(
        'provider = "fake:demo"\nconfirmations = true\nmax_turns = 4\n\n'
        '[keys]\nopenai-compatible = "DASHSCOPE_API_KEY"\n',
        encoding="utf-8",
    )
    server = _start(p)
    try:
        _status, _headers, page = _request(server, "GET", "/")
        data = urlencode(
            {
                "csrf": _token(page),
                "s__max_turns": "9",
                "s__confirmations": "false",
                "s__custom_instructions": '用中文回答。\nSay "done" when finished.',
            }
        ).encode("utf-8")
        status, headers, _body = _request(server, "POST", "/save", data,
                                          {"Content-Type": "application/x-www-form-urlencoded"})
        assert status == 303 and headers["Location"] == "/?saved=1"
        text = p.read_text(encoding="utf-8")
        assert 'provider = "fake:demo"' in text and "[keys]" in text
        cfg = load_config(path=p)
        assert cfg.max_turns == 9 and cfg.confirmations is False
        assert cfg.custom_instructions == '用中文回答。\nSay "done" when finished.'
        status, _headers, page = _request(server, "GET", "/?saved=1")
        assert status == 200 and b"Saved." in page
    finally:
        server.shutdown()
        server.server_close()


def test_settings_web_bad_value_keeps_original_file_and_token_is_required(tmp_path):
    p = tmp_path / "config.toml"
    before = 'provider = "fake:demo"\nconfirmations = true\nmax_turns = 4\n'
    p.write_text(before, encoding="utf-8")
    server = _start(p)
    try:
        _status, _headers, page = _request(server, "GET", "/")
        body = urlencode({"csrf": _token(page), "s__max_turns": "9", "s__action_pause_s": "11"}).encode()
        status, _headers, reply = _request(server, "POST", "/save", body)
        assert status == 400 and b"between 0 and 10 seconds" in reply
        assert p.read_text(encoding="utf-8") == before
        status, _headers, reply = _request(server, "POST", "/save",
                                          urlencode({"s__max_turns": "9"}).encode())
        assert status == 403 and b"Forbidden" in reply
        assert p.read_text(encoding="utf-8") == before
    finally:
        server.shutdown()
        server.server_close()


def test_settings_ui_cli_routes_to_loopback_server(monkeypatch, tmp_path, capsys):
    args = build_parser().parse_args(
        ["settings", "--config", str(tmp_path / "config.toml"), "ui", "--port", "0", "--no-open"]
    )
    assert args.settings_cmd == "ui" and args.port == 0 and args.no_open
    seen = {}
    import freefall.settings_web as web

    def fake_serve(config, port, *, open_browser):
        seen.update(config=config, port=port, open_browser=open_browser)
        return 0

    monkeypatch.setattr(web, "serve_settings", fake_serve)
    assert main(["settings", "--config", str(tmp_path / "config.toml"), "ui", "--port", "0", "--no-open"]) == 0
    assert seen == {"config": str(tmp_path / "config.toml"), "port": 0, "open_browser": False}
