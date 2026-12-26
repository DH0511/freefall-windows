"""The native WebView2 HUD contract: page, assets, and its local endpoint."""

from __future__ import annotations

import http.client
import json
import threading
import tomllib
from pathlib import Path

from freefall import hud
from freefall.desktop import DesktopController, make_desktop_server, render_desktop_page


def test_hud_page_is_self_contained_and_polls_state():
    page = hud.render_hud_page("TOKEN-123")

    assert "TOKEN-123" in page and 'name="ff-token"' in page
    assert "/api/state" in page and "X-Freefall-Token" in page
    assert "confirming" in page and "等你确认" in page
    assert "setInterval(refresh,500)" in page
    assert "window.chrome.webview.postMessage('close')" in page
    assert "window.chrome.webview.postMessage('drag')" in page
    assert "Esc ×2" in page and "Ctrl+Alt+Shift+Q" in page
    host_ps = (hud._asset_dir() / "hud_host.ps1").read_text(encoding="utf-8")
    assert "SetWindowDisplayAffinity" in host_ps and "0x11" in host_ps
    assert "ReleaseCapture" in host_ps


def test_hud_assets_are_bundled_and_desktop_page_has_the_button():
    assert hud.available() is True
    page = render_desktop_page("tok123")

    assert 'id="hudButton"' in page
    assert "打开悬浮小窗" in page
    assert "/api/hud" in page


def test_webview2_runtime_assets_are_declared_as_package_data():
    """Building an MSI/wheel must carry the native host, not just the Python module."""
    root = Path(__file__).resolve().parents[1]
    metadata = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    package_data = metadata["tool"]["setuptools"]["package-data"]["freefall"]
    assert "assets/webview2/*" in package_data


class _LiveFakeProcess:
    def poll(self):
        return None

    def terminate(self):
        pass

    def wait(self, timeout=None):
        return 0


def test_hud_endpoint_starts_the_webview2_host_and_get_hud_is_tokenised(tmp_path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text('live_provider = "fake:live"\nprovider = "fake:planner"\n', encoding="utf-8")
    started = {}

    def fake_start(url):
        started["url"] = url
        return _LiveFakeProcess()

    monkeypatch.setattr(hud, "start_hud", fake_start)
    ctrl = DesktopController(str(cfg))
    server = make_desktop_server(ctrl, port=0)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request("GET", f"/hud?token={server.token}")
        response = conn.getresponse()
        page = response.read().decode("utf-8")
        assert response.status == 200 and server.token in page
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request(
            "POST",
            "/api/hud",
            json.dumps({}).encode(),
            {"X-Freefall-Token": server.token, "Content-Type": "application/json"},
        )
        response = conn.getresponse()
        body = json.loads(response.read())
        conn.close()
        assert response.status == 200 and body["ok"] is True
        assert started["url"] == f"http://127.0.0.1:{server.server_port}/hud"
    finally:
        server.shutdown()
        server.server_close()
        ctrl.shutdown()
