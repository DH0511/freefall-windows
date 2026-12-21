"""A finite voice-file test must behave like an open microphone while tools act.

Qwen's server-VAD rejects image updates after the last audio chunk of a turn.
The local Live host keeps appending silent PCM until the turn's reply is done.
"""

import asyncio
from types import SimpleNamespace

from freefall import live_windows
from freefall.live.agent import LiveAgent


def test_hold_silence_streams_silent_pcm_until_reply():
    chunks = []
    live = SimpleNamespace(feed_audio=chunks.append)
    session = SimpleNamespace(live=live)
    reply = asyncio.Event()

    async def scenario():
        task = asyncio.create_task(live_windows._hold_silence(session, reply))
        await asyncio.sleep(0.07)
        assert len(chunks) >= 2
        reply.set()
        await asyncio.wait_for(task, 1.0)
        after_reply = len(chunks)
        await asyncio.sleep(0.05)
        assert len(chunks) == after_reply

    asyncio.run(scenario())
    assert all(len(chunk) == 960 and not any(chunk) for chunk in chunks)


def test_hold_silence_stops_when_session_ends():
    chunks = []
    session = SimpleNamespace(live=SimpleNamespace(feed_audio=chunks.append))
    reply = asyncio.Event()

    async def scenario():
        task = asyncio.create_task(live_windows._hold_silence(session, reply))
        await asyncio.sleep(0.04)
        session.live = None
        await asyncio.wait_for(task, 1.0)

    asyncio.run(scenario())
    assert chunks


def test_agent_is_busy_until_a_requested_tool_finishes():
    async def scenario():
        agent = LiveAgent.__new__(LiveAgent)
        agent._tool_tasks = {}
        assert not agent.awaiting_tools()
        release = asyncio.Event()
        task = asyncio.create_task(release.wait())
        agent._tool_tasks["call-1"] = task
        assert agent.awaiting_tools()
        release.set()
        await task
        assert not agent.awaiting_tools()

    asyncio.run(scenario())


def test_watch_input_jsonl_streams_typed_followups_once_live_is_running(tmp_path):
    import json

    path = tmp_path / "input.jsonl"
    path.write_text("", encoding="utf-8")
    emitted = []
    sent = []

    async def emit(kind, **data):
        emitted.append((kind, data))

    async def send_text(text):
        sent.append(text)

    session = SimpleNamespace(
        live=SimpleNamespace(backend=SimpleNamespace(send_text=send_text)),
        emit=emit,
    )
    killswitch = SimpleNamespace(stopped=False)

    async def scenario():
        watcher = asyncio.create_task(live_windows._watch_input_jsonl(session, killswitch, path))
        await asyncio.sleep(0.03)
        assert not watcher.done(), "watcher must stay alive while session.live is active"
        path.write_text(json.dumps({"text": "再算一下乘二"}, ensure_ascii=False) + "\n", encoding="utf-8")
        for _ in range(30):
            if sent:
                break
            await asyncio.sleep(0.02)
        killswitch.stopped = True
        await asyncio.wait_for(watcher, 1.0)

    asyncio.run(scenario())
    assert sent == ["再算一下乘二"]
    assert emitted == [("live.transcript", {"role": "user", "text": "再算一下乘二", "final": True})]
