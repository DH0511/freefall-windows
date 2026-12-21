"""Small loopback-only browser editor for the scalar Freefall settings.

This is deliberately not a cloud service: the server binds 127.0.0.1, has no
authentication beyond an unguessable per-process CSRF token, and edits only
``settings.EDITABLE`` scalar keys in the same TOML file the CLI edits.  It
never includes API-key values or any Freefall logs/screenshots in the page.
"""

from __future__ import annotations

import hmac
import html
import os
import secrets
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .config import ConfigError, load_config
from .settings import EDITABLE, effective_settings, parse_setting, write_setting


SETTING_GROUPS = (
    ("Model / voice", ("provider", "decider", "stt", "stt_language", "live_provider", "grounder", "reasoning_effort")),
    ("Screen / speed", ("max_edge", "fps", "jpeg_quality", "change_threshold", "heartbeat_s",
                         "max_turns", "max_seconds", "frames_per_turn", "action_pause_s")),
    ("Safety", ("safety_checks", "confirmations", "risk_check", "risk_threshold", "risk_timeout_s",
                "risk_fast_path", "drive_allowed")),
    ("Storage", ("log_sessions", "app_notes", "data_dir", "runs_dir")),
)


def _groups() -> list[tuple[str, list[str]]]:
    seen: set[str] = set()
    result: list[tuple[str, list[str]]] = []
    for title, names in SETTING_GROUPS:
        present = [name for name in names if name in EDITABLE and name not in seen]
        seen.update(present)
        if present:
            result.append((title, present))
    rest = sorted(EDITABLE - seen)
    if rest:
        result.append(("Other", rest))
    return result


def _control(name: str, value: Any) -> str:
    ident = "s__" + name
    escaped_name = html.escape(ident, quote=True)
    if isinstance(value, bool):
        yes = " selected" if value else ""
        no = "" if value else " selected"
        return (
            f'<select id="{escaped_name}" name="{escaped_name}">'
            f'<option value="true"{yes}>true</option><option value="false"{no}>false</option></select>'
        )
    escaped_value = html.escape(str(value), quote=True)
    if name == "custom_instructions":
        return f'<textarea id="{escaped_name}" name="{escaped_name}" rows="6" maxlength="4000">{escaped_value}</textarea>'
    return f'<input id="{escaped_name}" name="{escaped_name}" type="text" value="{escaped_value}" spellcheck="false">'


def render_page(cfg: Any, *, csrf: str, config_path: str, saved: bool = False, error: str = "") -> str:
    notice = ""
    if saved:
        notice = '<p class="notice">Saved. Restart a running Freefall session or brain to apply the change.</p>'
    if error:
        notice = f'<p class="error">Not saved: {html.escape(error)}</p>'
    sections: list[str] = []
    for title, names in _groups():
        rows = []
        for name in names:
            control = _control(name, getattr(cfg, name))
            rows.append(
                f'<label class="field" for="{"s__" + name}"><code>{html.escape(name)}</code>'
                f'<span class="control">{control}</span></label>'
            )
        sections.append(
            f'<fieldset><legend>{html.escape(title)}</legend>' + "".join(rows) + "</fieldset>"
        )
    return (
        "<!doctype html><html lang='en'><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Freefall settings</title>"
        "<style>"
        "body{font:15px system-ui,sans-serif;background:#10141b;color:#e6e8ec;max-width:900px;margin:24px auto;padding:0 16px}"
        "h1{margin-bottom:4px}.where{color:#9da9bb;overflow-wrap:anywhere}"
        "fieldset{border:1px solid #303a4a;border-radius:10px;margin:16px 0;padding:8px 16px}"
        "legend{font-weight:700}.field{display:grid;grid-template-columns:minmax(170px,260px) 1fr;gap:12px;"
        "align-items:center;margin:9px 0}input,select,textarea{width:100%;box-sizing:border-box;"
        "background:#0d1118;color:#e6e8ec;border:1px solid #465368;border-radius:6px;padding:7px}"
        ".control{display:block}.notice{background:#174b35;padding:10px;border-radius:6px}"
        ".error{background:#5a2630;padding:10px;border-radius:6px}button{padding:9px 18px;margin:12px 0;"
        "font-weight:700;background:#2b66c9;color:white;border:0;border-radius:7px}"
        "</style>"
        "<h1>Freefall settings</h1>"
        f"<p class='where'>Config file: <code>{html.escape(config_path)}</code>. "
        "This page is local-only and never shows API keys, screenshots or transcripts.</p>"
        + notice
        + '<form method="post" action="/save" autocomplete="off">'
        + f'<input type="hidden" name="csrf" value="{html.escape(csrf, quote=True)}">'
        + "".join(sections)
        + '<button type="submit">Save settings</button></form>'
        + "<p class='where'>Changes are written atomically after validation. "
        "Restart any running session or the brain to pick them up. "
        "The read-only status page is available with <code>freefall dashboard</code>.</p>"
        "</html>"
    )


def _apply_changes(path: str | Path, changes: dict[str, str]) -> list[str]:
    """Validate the whole form, then replace the config once.

    Writing sequentially to the real file could leave a half-saved form when a
    later value fails validation.  Staging on a sibling copy avoids that.
    """
    cfg = load_config(path=path)
    pending: dict[str, str] = {}
    for name, raw in changes.items():
        if name not in EDITABLE:
            raise ValueError(f"unknown or unsupported setting: {name}")
        if parse_setting(name, raw) != getattr(cfg, name):
            pending[name] = raw
    if not pending:
        return []

    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.web-", suffix=".tmp", dir=str(target.parent))
    os.close(fd)
    trial = Path(temp_name)
    try:
        if target.exists():
            trial.write_bytes(target.read_bytes())
        for name, raw in pending.items():
            write_setting(trial, name, raw)
        load_config(path=trial)  # final whole-file check, including cross-field limits
        trial.replace(target)
    finally:
        trial.unlink(missing_ok=True)
    return list(pending)


class SettingsHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], config_path: str):
        super().__init__(address, _Handler)
        self.config_path = str(config_path)
        self.csrf_token = secrets.token_urlsafe(32)


class _Handler(BaseHTTPRequestHandler):
    server: SettingsHTTPServer

    def log_message(self, *_args: Any) -> None:
        return

    def _body(self, status: int, body: str, *, headers: dict[str, str] | None = None) -> None:
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(payload)

    def _page(self, *, saved: bool = False, error: str = "") -> str:
        cfg = load_config(path=self.server.config_path)
        return render_page(cfg, csrf=self.server.csrf_token, config_path=self.server.config_path,
                           saved=saved, error=error)

    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        url = urlparse(self.path)
        if url.path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        if url.path != "/":
            self.send_error(404)
            return
        try:
            saved = parse_qs(url.query).get("saved") == ["1"]
            self._body(200, self._page(saved=saved))
        except ConfigError as exc:
            self._body(500, f"<h1>Settings unavailable</h1><p>{html.escape(str(exc))}</p>")

    def do_POST(self) -> None:  # noqa: N802 (http.server API)
        if urlparse(self.path).path != "/save":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self.send_error(400)
            return
        if length < 0 or length > 1_000_000:
            self.send_error(413)
            return
        try:
            form = parse_qs(self.rfile.read(length).decode("utf-8"), keep_blank_values=True)
        except (UnicodeDecodeError, ValueError):
            self.send_error(400)
            return
        sent_token = form.get("csrf", [""])[0]
        if not hmac.compare_digest(sent_token, self.server.csrf_token):
            self._body(403, "<h1>Forbidden</h1><p>Missing or stale form token. Reopen the settings page.</p>")
            return
        changes = {
            key[3:]: values[-1]
            for key, values in form.items()
            if key.startswith("s__") and values
        }
        try:
            _apply_changes(self.server.config_path, changes)
        except (ValueError, ConfigError, OSError) as exc:
            try:
                page = self._page(error=str(exc))
            except ConfigError as read_exc:
                page = f"<h1>Settings unavailable</h1><p>{html.escape(str(read_exc))}</p>"
            self._body(400, page)
            return
        self._body(303, "", headers={"Location": "/?saved=1"})


def make_settings_server(config_path: str | Path | None = None, port: int = 8767) -> SettingsHTTPServer:
    """Create (but do not start) a loopback settings server for this config."""
    _cfg, where = effective_settings(config_path)
    return SettingsHTTPServer(("127.0.0.1", port), where)


def serve_settings(config_path: str | Path | None = None, port: int = 8767, *, open_browser: bool = True) -> int:
    server = make_settings_server(config_path, port)
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"settings UI: {url}", flush=True)
    print("Local only. Press Ctrl+C to stop; restart a running session to apply changes.", flush=True)
    if open_browser:
        import webbrowser

        webbrowser.open(url)
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\nsettings UI stopped")
    finally:
        server.server_close()
    return 0
