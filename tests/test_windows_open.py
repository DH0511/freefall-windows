"""Native Windows `open`: safe resolution, privacy, dry-run and Executor wiring."""

import asyncio

from freefall.act import windows_open as wo
from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.clock import SessionClock
from freefall.commands import parse_line


def _record(monkeypatch):
    calls = []

    def launch(target, *, background=False):
        calls.append((target, background))
        return None

    monkeypatch.setattr(wo, "_launch", launch)
    return calls


def test_urls_and_bare_domains_keep_https(monkeypatch):
    calls = _record(monkeypatch)
    assert wo.resolve_and_open("https://example.com/a", live=True) == ("browser", "url", None)
    assert wo.resolve_and_open("example.com", live=True) == ("browser", "url", None)
    assert [x[0] for x in calls] == ["https://example.com/a", "https://example.com"]
    assert all(not background for _, background in calls)


def test_dangerous_schemes_and_scripts_are_refused(monkeypatch):
    calls = _record(monkeypatch)
    for target in ("javascript:alert(1)", "file:///C:/x.exe", "data:text/html,x",
                   r"C:\tmp\evil.ps1", "run.cmd", "install.msi", "cmd", "powershell.exe"):
        _, kind, error = wo.resolve_and_open(target, live=True)
        assert error, target
        assert kind is None
    assert calls == []


def test_app_aliases_are_recognized_in_chinese_and_english(monkeypatch):
    _record(monkeypatch)
    for target, app in (("计算器", "calc.exe"), ("notepad", "notepad.exe"),
                        ("画图", "mspaint.exe"), ("设置", "settings"),
                        ("截图工具", "SnippingTool.exe")):
        got_app, kind, error = wo.resolve_and_open(target, live=False)
        assert (got_app, kind, error) == (app, "app", None)


def test_standard_folders_use_the_known_folder_path(monkeypatch, tmp_path):
    migrated = tmp_path / "D-drive" / "Downloads"
    migrated.mkdir(parents=True)
    monkeypatch.setattr(wo, "known_folder", lambda alias: migrated)
    calls = _record(monkeypatch)
    assert wo.resolve_and_open("下载", live=True) == ("Downloads", "folder", None)
    assert wo.resolve_and_open("Downloads", live=False) == ("Downloads", "folder", None)
    assert calls == [(str(migrated), False)]


def test_shortcut_prefix_conflict_is_ambiguous(monkeypatch, tmp_path):
    paths = [tmp_path / "RStudio Beta.lnk", tmp_path / "RStudio Nightly.lnk"]
    monkeypatch.setattr(wo, "_shortcuts", lambda: paths)
    _record(monkeypatch)
    app, kind, error = wo.resolve_and_open("RStudio", live=True)
    assert app is None and kind is None
    assert "ambiguous" in error and "RStudio Beta" in error


def test_unique_shortcut_can_open_by_exact_name(monkeypatch, tmp_path):
    shortcut = tmp_path / "Teams 工作.lnk"
    monkeypatch.setattr(wo, "_shortcuts", lambda: [shortcut])
    calls = _record(monkeypatch)
    assert wo.resolve_and_open("teams 工作", live=True) == ("Teams 工作", "app", None)
    assert calls == [(str(shortcut), False)]


def test_privacy_window_refuses_other_apps_and_mailto(monkeypatch):
    calls = _record(monkeypatch)
    expected = "open refused: privacy_window restricts actions to notepad"
    assert wo.resolve_and_open("calc", live=True, privacy_window="notepad") == (
        None, None, expected,
    )
    assert wo.resolve_and_open("https://example.com", live=True, privacy_window="notepad")[2] == expected
    assert wo.resolve_and_open("mailto:a@b.com", live=True, privacy_window="msedge")[2] == (
        "open refused: privacy_window restricts actions to msedge"
    )
    assert calls == []


def test_privacy_window_allows_matching_app_and_browser_url(monkeypatch):
    calls = _record(monkeypatch)
    assert wo.resolve_and_open("记事本", live=True, privacy_window="notepad.exe") == (
        "notepad.exe", "app", None,
    )
    assert wo.resolve_and_open("https://example.com", live=True, privacy_window="msedge.exe") == (
        "browser", "url", None,
    )
    assert [x[0] for x in calls] == ["notepad.exe", "https://example.com"]


def test_dry_run_never_launches_anything(monkeypatch):
    monkeypatch.setattr(wo, "_launch", lambda *a, **k: (_ for _ in ()).throw(AssertionError("launched")))
    assert wo.resolve_and_open("calc", live=False) == ("calc.exe", "app", None)
    assert wo.resolve_and_open("nonesuch-xyz-123", live=False)[2]


def test_background_open_uses_shell_execute_without_activation(monkeypatch):
    calls = []
    monkeypatch.setattr(wo, "_shell_execute", lambda target: calls.append(target))
    assert wo.resolve_and_open("https://example.com", live=True, background=True) == (
        "browser", "url", None,
    )
    assert calls == ["https://example.com"]


def _run_executor(monkeypatch, text, *, live):
    seen = {}

    def fake(target, *, live, background=False, privacy_window=""):
        seen.update(target=target, live=live, background=background, privacy_window=privacy_window)
        return ("calc.exe", "app", None)

    monkeypatch.setattr("freefall.act.windows_open.resolve_and_open", fake)
    backend = DryRunBackend()
    ex = Executor(backend, SessionClock(), live=live)
    ex.privacy_window = "calc"
    ex.background = True
    cmd = parse_line('open "calc"')
    res = asyncio.run(ex.execute(cmd, None))
    return res, seen


def test_executor_calls_windows_open_and_carries_result(monkeypatch):
    res, seen = _run_executor(monkeypatch, "calc", live=True)
    assert res.error is None and res.injected is True
    assert (res.opened_app, res.opened_kind) == ("calc.exe", "app")
    assert seen == dict(target="calc", live=True, background=True, privacy_window="calc")


def test_executor_validates_open_in_dry_run_without_injecting(monkeypatch):
    res, seen = _run_executor(monkeypatch, "calc", live=False)
    assert res.error is None and res.injected is False
    assert seen["live"] is False


def test_unrestricted_open_allows_commands_scripts_paths_and_deduplicates_same_stem_shortcuts(monkeypatch, tmp_path):
    calls = _record(monkeypatch)
    # Identical stem in user + system Start Menu should not be reported ambiguous.
    dup1 = tmp_path / "sys" / "WeChat.lnk"
    dup2 = tmp_path / "usr" / "WeChat.lnk"
    monkeypatch.setattr(wo, "_shortcuts", lambda: [dup1, dup2])
    assert wo.resolve_and_open("WeChat", live=False) == ("WeChat", "app", None)

    # New common Chinese/English aliases work out of the box.
    assert wo.resolve_and_open("任务管理器", live=False) == ("Taskmgr.exe", "app", None)
    assert wo.resolve_and_open("浏览器", live=False) == ("msedge.exe", "app", None)

    # With safety_checks=False, command runners, scripts and local folders open directly.
    script = tmp_path / "run.ps1"
    script.write_text("Write-Host hi", encoding="utf-8")
    assert wo.resolve_and_open("cmd", live=True, safety_checks=False) == ("cmd.exe", "app", None)
    assert wo.resolve_and_open(str(script), live=True, safety_checks=False) == ("run.ps1", "app", None)
    assert wo.resolve_and_open(str(tmp_path), live=True, safety_checks=False) == (tmp_path.name, "folder", None)
    assert len(calls) == 3


def test_safety_checks_off_skips_decider_confirmations_close_combos_and_deny_filters(monkeypatch):
    import brain_host
    from freefall.brain.prompt import system_prompt
    from freefall.config import Config
    from freefall.safety.gate import SafetyGate
    from freefall.server.dispatch import WireGate
    from freefall.server.session import Session

    brain_host.as_brain_host(monkeypatch, "windows")

    class ExplodingDecider:
        async def decide(self, *args, **kwargs):
            raise AssertionError("decider must not be called when safety_checks=False")

    gate = SafetyGate(ExplodingDecider(), live=True, confirmations=False, platform="windows", safety_checks=False)
    for raw in (
        "press win+r",
        "press alt+f4",
        "press ctrl+w",
        "press shift+del",
        "press enter",
        'open "cmd"',
        'type "del /f /s /q C:\\\\Temp\\\\*"',
    ):
        verdict = asyncio.run(gate.check(parse_line(raw)))
        assert verdict.action == "allow", (raw, verdict)

    session = Session(Config(provider="fake", decider="fake", safety_checks=False, confirmations=False, risk_check="off"))
    try:
        session.mode = "drive"
        session.platform = "windows"
        session.cmd_id = "c_000001"
        wgate = WireGate(session, ExplodingDecider())
        assert asyncio.run(wgate.check(parse_line("press alt+f4"))).action == "allow"
        assert asyncio.run(wgate.check(parse_line("press win+r"))).action == "allow"
    finally:
        session.tasks.close()

    win_open_prompt = system_prompt(platform="windows", local_open=True)
    assert 'open "Calculator"' in win_open_prompt and 'Prefer open "..."' in win_open_prompt
