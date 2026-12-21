"""The idle notification-area menu can hand off to a real Live session."""

import sys

from freefall import tray_win


def test_idle_tray_start_live_command_runs_the_real_cli():
    assert tray_win._live_command() == [
        sys.executable,
        "-I",
        "-B",
        "-m",
        "freefall.cli",
        "live",
        "--tray",
    ]


def test_idle_tray_start_live_opens_a_new_console(monkeypatch):
    calls = []

    def fake_popen(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return object()

    monkeypatch.setattr(tray_win.subprocess, "Popen", fake_popen)
    assert tray_win._spawn_live() is True
    assert calls == [
        (
            tray_win._live_command(),
            {"creationflags": tray_win.subprocess.CREATE_NEW_CONSOLE},
        )
    ]


def test_idle_tray_start_live_keeps_icon_when_the_console_cannot_open(monkeypatch, capsys):
    def fail(*args, **kwargs):
        raise OSError("no console")

    monkeypatch.setattr(tray_win.subprocess, "Popen", fail)
    assert tray_win._spawn_live() is False
    assert "could not start Freefall Live: no console" in capsys.readouterr().err


def test_tray_stop_uses_the_named_event_not_synthetic_hotkeys(monkeypatch):
    from freefall.act import interrupt_win

    calls = []
    monkeypatch.setattr(interrupt_win, "signal_stop_event", lambda: calls.append(True))
    tray_win._send_stop_hotkey()
    assert calls == [True]


def test_named_stop_event_wakes_a_listener():
    import ctypes
    from ctypes import wintypes

    from freefall.act.interrupt_win import STOP_EVENT_NAME, signal_stop_event

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.CreateEventW(None, True, False, STOP_EVENT_NAME)
    assert handle
    try:
        signal_stop_event()
        assert kernel32.WaitForSingleObject(handle, 500) == 0
    finally:
        kernel32.CloseHandle(handle)


def test_summon_hotkey_parser_supports_named_shortcuts_and_empty():
    assert tray_win.parse_summon_hotkey("Ctrl+Shift+Space") == (
        tray_win.MOD_CONTROL | tray_win.MOD_SHIFT,
        0x20,
    )
    assert tray_win.parse_summon_hotkey("alt+space") == (tray_win.MOD_ALT, 0x20)
    assert tray_win.parse_summon_hotkey("") is None
    assert tray_win.parse_summon_hotkey("ctrl+shift") is None


def test_summon_hotkey_conflict_degrades_without_raising(capsys):
    class FakeUser32:
        calls = []

        def RegisterHotKey(self, hwnd, ident, modifiers, vk):
            self.calls.append((hwnd, ident, modifiers, vk))
            return 0

    user32 = FakeUser32()
    assert tray_win._register_summon_hotkey(user32, 77, "ctrl+shift+space") is False
    assert user32.calls == [
        (77, tray_win.HOTKEY_ID, tray_win.MOD_CONTROL | tray_win.MOD_SHIFT | tray_win.MOD_NOREPEAT, 0x20)
    ]
    assert "still works" in capsys.readouterr().err


def test_summon_hotkey_empty_is_disabled_and_registers_nothing():
    class FakeUser32:
        def RegisterHotKey(self, *args):
            raise AssertionError("empty setting must not register anything")

    assert tray_win._register_summon_hotkey(FakeUser32(), 77, "") is False


def test_desktop_window_toggle_state_machine(monkeypatch):
    from freefall.act import windows_focus

    state = {"foreground": False}
    calls = []

    monkeypatch.setattr(
        windows_focus, "desktop_is_foreground", lambda: state["foreground"]
    )
    monkeypatch.setattr(windows_focus, "capture_target_window", lambda: 555)

    def show():
        calls.append("show")
        state["foreground"] = True
        return True

    def hide(target):
        calls.append(("hide", target))
        state["foreground"] = False
        return True

    monkeypatch.setattr(windows_focus, "present_desktop_window", show)
    monkeypatch.setattr(windows_focus, "yield_desktop_window", hide)
    toggle = tray_win.DesktopWindowToggle()
    assert toggle() is True
    assert toggle.visible is True and toggle.target_hwnd == 555
    assert toggle() is False
    assert toggle.visible is False
    assert calls == ["show", ("hide", 555)]
