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


def test_local_confirm_in_windows_live_resolves_from_spoken_confirmation(monkeypatch, tmp_path):
    import asyncio
    import brain_host
    import freefall.server.dispatch as dispatch
    from freefall.commands import parse_line
    from freefall.config import Config
    from freefall.desktop import DesktopController
    from freefall.live.agent import LiveAgent
    from freefall.live.base import LiveEvent
    from freefall.live.fake import FakeLiveBackend
    from freefall.live.resolve import Resolver
    from freefall.safety.gate import Verdict
    from freefall.server.session import Session

    brain_host.as_brain_host(monkeypatch, "windows")

    entered = asyncio.Event()

    async def slow_terminal_confirm(_cmd, _verdict):
        entered.set()
        await asyncio.Event().wait()
        return False

    monkeypatch.setattr(dispatch, "terminal_confirm", slow_terminal_confirm)

    async def run():
        s = Session(Config(provider="fake", decider="fake"))
        try:
            s.local_confirm = True
            s.platform = "windows"
            s.mode = "drive"
            gate = dispatch.WireGate(s, None)
            agent = LiveAgent(s, FakeLiveBackend([]), Resolver(None, None, lambda: None), None)

            ask_task = asyncio.create_task(gate.ask(parse_line("press win+r"), Verdict("confirm", "system")))
            async with asyncio.timeout(2):
                await entered.wait()
            assert s.confirm_pending is not None
            await agent._on_event(LiveEvent("transcript_in", text="确认", final=True))
            approved = await ask_task
            assert approved is True
            assert s.confirm_pending is None
        finally:
            s.tasks.close()

    asyncio.run(run())

    cfg_path = tmp_path / "c.toml"
    cfg_path.write_text('live_provider = "fake:live"\nprovider = "fake:planner"\n', encoding="utf-8")
    ctrl = DesktopController(str(cfg_path))
    ctrl._handle_confirm("\n[confirm] press win+r (system). Run it? [y/N] ")
    assert ctrl.snapshot()["confirm"] is not None
    ctrl._handle_line("[confirm-resolved] allow")
    assert ctrl.snapshot()["confirm"] is None
