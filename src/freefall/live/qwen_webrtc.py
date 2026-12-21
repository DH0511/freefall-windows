"""Qwen Omni realtime over WebRTC: real RTP video + microphone audio.

The WebSocket backend in qwen.py sends still JPEGs through
``input_image_buffer.append``.  This backend instead sends a continuous video
track at 2 fps and continuous 48 kHz audio over a WebRTC peer connection.
Qwen sees every repeated video frame as part of the live stream, not as a
separate still image conversation item.

The SDP exchange was verified against the mainland Qwen realtime WebRTC
endpoint in December 2026.  Audio, video, transcripts, tool calls and token
usage all travel over the WebRTC session; the data channel is only used for
the JSON control/event messages.
"""

from __future__ import annotations

import asyncio
import base64
import json
import ssl
import time
import urllib.error
import urllib.request
from fractions import Fraction
from io import BytesIO
from typing import AsyncIterator, Sequence
from urllib.parse import urlencode

import av
import numpy as np
from aiortc import AudioStreamTrack, RTCPeerConnection, RTCSessionDescription, VideoStreamTrack
from aiortc.mediastreams import MediaStreamError
from PIL import Image, ImageDraw

from ..providers.base import ProviderError
from ..types import Frame, ToolSpec
from .base import LiveEvent, resample_pcm16
from .openai import usage_from

DEFAULT_WEBRTC_URL = "https://cn-beijing.maas.qianwenaiapi.com/api/v1/webrtc/realtime"
RTP_RATE = 48_000
RTP_CHUNK_SAMPLES = 960  # 20 ms at 48 kHz
RTP_CHUNK_BYTES = RTP_CHUNK_SAMPLES * 2


class QueuedAudioTrack(AudioStreamTrack):
    """A 20 ms PCM16 audio track fed by the LiveAgent microphone pump."""

    kind = "audio"

    def __init__(self) -> None:
        super().__init__()
        self._queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=500)
        self._buf = bytearray()
        self.pts = 0
        self._next_t: float | None = None
        self.chunks = 0

    def push(self, pcm48: bytes) -> None:
        """Queue 48 kHz mono PCM16. Keep the freshest audio if the consumer stalls."""
        if not pcm48:
            return
        try:
            self._queue.put_nowait(pcm48)
        except asyncio.QueueFull:
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            self._queue.put_nowait(pcm48)

    async def recv(self) -> av.AudioFrame:
        if self.readyState != "live":
            raise MediaStreamError
        now = time.monotonic()
        if self._next_t is None:
            self._next_t = now
        wait = self._next_t - now
        if wait > 0:
            await asyncio.sleep(wait)
        self._next_t += RTP_CHUNK_SAMPLES / RTP_RATE
        if self._next_t < time.monotonic() - 1.0:
            self._next_t = time.monotonic()

        # The 20 ms pacing usually gives us enough audio. If the producer is a
        # little late, wait one packet time; on silence/startup, pad with zeroes.
        if len(self._buf) < RTP_CHUNK_BYTES:
            try:
                self._buf.extend(self._queue.get_nowait())
            except asyncio.QueueEmpty:
                try:
                    async with asyncio.timeout(0.02):
                        self._buf.extend(await self._queue.get())
                except TimeoutError:
                    pass
        while len(self._buf) < RTP_CHUNK_BYTES:
            try:
                self._buf.extend(self._queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        if len(self._buf) < RTP_CHUNK_BYTES:
            self._buf.extend(b"\0" * (RTP_CHUNK_BYTES - len(self._buf)))
        data = bytes(self._buf[:RTP_CHUNK_BYTES])
        del self._buf[:RTP_CHUNK_BYTES]

        array = np.frombuffer(data, dtype="<i2").reshape(1, RTP_CHUNK_SAMPLES)
        frame = av.AudioFrame.from_ndarray(array, format="s16", layout="mono")
        frame.sample_rate = RTP_RATE
        frame.pts = self.pts
        frame.time_base = Fraction(1, RTP_RATE)
        self.pts += RTP_CHUNK_SAMPLES
        self.chunks += 1
        return frame


class LatestVideoTrack(VideoStreamTrack):
    """A 2 fps RTP video track that keeps repeating the newest screen frame."""

    kind = "video"

    def __init__(self, fps: float = 2.0) -> None:
        super().__init__()
        self.fps = max(0.5, float(fps))
        self._image: Image.Image = Image.new("RGB", (960, 540), "#101722")
        draw = ImageDraw.Draw(self._image)
        draw.text((24, 24), "Freefall live video", fill="#8ea0b7")
        self._pts = 0
        self._next_t: float | None = None
        self.sent = 0

    def set_image(self, image: Image.Image) -> None:
        self._image = image

    async def recv(self) -> av.VideoFrame:
        if self.readyState != "live":
            raise MediaStreamError
        now = time.monotonic()
        if self._next_t is None:
            self._next_t = now
        wait = self._next_t - now
        if wait > 0:
            await asyncio.sleep(wait)
        self._next_t += 1.0 / self.fps
        if self._next_t < time.monotonic() - 1.0:
            self._next_t = time.monotonic()
        frame = av.VideoFrame.from_image(self._image)
        frame.pts = self._pts
        frame.time_base = Fraction(1, 90_000)
        self._pts += round(90_000 / self.fps)
        self.sent += 1
        return frame


def _error_text(ev: dict) -> str:
    err = ev.get("error") or {}
    return str(err.get("message") or err.get("code") or "error")


class QwenWebRTCBackend:
    """LiveBackend for the Qwen Omni realtime WebRTC transport."""

    max_fps = 2.0
    burst_fps = 2.0
    audio_rate = RTP_RATE
    prefers_crops = False
    continuous_video = True
    vendor = "qwen-webrtc"
    function_call_event = "response.function_call_arguments.done"

    def __init__(
        self,
        model: str = "qwen3.8-omni-flash-realtime",
        *,
        api_key: str | None,
        url: str = DEFAULT_WEBRTC_URL,
        silence_ms: int = 800,
        speak: bool = False,
        transcribe: str | None = "qwen3-asr-flash-realtime",
    ) -> None:
        if not api_key:
            raise ProviderError(f"no {self.vendor} API key")
        self.model = model
        self.name = f"{self.vendor}:{model}"
        self._key = api_key
        self.url = url.rstrip("/")
        self.silence_ms = silence_ms
        self.speak = speak
        self.transcribe = transcribe
        self.frames_sent = 0
        self._pc: RTCPeerConnection | None = None
        self._channel = None
        self._audio_tx = None
        self._video_tx = None
        self._audio_track: QueuedAudioTrack | None = None
        self._video_track: LatestVideoTrack | None = None
        self._remote_tracks: list = []
        self._remote_tasks: list[asyncio.Task] = []
        self._inbox: asyncio.Queue = asyncio.Queue()
        self._closing = False
        self._connected = False
        self.reconnects = 0

    def _endpoint(self) -> str:
        return f"{self.url}?{urlencode({'model': self.model})}"

    def session_update(self, system: str, tools: Sequence[ToolSpec]) -> dict:
        session: dict = {
            "modalities": ["text", "audio"] if self.speak else ["text"],
            "instructions": system,
            "input_audio_format": "pcm",
            "output_audio_format": "pcm",
            "turn_detection": {
                "type": "server_vad",
                "silence_duration_ms": self.silence_ms,
                "create_response": True,
                "interrupt_response": True,
            },
        }
        if self.transcribe:
            session["input_audio_transcription"] = {"model": self.transcribe}
        if tools:
            session["tools"] = [
                {"type": "function", "name": t.name, "description": t.description, "parameters": t.parameters}
                for t in tools
            ]
        return {"type": "session.update", "session": session}

    def _post_sdp(self, sdp: str) -> tuple[int, str]:
        request = urllib.request.Request(
            self._endpoint(),
            data=sdp.encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/sdp", "Authorization": f"Bearer {self._key}"},
        )
        # Explicitly bypass proxies (aiortc gathers local/STUN candidates
        # directly; the SDP HTTP request should do the same).
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ssl.create_default_context())
        )
        try:
            with opener.open(request, timeout=30) as response:
                return response.status, response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")
        except Exception as exc:
            raise ProviderError(f"Qwen WebRTC SDP request failed: {type(exc).__name__}: {exc}") from exc

    def _send_json(self, payload: dict) -> None:
        channel = self._channel
        if channel is None or getattr(channel, "readyState", "") != "open":
            raise ProviderError("Qwen WebRTC data channel is not open")
        channel.send(json.dumps(payload, ensure_ascii=False))

    def _put_raw(self, raw) -> None:
        try:
            ev = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        except Exception:
            return
        if isinstance(ev, dict):
            self._inbox.put_nowait(ev)

    async def connect(self, system: str, tools: Sequence[ToolSpec]) -> None:
        if self._pc is not None:
            await self.close()
        self._closing = False
        self._inbox = asyncio.Queue()
        self._remote_tracks = []
        self._remote_tasks = []
        self._channel = None
        self._audio_track = QueuedAudioTrack()
        self._video_track = LatestVideoTrack(self.max_fps)
        pc = self._pc = RTCPeerConnection()

        @pc.on("datachannel")
        def on_datachannel(channel) -> None:
            self._channel = channel
            channel.on("message", self._put_raw)
            channel.on("close", lambda: self._inbox.put_nowait({"type": "__transport__", "text": "data channel closed"}))

        @pc.on("connectionstatechange")
        def on_connectionstatechange() -> None:
            if pc.connectionState in ("failed", "closed") and not self._closing:
                self._inbox.put_nowait({"type": "__transport__", "text": f"connection {pc.connectionState}"})

        @pc.on("track")
        def on_track(track) -> None:
            self._remote_tracks.append(track)

        pc.createDataChannel("oai-events")  # the server answers with its `txt` event channel
        self._audio_tx = pc.addTransceiver("audio", direction="sendrecv")
        self._video_tx = pc.addTransceiver("video", direction="sendonly")
        try:
            await pc.setLocalDescription(await pc.createOffer())
            for _ in range(150):
                if pc.iceGatheringState == "complete":
                    break
                await asyncio.sleep(0.1)
            status, answer = await asyncio.to_thread(self._post_sdp, pc.localDescription.sdp)
            if status != 200:
                raise ProviderError(f"Qwen WebRTC SDP failed (HTTP {status}): {answer[:300]}")
            await pc.setRemoteDescription(RTCSessionDescription(sdp=answer, type="answer"))

            loop = asyncio.get_running_loop()
            deadline = loop.time() + 20.0
            sent_update = False
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise ProviderError("Qwen WebRTC session timed out waiting for session.created/updated")
                try:
                    async with asyncio.timeout(remaining):
                        ev = await self._inbox.get()
                except TimeoutError:
                    raise ProviderError("Qwen WebRTC session timed out waiting for session.created/updated") from None
                kind = ev.get("type", "") if isinstance(ev, dict) else ""
                if kind == "session.created" and not sent_update:
                    self._send_json(self.session_update(system, tools))
                    sent_update = True
                elif kind == "session.updated":
                    break
                elif kind == "error":
                    raise ProviderError(f"Qwen WebRTC session error: {_error_text(ev)}")

            # The docs require tracks to be attached only after session.updated.
            self._audio_tx.sender.replaceTrack(self._audio_track)
            self._video_tx.sender.replaceTrack(self._video_track)
            for track in self._remote_tracks:
                self._remote_tasks.append(asyncio.create_task(self._read_remote(track)))
            self._connected = True
        except BaseException:
            await self.close()
            raise

    async def _read_remote(self, track) -> None:
        try:
            while True:
                frame = await track.recv()
                if track.kind == "audio" and self.speak:
                    audio = frame.to_ndarray()
                    if audio.ndim > 1:
                        audio = audio[0]
                    pcm = audio.astype("<i2", copy=False).tobytes()
                    rate = int(getattr(frame, "sample_rate", 48000) or 48000)
                    self._inbox.put_nowait(LiveEvent("audio_out", audio=resample_pcm16(pcm, rate, 24000)))
        except asyncio.CancelledError:
            raise
        except MediaStreamError:
            return
        except Exception:
            return

    async def send_audio(self, pcm: bytes, rate: int) -> None:
        if self._audio_track is None:
            return
        self._audio_track.push(resample_pcm16(pcm, rate, RTP_RATE))

    async def send_frame(self, frame: Frame, note: str = "") -> bool:
        if self._video_track is None:
            return False
        try:
            with Image.open(BytesIO(frame.jpeg)) as image:
                rgb = image.convert("RGB")
                self._video_track.set_image(rgb.copy())
        except Exception:
            return False
        self.frames_sent += 1
        return True

    async def send_text(self, text: str) -> None:
        self._send_json(
            {
                "type": "conversation.item.create",
                "item": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]},
            }
        )
        self._send_json({"type": "response.create"})

    async def send_tool_result(self, call_id: str, name: str, result: dict) -> None:
        self._send_json(
            {
                "type": "conversation.item.create",
                "item": {"type": "function_call_output", "call_id": call_id, "output": json.dumps(result)},
            }
        )
        self._send_json({"type": "response.create"})

    def _parse(self, ev: dict) -> list[LiveEvent]:
        kind = ev.get("type", "")
        if kind in (
            "response.output_text.delta",
            "response.output_audio_transcript.delta",
            "response.audio_transcript.delta",
            "response.text.delta",
        ):
            return [LiveEvent("transcript_out", text=ev.get("delta", ""))]
        if kind in ("response.output_audio.delta", "response.audio.delta"):
            try:
                return [LiveEvent("audio_out", audio=base64.b64decode(ev.get("delta", "")))]
            except Exception:
                return []
        if kind == "conversation.item.input_audio_transcription.delta":
            return [LiveEvent("transcript_in", text=ev.get("delta") or ev.get("text", ""))]
        if kind == "conversation.item.input_audio_transcription.completed":
            return [LiveEvent("transcript_in", text=ev.get("transcript", ""), final=True)]
        if kind == "input_audio_buffer.speech_started":
            return [LiveEvent("activity", active=True)]
        if kind == "input_audio_buffer.speech_stopped":
            return [LiveEvent("activity", active=False)]
        if kind == self.function_call_event:
            try:
                args = json.loads(ev.get("arguments") or "{}")
            except ValueError:
                args = {"_raw": ev.get("arguments")}
            return [LiveEvent("tool_call", call_id=ev.get("call_id", ""), name=ev.get("name", ""), args=args)]
        if kind == "response.done":
            response = ev.get("response") or {}
            out: list[LiveEvent] = []
            if response.get("status") == "cancelled":
                out.append(LiveEvent("interrupted"))
            if response.get("usage"):
                out.append(LiveEvent("usage", usage=usage_from(response["usage"])))
            out.append(LiveEvent("turn_complete"))
            return out
        if kind == "error":
            return [LiveEvent("error", text=_error_text(ev))]
        return []

    async def events(self) -> AsyncIterator[LiveEvent]:
        while True:
            ev = await self._inbox.get()
            if ev is None:
                return
            if isinstance(ev, LiveEvent):
                yield ev
                continue
            kind = ev.get("type", "")
            if kind == "__transport__":
                yield LiveEvent("error", text=ev.get("text", "transport closed"))
                yield LiveEvent("closed")
                return
            for item in self._parse(ev):
                yield item

    async def close(self) -> None:
        self._closing = True
        pc, self._pc = self._pc, None
        self._connected = False
        for task in self._remote_tasks:
            if not task.done():
                task.cancel()
        if self._remote_tasks:
            await asyncio.gather(*self._remote_tasks, return_exceptions=True)
        self._remote_tasks = []
        for track in (self._audio_track, self._video_track, *self._remote_tracks):
            try:
                track.stop()
            except Exception:
                pass
        self._remote_tracks = []
        if pc is not None:
            await pc.close()
        self._audio_tx = None
        self._video_tx = None
        self._channel = None
        if self._inbox is not None:
            self._inbox.put_nowait(None)


def create(model: str, config, **kw) -> QwenWebRTCBackend:
    return QwenWebRTCBackend(
        model or "qwen3.8-omni-flash-realtime",
        api_key=config.api_key("dashscope"),
        url=config.base_url("qwen-webrtc") or DEFAULT_WEBRTC_URL,
        **kw,
    )
