"""Qwen Omni realtime backend (Alibaba Model Studio, qwen3.8-omni-flash-realtime).

Verified against the live DashScope API: audio transcription, streaming text,
function calls (`response.function_call_arguments.done`) and
`input_image_buffer.append` work with a real key. Select it in `freefall.toml`
with `live_provider = "qwen:..."` (the Windows launcher exposes it too).

The DashScope realtime endpoint follows the OpenAI Realtime event shape
(session.update, input_audio_buffer.append, response.*), with these
differences handled here:

- images go in with `input_image_buffer.append` (raw base64 JPEG, only after
  some audio has been appended), not as
  conversation items. `send_frame` holds the newest frame until the first
  microphone chunk of a connection has gone out;
- text deltas are `response.text.delta`, input transcription deltas put their
  text in `text`, and usage counts use the plural `input_tokens_details` /
  `output_tokens_details`;
- auth is `Authorization: Bearer $DASHSCOPE_API_KEY` against
  wss://dashscope-intl.aliyuncs.com/api-ws/v1/realtime (Singapore; use
  dashscope.aliyuncs.com for mainland China via `base_urls.dashscope`).

See the Live mode section of the README.
"""

from __future__ import annotations

import base64

from ..types import Frame
from .openai import OpenAIRealtimeBackend

DEFAULT_BASE_URL = "https://dashscope-intl.aliyuncs.com/api-ws/v1"


class QwenOmniBackend(OpenAIRealtimeBackend):
    max_fps = 1.0
    # The official DashScope guide recommends one image per second. Do not
    # inherit OpenAI's 2.5 fps post-action burst: that would send over the
    # recommendation. Changed frames may still go out at 1 fps immediately
    # after an action, then drop back to the idle cadence.
    burst_fps = 1.0
    audio_rate = 16_000
    prefers_crops = False
    vendor = "qwen"
    function_call_event = "response.function_call_arguments.done"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._audio_seen = False
        self._pending_frame: Frame | None = None

    def url(self) -> str:
        return self.base_url.replace("https://", "wss://", 1) + f"/realtime?model={self.model}"

    async def connect(self, system: str, tools) -> None:
        # Qwen rejects an image before the first audio append of a connection.
        # LiveAgent starts its frame and audio pumps together, so hold the
        # newest frame here until the first microphone chunk goes out.
        self._audio_seen = False
        self._pending_frame = None
        await super().connect(system, tools)

    def session_update(self, system: str, tools) -> dict:
        session = {
            "modalities": ["text", "audio"] if self.speak else ["text"],
            "instructions": system,
            "input_audio_format": "pcm16",
            "turn_detection": {"type": "server_vad", "silence_duration_ms": self.silence_ms},
            "input_audio_transcription": {"model": "qwen3-asr-flash-realtime"},
        }
        if tools:
            session["tools"] = [
                {"type": "function", "name": t.name, "description": t.description, "parameters": t.parameters}
                for t in tools
            ]
        return {"type": "session.update", "session": session}

    async def send_audio(self, pcm: bytes, rate: int) -> None:
        from .base import resample_pcm16

        await self._send(
            {"type": "input_audio_buffer.append", "audio": base64.b64encode(resample_pcm16(pcm, rate, 16000)).decode()}
        )
        if not self._audio_seen:
            self._audio_seen = True
            pending, self._pending_frame = self._pending_frame, None
            if pending is not None:
                await self._send({"type": "input_image_buffer.append", "image": pending.b64()})
                self.frames_sent += 1

    async def send_frame(self, frame: Frame, note: str = "") -> bool:
        if not self._audio_seen:
            self._pending_frame = frame
            return True
        await self._send({"type": "input_image_buffer.append", "image": frame.b64()})
        self.frames_sent += 1
        return True


def create(model: str, config, **kw) -> QwenOmniBackend:
    return QwenOmniBackend(
        model or "qwen3.8-omni-flash-realtime",
        api_key=config.api_key("dashscope"),
        base_url=config.base_url("dashscope") or DEFAULT_BASE_URL,
        **kw,
    )
