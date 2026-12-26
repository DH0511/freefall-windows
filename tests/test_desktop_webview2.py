"""Native WebView2 main desktop window host, tray hide/restore, and dock UI."""

from __future__ import annotations

import ctypes
from types import SimpleNamespace

from freefall import desktop, hud
from freefall.act import windows_focus as wf


def test_desktop_webview2_host_assets_and_close_dock_controls_exist():
    assert hud.desktop_available() is True
    host_ps = (hud._asset_dir() / "desktop_host.ps1").read_text(encoding="utf-8")
    assert "DwmSetWindowAttribute" in host_ps
    assert "desktop_window.json" in host_ps
    assert "hide_to_tray" in host_ps and "exit_app" in host_ps and "dock_toggle" in host_ps
    assert "__ffAskClose" in host_ps

    page = desktop.render_desktop_page("tok-native")
    assert 'id="dockButton"' in page and "窄栏停靠" in page
    assert 'id="trayHideButton"' in page and "收进托盘" in page
    assert 'id="closeOverlay"' in page
    assert 'id="closeToTray"' in page and "最小化到托盘" in page
    assert 'id="closeExit"' in page and "彻底退出" in page


def test_launch_desktop_window_prefers_native_webview2_over_browser(monkeypatch):
    monkeypatch.delenv("FREEFALL_DESKTOP_BROWSER", raising=False)
    monkeypatch.delenv("FREEFALL_NO_WEBVIEW2", raising=False)
    launched = {}

    class FakeProc:
        def poll(self):
            return None

    monkeypatch.setattr(hud, "desktop_available", lambda: True)
    monkeypatch.setattr(
        hud, "start_desktop_host", lambda url, **kw: (launched.setdefault("wv", url) and FakeProc())
    )
    monkeypatch.setattr(
        desktop, "_find_browser", lambda: (_ for _ in ()).throw(AssertionError("must not search Chrome"))
    )

    proc = desktop.launch_desktop_window("http://127.0.0.1:54321/")
    assert proc is not None and launched["wv"] == "http://127.0.0.1:54321/"


def test_present_desktop_window_restores_hidden_tray_window(monkeypatch):
    monkeypatch.setattr(wf, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.delenv("FREEFALL_NO_FOCUS_RELEASE", raising=False)

    titles = {404: "Freefall 桌面"}
    visible = {404: False}
    shown = []
    focused = []

    def enum_windows(cb, lparam):
        cb(404, lparam)
        return True

    def get_title(hwnd, buf, _n):
        buf.value = titles.get(hwnd, "")
        return len(buf.value)

    def show_window(hwnd, cmd):
        shown.append((hwnd, cmd))
        if cmd == wf.SW_SHOW:
            visible[hwnd] = True
        return True

    fake_u = SimpleNamespace(
        EnumWindows=enum_windows,
        IsWindowVisible=lambda h: visible.get(h, False),
        IsIconic=lambda _h: False,
        GetWindowTextLengthW=lambda h: len(titles.get(h, "")),
        GetWindowTextW=get_title,
        ShowWindow=show_window,
        SetForegroundWindow=lambda h: focused.append(h) or True,
    )
    monkeypatch.setattr(wf, "_user32", lambda: (ctypes, SimpleNamespace(BOOL=ctypes.c_int, HWND=ctypes.c_void_p, LPARAM=ctypes.c_ssize_t), fake_u))

    assert wf.present_desktop_window() is True
    assert shown == [(404, wf.SW_SHOW)]
    assert focused == [404]
