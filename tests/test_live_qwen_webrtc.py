"""Qwen WebRTC transport: message semantics and the continuous media tracks."""

from __future__ import annotations

import asyncio
import io
import json
from types import SimpleNamespace

from PIL import Image

from freefall import config as cfgmod
from freefall.live import TOOLS, make_backend
from freefall.live.agent import LiveAgent
from freefall.live.base import LiveEvent
from freefall.live.openai import usage_from
from freefall.live.qwen_webrtc import (
    QwenWebRTCBackend,
    QueuedAudioTrack,
    LatestVideoTrack,
)
from freefall.types import Frame


def _jpeg(width=320, height=180) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (20, 80, 120)).save(buf, "JPEG")
    return buf.getvalue()


def test_qwen_webrtc_make_backend_and_capabilities(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key")
    b = make_backend("qwen-webrtc:qwen3.8-omni-flash-realtime", cfgmod.Config())
    assert isinstance(b, QwenWebRTCBackend)
    assert b.name == "qwen-webrtc:qwen3.8-omni-flash-realtime"
    assert b.max_fps == 2.0 and b.audio_rate == 48000
    assert b.prefers_crops is False and b.continuous_video is True
    assert b.url == "https://cn-beijing.maas.qianwenaiapi.com/api/v1/webrtc/realtime"
    assert asyncio.run(b.close()) is None


def test_qwen_webrtc_session_update_is_pcm_with_tools():
    b = QwenWebRTCBackend(api_key="k", silence_ms=800)
    s = b.session_update("system", TOOLS)["session"]
    assert s["input_audio_format"] == "pcm" and s["output_audio_format"] == "pcm"
    assert s["modalities"] == ["text"]
    assert s["turn_detection"]["type"] == "server_vad"
    assert s["turn_detection"]["create_response"] is True
    assert s["turn_detection"]["interrupt_response"] is True
    assert s["turn_detection"]["silence_duration_ms"] == 800
    assert s["input_audio_transcription"] == {"model": "qwen3-asr-flash-realtime"}
    assert {t["name"] for t in s["tools"]} == {"act", "find", "check", "say", "task", "draw", "paint"}
    assert QwenWebRTCBackend(api_key="k", speak=True).session_update("s", [])["session"]["modalities"] == [
        "text",
        "audio",
    ]


def test_qwen_webrtc_event_semantics_include_video_tokens():
    b = QwenWebRTCBackend(api_key="k")
    call = {
        "type": "response.function_call_arguments.done",
        "call_id": "c1",
        "name": "say",
        "arguments": '{"text":"hi"}',
    }
    assert b._parse(call) == [LiveEvent("tool_call", call_id="c1", name="say", args={"text": "hi"})]
    assert b._parse({"type": "response.text.delta", "delta": "hi"}) == [LiveEvent("transcript_out", text="hi")]
    assert b._parse({"type": "response.output_audio_transcript.delta", "delta": "hi"}) == [
        LiveEvent("transcript_out", text="hi")
    ]
    assert b._parse({"type": "conversation.item.input_audio_transcription.completed", "transcript": "你好."}) == [
        LiveEvent("transcript_in", text="你好.", final=True)
    ]
    # The WebRTC model reports video input as video_tokens, not image_tokens.
    u = usage_from(
        {
            "input_tokens_details": {"text_tokens": 68, "audio_tokens": 35, "video_tokens": 1920},
            "output_tokens_details": {"text_tokens": 5},
        }
    )
    assert (u.in_text, u.in_audio, u.in_image, u.out_text) == (68, 35, 1920, 5)
    done = b._parse(
        {"type": "response.done", "response": {"status": "completed", "usage": {"input_tokens": 2023}}}
    )
    assert [ev.kind for ev in done] == ["usage", "turn_complete"]
    cancelled = b._parse({"type": "response.done", "response": {"status": "cancelled"}})
    assert [ev.kind for ev in cancelled] == ["interrupted", "turn_complete"]


def test_qwen_webrtc_internal_audio_event_passes_through_events():
    async def run():
        b = QwenWebRTCBackend(api_key="k")
        b._inbox.put_nowait(LiveEvent("audio_out", audio=b"abc"))
        b._inbox.put_nowait({"type": "response.text.delta", "delta": "hello"})
        b._inbox.put_nowait(None)
        got = [item async for item in b.events()]
        assert got == [LiveEvent("audio_out", audio=b"abc"), LiveEvent("transcript_out", text="hello")]

    asyncio.run(run())


def test_qwen_webrtc_queued_audio_track_resamples_pace_and_silence():
    async def run():
        track = QueuedAudioTrack()
        track.push(b"\x01\x00" * 960)  # 20 ms of 48 kHz mono PCM16
        frame = await track.recv()
        assert frame.sample_rate == 48000 and frame.samples == 960
        assert frame.to_ndarray().shape == (1, 960)
        assert frame.to_ndarray()[0, 0] == 1
        # With no producer the pacing still emits a zero-filled RTP frame.
        silent = await track.recv()
        assert silent.samples == 960 and not silent.to_ndarray().any()

        b = QwenWebRTCBackend(api_key="k")
        b._audio_track = QueuedAudioTrack()
        pcm24 = b"\x02\x00" * 480  # 20 ms at 24 kHz
        await b.send_audio(pcm24, 24000)
        assert b._audio_track._queue.qsize() == 1
        queued = b._audio_track._queue.get_nowait()
        assert len(queued) == 1920

    asyncio.run(run())


def test_qwen_webrtc_latest_video_track_repeats_at_two_fps():
    track = LatestVideoTrack(2.0)
    track.set_image(Image.new("RGB", (320, 180), (1, 2, 3)))
    frame1 = asyncio.run(track.recv())
    assert (frame1.width, frame1.height) == (320, 180)
    assert frame1.pts == 0 and frame1.time_base == __import__("fractions").Fraction(1, 90000)
    assert track.sent == 1

    b = QwenWebRTCBackend(api_key="k")
    b._video_track = track
    assert asyncio.run(b.send_frame(Frame(_jpeg(640, 360), 640, 360, 1.0)))
    assert b.frames_sent == 1
    assert track._image.size == (640, 360)


def test_qwen_webrtc_continuous_video_bypasses_idle_frame_gap():
    agent = LiveAgent.__new__(LiveAgent)
    agent.s = SimpleNamespace(clock=SimpleNamespace(now=lambda: 10.0))
    agent.backend = QwenWebRTCBackend(api_key="k")
    agent.idle_gap_s = 3.0
    agent.burst_s = 2.0
    agent.max_fps = 2.0  # irrelevant for the continuous transport branch
    assert agent.frame_gap() == 0.5
