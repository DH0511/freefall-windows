"""The always-on live session: one realtime model hears the user and watches
the screen; its function calls become Freefall line commands.

    mic PCM ──────────────┐
    screen frames (≤fps) ─┼─> LiveBackend (Gemini Live / OpenAI Realtime / Qwen)
                          │         │ tool calls          │ transcripts, audio
                          │         v                     v
                          │   act / find / check / say / task   -> client bubble, speaker
                          │     │      │      │            └─ delegate -> planner loop
                          │     │      │      └─ Decider (Decisions API)
                          │     │      └─ Resolver: AX tree -> grounding model
                          │     └─ Session.live_act -> safety gate -> computer.commands
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import sys
import time
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any

from PIL import Image, ImageChops

from .. import draw
from ..audio.utterance import is_stop
from ..commands import POINTER, VERB_ALIASES, Command, Rejected, element_name, element_role, parse_line, quote
from ..decide.base import Question
from ..elements import ACTIONABLE
from ..types import Frame, ToolSpec
from ..brain.prompt import custom_instructions_note
from ..capture.som import annotate_frame_with_som
from .base import PER_MINUTE, LiveBackend, LiveEvent, Usage
from .resolve import Found, Resolver
from .voice_confirm import voice_confirmation

LIVE_PROMPT = f"""You are Freefall, a voice and screen assistant on the user's {"Windows PC" if sys.platform == "win32" else "Mac"}. You hear the user live and see their screen as a video (about one frame per second; the newest frame is the current screen).

Act with tools as soon as the request is clear, even mid-sentence; harmless steps need no permission. Keep spoken replies to a few words and never read out coordinates.

Tools:
- act(lines): run Freefall command lines in order, one per item:
    click @"target"    double @"target"    move @"target"    scroll @"target" 0 5    press #7
    type "text"        press enter         press {"ctrl" if sys.platform == "win32" else "cmd"}+a       wait 300{'''
    open "Name or URL" (Windows native open: open "计算器", open "记事本", open "下载", open "https://example.com"; always prefer open "..." instead of pressing win+r or Start search)''' if sys.platform == "win32" else ""}
  @"target" is a short description of a visible element ("search field", "Search button", "second result"); Freefall locates it. A ref from find (@t1) also works. The new screenshot has numbered #N badges on controls; use `press #N` (or `type #N "text"`) to act on that exact control directly. Never write pixel coordinates.
  To fill a field: click @"the field", then type "text", then press enter if it should submit.
- find(target): check whether an element exists and where; returns a ref like t1.
- check(question): yes/no question about the current screen, answered by a fast verifier. Use it to confirm an outcome instead of guessing.
- say(text): show a short message on screen (for things the user must read).
- draw(lines): draw on the user's screen to show where, never acting, one line per item:
    circle @"target" 30    step 1 @"target" "Type here"    label @"target" "This one"    arrow 40 40 @"target"
    answer "a written answer with details"    clear
  @"target" becomes the target's centre. Drawings fade after a few seconds; Esc clears them.
- paint(points): pick up the real mouse in a drawing app and draw one freehand stroke. `points` is 2-80 [x,y] pairs on the 0-1000 screen grid (0,0 top-left, 1000,1000 bottom-right), in drawing order. It moves to the first point, holds the left button, follows the path, and releases. Pick the pen/brush/colour first with act. Call it again for another stroke. `draw` only shows an instructional overlay; it puts no ink on a canvas.
- task(op, text): op "delegate" hands long or multi-app jobs to the planner (it works while you keep talking; you get a note when it ends), "add" notes a task for later, "status" lists tasks, "stop" stops the delegated job.

Routing rule:
- Single visible step (pressing a visible #N control, typing into a visible #N field, or opening one app/URL with `open "..."`): run it immediately with `act` (`press #N`, `type #N "text"`, `open "..."`).
- Multi-step jobs (2 or more steps across changing screens, menus, dialogs, or apps): prefer `task(op="delegate", text="...")` so the background planner runs with full verification and reflex zoom recovery while you keep talking.
- When `act` or `find` cannot locate a target and returns `visible controls: #3 button "..."`, pick the matching `#N` (`press #3` or `type #5 "..."`) instead of repeating the missed description.

If a tool fails, fix it or tell the user in a few words. If the user corrects you, follow the correction. Spelled letters ("J E V") mean that exact word."""

ACT_LINE_LIMIT = 12
PAINT_MAX_POINTS = 80
OUT_RATE = 24_000  # the agent's voice, PCM16 mono, to the client
# Agent voice counts as still playing this long after its estimated end:
# the client starts playing a little after the audio arrives here.
PLAYBACK_SLACK_S = 1.0
NOT_PLAYING = float("-inf")
BARGED_IN = "stopped: the user started talking over you"
HEARD_STOP = "refused: the user said stop; nothing runs until they ask again"

TOOLS = [
    ToolSpec(
        "act",
        (
            'Run Freefall command lines in order (open "app/folder/URL", click @"target", type "text", press KEY, scroll, wait). Use @"description" or a find ref instead of coordinates.'
            if sys.platform == "win32"
            else 'Run Freefall command lines in order (click @"target", type "text", press KEY, scroll, wait). Use @"description" or a find ref instead of coordinates.'
        ),
        {
            "type": "object",
            "properties": {
                "lines": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": f"One command per item, at most {ACT_LINE_LIMIT} per call.",
                }
            },
            "required": ["lines"],
        },
    ),
    ToolSpec(
        "find",
        "Locate a visible UI element by description. Returns a ref (t1, t2...) for act, or found=false.",
        {"type": "object", "properties": {"target": {"type": "string"}}, "required": ["target"]},
    ),
    ToolSpec(
        "check",
        "Ask a fast verifier a yes/no question about the current screen, e.g. 'Does the result list show Jev?'.",
        {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]},
    ),
    ToolSpec(
        "say",
        "Show a short message to the user on screen.",
        {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
    ),
    ToolSpec(
        "draw",
        'Draw on the user\'s screen to show where (circle, arrow, step badge, label, answer card, clear). Never acts. Use @"description" for a place.',
        {
            "type": "object",
            "properties": {
                "lines": {"type": "array", "items": {"type": "string"}, "description": "One draw line per item."}
            },
            "required": ["lines"],
        },
    ),
    ToolSpec(
        "paint",
        "Draw one real freehand stroke in a drawing app by moving the mouse with the left button held. "
        "Pass 2-80 [x,y] points on the 0-1000 screen grid, in order. Select the brush first with act.",
        {
            "type": "object",
            "properties": {
                "points": {
                    "type": "array",
                    "items": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
                    "minItems": 2,
                    "maxItems": PAINT_MAX_POINTS,
                    "description": "An ordered freehand path on the 0-1000 grid over the newest screen frame.",
                }
            },
            "required": ["points"],
        },
    ),
    ToolSpec(
        "task",
        "Task list and delegation. op: delegate (planner runs a long job in the background), add, status, stop.",
        {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["delegate", "add", "status", "stop"]},
                "text": {"type": "string"},
            },
            "required": ["op"],
        },
    ),
]

_VERB = re.compile(r"^\s*(?:[-*•>]+\s*|\d+[.)]\s+|`+)?([A-Za-z_]+)\b")
REF = re.compile(r'(?:(?<=^)|(?<=[\s(,]))@(?:"([^"]+)"|\'([^\']+)\'|(t\d+)\b)')
# Lines whose @"target" / @tN become coordinates: pointer actions, and
# Guide's `point` (it shows a place, never acts), whose target is only the
# word right after it: `point "instruction"` is text and stays verbatim.
REF_VERBS = POINTER | {"point"}
RAW_TOLERANCE_PX = 16


@dataclass
class LiveMetrics:
    started_t: float = 0.0
    frames_sent: int = 0
    frames_skipped: int = 0
    crops_sent: int = 0
    frame_ages_ms: list[float] = field(default_factory=list)
    after_act_frame_ms: list[float] = field(default_factory=list)
    speech_end_to_reply_ms: list[float] = field(default_factory=list)
    speech_end_to_action_ms: list[float] = field(default_factory=list)
    audio_s: float = 0.0
    tool_calls: list[dict] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    decisions: int = 0
    decision_tokens: int = 0
    interrupts: int = 0
    errors: list[str] = field(default_factory=list)
    speech_events: list[tuple[float, bool]] = field(default_factory=list)


def latency_stats(values: list[float]) -> dict[str, float | int]:
    """Small JSON-safe latency summary: sample count, median, p95 and max (ms)."""
    if not values:
        return {"n": 0}
    ordered = sorted(values)
    return {
        "n": len(ordered),
        "p50_ms": round(ordered[len(ordered) // 2], 1),
        "p95_ms": round(ordered[max(0, (95 * len(ordered) + 99) // 100 - 1)], 1),
        "max_ms": round(ordered[-1], 1),
    }


def voiced(pcm: bytes, threshold: float = 0.01) -> bool:
    """Cheap energy check on PCM16LE (RMS over full scale)."""
    import array
    import math

    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2][:4800])  # first 100 ms is plenty
    if not a:
        return False
    return math.sqrt(sum(x * x for x in a[::4]) / len(a[::4])) / 32768 > threshold


def diff_box(
    prev: Image.Image | None, cur: Image.Image, threshold: int = 24
) -> tuple[float, tuple[int, int, int, int] | None]:
    """(changed fraction 0..1, bounding box in `cur` pixels) between frames."""
    if prev is None or prev.size != cur.size:
        return 1.0, (0, 0, cur.width, cur.height)
    w = 160
    h = max(1, round(cur.height * w / cur.width))
    a = prev.convert("L").resize((w, h))
    b = cur.convert("L").resize((w, h))
    d = ImageChops.difference(a, b).point(lambda v: 255 if v > threshold else 0)
    box = d.getbbox()
    if box is None:
        return 0.0, None
    sx, sy = cur.width / w, cur.height / h
    full = (int(box[0] * sx), int(box[1] * sy), int(box[2] * sx) + 1, int(box[3] * sy) + 1)
    frac = (box[2] - box[0]) * (box[3] - box[1]) / (w * h)
    return frac, full


QUEUED_AFTER_DENY = "skipped: an earlier action was denied, so this one did not run"

# Outcome words that mean the line did not run. They also appear inside text
# the user asked to type, so only the outcome is inspected, never the command.
_ACT_FAIL = ("denied", "error", "skipped", "busy", "refused")


def _escaped(text: str, i: int) -> bool:
    """Whether the quote at text[i] is escaped: an odd run of backslashes
    before it. quote() writes a name ending in a backslash as two backslashes
    and then the closing quote, which is not escaped."""
    n = 0
    while i - n - 1 >= 0 and text[i - n - 1] == "\\":
        n += 1
    return n % 2 == 1


def _trailing_group(text: str) -> str | None:
    """The text inside the last balanced parenthesis group at the end of
    `text`, or None. Parentheses inside double-quoted text (element names,
    typed text; inner quotes are backslash-escaped) do not count."""
    if not text.endswith(")"):
        return None
    depth, quoted = 0, False
    for i in range(len(text) - 1, -1, -1):
        c = text[i]
        if c == '"' and not _escaped(text, i):
            quoted = not quoted
        elif quoted:
            continue
        elif c == ")":
            depth += 1
        elif c == "(":
            depth -= 1
            if depth == 0:
                return text[i + 1 : -1]
    return None


def act_denied(status: str) -> bool:
    """True when one `act` or `draw` result says the safety gate or the user
    denied that line: a bare `denied: ...` or the brain's trailing
    `(denied: ...)` group."""
    text = (status or "").strip()
    if text.startswith("denied"):
        return True
    return (_trailing_group(text) or "").startswith("denied")


def act_failed(status: str) -> bool:
    """True when one `act` result says that line did not run.

    A result is either a bare outcome (`busy: ...`, `denied: ...`) or a command
    plus the outcome the brain appends (`type "busy" (ok)`,
    `click 1 2 (denied: risk 1.00 (not confirmed))`).
    """
    text = (status or "").strip()
    if not text or text == "no result":
        return True
    # Only the brain's own trailing group counts: a reason can quote an
    # element name such as button "Send (ok)", which must never read as ok.
    outcome = _trailing_group(text)
    if outcome is None or not outcome.startswith((*_ACT_FAIL, "ok", "pointer ")):
        # No outcome group the brain wrote (bare "busy: ...", or a status
        # that cannot be read): fail closed, so it never lets a batch go on.
        return not text.endswith("(ok)")
    if outcome.startswith("ok"):
        return False
    if outcome.startswith("pointer "):
        kind = outcome.split()[1].rstrip(",") if len(outcome.split()) > 1 else ""
        return kind not in {"done", "pressed"}
    return outcome.startswith(_ACT_FAIL)


def paint_points(points: Any, width: int, height: int) -> tuple[list[tuple[int, int]], str | None]:
    """Validate a model-drawn 0-1000 path and convert it to screenshot pixels."""
    if not isinstance(points, (list, tuple)):
        return [], "points must be a list of [x, y] pairs"
    if not 2 <= len(points) <= PAINT_MAX_POINTS:
        return [], f"paint needs 2 to {PAINT_MAX_POINTS} [x,y] points (got {len(points)})"
    path: list[tuple[int, int]] = []
    for i, point in enumerate(points):
        if isinstance(point, dict):
            x, y = point.get("x"), point.get("y")
        elif isinstance(point, (list, tuple)) and len(point) == 2:
            x, y = point
        else:
            return [], f"point {i} must be an [x, y] pair"
        if isinstance(x, bool) or isinstance(y, bool):
            return [], f"point {i} must use numbers"
        try:
            x, y = float(x), float(y)
        except (TypeError, ValueError):
            return [], f"point {i} must use numbers"
        if not (math.isfinite(x) and math.isfinite(y)) or not (0 <= x <= 1000 and 0 <= y <= 1000):
            return [], f"point {i} is outside the 0-1000 screen grid"
        xy = (round(x * max(0, width - 1) / 1000), round(y * max(0, height - 1) / 1000))
        if not path or xy != path[-1]:
            path.append(xy)
    if len(path) < 2:
        return [], "points collapse to one location; give at least two distinct points"
    return path, None


class LiveAgent:
    def __init__(
        self,
        session,
        backend: LiveBackend,
        resolver: Resolver,
        decider,
        *,
        crop_below: float = 0.3,
        keepalive_s: float = 60.0,
        idle_gap_s: float = 3.0,
        busy_hold_s: float = 4.0,
        burst_s: float = 2.0,
        speak: bool = False,
        custom_instructions: str = "",
    ):
        self.s = session
        self.backend = backend
        self.resolver = resolver
        self.decider = decider
        self.crop_below = crop_below
        self.keepalive_s = keepalive_s
        # Frame pacing (LiveKit-style): the backend's max fps while the user
        # speaks or the agent acts, one frame per `idle_gap_s` otherwise.
        self.idle_gap_s = idle_gap_s
        self.busy_hold_s = busy_hold_s
        # For `burst_s` after an act line ran, changed frames go out at the
        # backend's `burst_fps` (public #71): the next step usually depends
        # on what the action just changed on screen.
        self.burst_s = burst_s
        # Spoken replies are opt-in: the model's voice goes to the client only
        # when it asked for it (live.start speak: true); transcripts always do.
        self.speak = speak
        self.system_prompt = LIVE_PROMPT + custom_instructions_note(custom_instructions)
        self.last_voice_t = -1e9
        self.last_tool_t = -1e9
        self.trace: list[dict[str, Any]] = []
        self.metrics = LiveMetrics()
        self.refs: dict[str, Found] = {}
        self._som_table = None
        self.tasks: set[asyncio.Task] = set()
        self._tool_tasks: dict[str, asyncio.Task] = {}
        self._cancelled_calls: set[str] = set()
        # Answers to finished calls by id (the newest 64): a call the
        # server delivers again, after a reconnect, gets its answer again
        # and never runs a second time.
        self._answered: dict[str, dict] = {}
        self.repeated_calls = 0
        self.loops: list[asyncio.Task] = []
        self.audio_q: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=500)
        self.act_lock = asyncio.Lock()
        # Bumped when an act or draw line is denied. A call queued behind the
        # denied one (waiting on act_lock) sees it change and does not run.
        self.denials = 0
        self.last_act_t: float | None = None
        # Freshness/latency evidence for the local live.summary record. These
        # are measured locally, never sent to the model.
        # Set when an actually changed frame captured after the last action
        # has been sent. tool_act waits briefly for this so the next model
        # turn gets to see what its action changed, not only the pre-action
        # screen it planned from.
        self._after_act_frame = asyncio.Event()
        self._speech_active = False
        self._speech_end_t: float | None = None
        self._awaiting_reply_after_speech = False
        self._awaiting_action_after_speech = False
        self.agent_text = ""
        self.user_text = ""
        self.closed = False
        # Full-duplex models (gemini-live-duplex-1) send no `interrupted` and
        # cancel no tool calls: the agent does both when the user talks.
        self.duplex = getattr(backend, "full_duplex", False) is True
        self.playing_until = NOT_PLAYING  # session clock: estimated end of the voice sent
        self._barged: set[str] = set()  # call ids cancelled by a barge-in
        # Set by a spoken "stop" until the user speaks again: the agent's
        # voice is dropped and its tool calls (duplex ones come late) refused.
        self.heard_stop = False

    # ---------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        await self.backend.connect(self.system_prompt, TOOLS)
        self.metrics.started_t = self.s.clock.now()
        self.loops = [
            asyncio.create_task(self._events()),
            asyncio.create_task(self._frames()),
            asyncio.create_task(self._audio()),
        ]

    async def close(self) -> None:
        self.closed = True
        self.cancel_tools()
        # A provider disconnect initiates shutdown from the event loop task itself.
        others = [t for t in self.loops if t is not asyncio.current_task()]
        for t in others:
            t.cancel()
        await asyncio.gather(*others, return_exceptions=True)
        await self.backend.close()

    def cancel_tools(self) -> list[asyncio.Task]:
        """Cancel the running tool calls and return them, so a caller can wait
        until they have let go of the session. The calling task is left
        alone: `task stop` is itself a tool and has to finish Session.stop
        and send its reply."""
        caller = asyncio.current_task()
        cancelled = [t for t in list(self.tasks) if t is not caller and not t.done()]
        for t in cancelled:
            t.cancel()
        return cancelled

    def feed_audio(self, pcm: bytes) -> None:
        """Client mic PCM16 24 kHz. Never blocks the receive loop."""
        try:
            self.audio_q.put_nowait(pcm)
        except asyncio.QueueFull:
            pass

    def awaiting_tools(self) -> bool:
        """True while a provider-requested tool is still running.

        A provider may send a little text such as "Okay, pressing Win+R"
        before the tool call.  `turn_complete` for that response is not the
        end of the task; the one-shot file client must wait for the response
        after the tool result rather than closing the session on the preamble.
        """
        return any(not t.done() for t in self._tool_tasks.values())

    # ------------------------------------------------------------------- pumps
    async def _audio(self) -> None:
        while True:
            pcm = await self.audio_q.get()
            if pcm is None:
                return
            self.metrics.audio_s += len(pcm) / 2 / 24000
            if voiced(pcm):
                self.last_voice_t = self.s.clock.now()
            await self.backend.send_audio(pcm, 24000)

    def frame_gap(self) -> float:
        """Seconds between frames right now (see __init__)."""
        now = self.s.clock.now()
        fast = 1.0 / max(0.05, self.backend.max_fps)
        # A real WebRTC video track is a continuous stream: keep feeding it
        # fresh changed screen frames at the transport rate even while idle.
        # Explaining frames for token-billed image backends can stay sparse.
        if getattr(self.backend, "continuous_video", False):
            return fast
        if self.last_act_t is not None and now - self.last_act_t < self.burst_s:
            burst = getattr(self.backend, "burst_fps", self.backend.max_fps)
            return min(fast, 1.0 / max(0.05, burst))
        busy = now - self.last_voice_t < 1.0 or now - self.last_tool_t < self.busy_hold_s or bool(self.tasks)
        return fast if busy else max(fast, self.idle_gap_s)

    async def _wait_for_after_act_frame(self, timeout: float) -> bool:
        """Wait for one changed frame captured after the last action.

        This is bounded and only waits when the frame pump is running. On a
        static screen or a slow server rate limit the tool call still returns
        after the timeout; the model can then call `check` or act again.
        """
        mark = getattr(self, "_after_act_frame", None)
        if mark is None:
            return False
        try:
            async with asyncio.timeout(timeout):
                await mark.wait()
            return True
        except TimeoutError:
            return False

    def frame_held(self, f: Frame) -> bool:
        """True while the client holds frames, or for a frame from before the
        hold cleared (Session.frame_hold): such a frame is never sent, at any
        rate. Without a session hold check, nothing counts as held."""
        hold = getattr(self.s, "frame_hold", None)
        return hold is not None and hold(f) is not None

    async def _frames(self) -> None:
        """Change-gated frames at <= the backend's fps (paced by activity);
        crops of small changes for backends that bill each image separately."""
        ring = self.s.ring
        last_seq, last_sent, prev = 0, -1e9, None
        while True:
            f = await ring.wait_for(lambda f, after=last_seq: f.seq > after, timeout=5)
            if f is None:
                f = ring.newest()
                idle = getattr(self.backend, "idle_s", 0.0)
                # While the client holds frames the newest one may be stale:
                # never resend it as if it were the screen now.
                held = getattr(self.s, "frames_held", None) is not None or (f is not None and self.frame_held(f))
                if f is not None and prev is not None and idle > self.keepalive_s and not held:
                    await self.backend.send_frame(f)  # keeps the 120 s idle timer away
                continue
            # Wait out the gap, but wake early when the user starts talking.
            while (wait := self.frame_gap() - (time.monotonic() - last_sent)) > 0:
                await asyncio.sleep(min(wait, 0.1))
            f = ring.newest()
            last_seq = f.seq
            if self.frame_held(f):
                self.metrics.frames_skipped += 1
                continue
            try:
                with Image.open(BytesIO(f.jpeg)) as im:
                    img = im.convert("RGB")
            except Exception:
                continue
            frac, box = diff_box(prev, img)
            if box is None:
                self.metrics.frames_skipped += 1
                continue
            send, note = f, ""
            if self.backend.prefers_crops and prev is not None and frac < self.crop_below:
                send, note = self._crop(f, img, box)
                self.metrics.crops_sent += 1
            if not note:
                # Numbered controls on every Live frame: `press #7` is one
                # element lookup rather than a fresh grounding model call.
                elements = getattr(self.s, "elements", None)
                if elements is not None:
                    try:
                        table = await elements.wait_for(
                            f.seq, f.width, f.height, timeout=0.25, display=f.display
                        )
                        if table is not None:
                            if getattr(getattr(self.s, "cfg", None), "icon_boxes", True):
                                from ..capture.icon_boxes import augment_table_with_icons

                                table = augment_table_with_icons(send, table)
                            self._som_table = table
                            send = annotate_frame_with_som(send, table)
                    except Exception:
                        pass
            if await self.backend.send_frame(send, note):
                self.metrics.frames_sent += 1
                now = self.s.clock.now()
                if isinstance(now, (int, float)) and isinstance(f.t, (int, float)):
                    # f.t is when the screen was captured on the session clock;
                    # a low age means the model gets a fresh picture, not
                    # queued old work. Clamp tiny rounding to zero.
                    self.metrics.frame_ages_ms.append(max(0.0, (now - f.t) * 1000.0))
                    mark = getattr(self, "_after_act_frame", None)
                    if (
                        self.last_act_t is not None
                        and f.t > self.last_act_t
                        and (mark is None or not mark.is_set())
                    ):
                        self.metrics.after_act_frame_ms.append(max(0.0, (now - self.last_act_t) * 1000.0))
                        if mark is not None:
                            mark.set()
                last_sent = time.monotonic()
                prev = img

    def _crop(self, f: Frame, img: Image.Image, box) -> tuple[Frame, str]:
        x0, y0, x1, y1 = box
        pad = 24
        x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
        x1, y1 = min(img.width, x1 + pad), min(img.height, y1 + pad)
        buf = BytesIO()
        img.crop((x0, y0, x1, y1)).save(buf, "JPEG", quality=75)
        note = f"Screen update: only the region x={x0} y={y0} w={x1 - x0} h={y1 - y0} of the {img.width}x{img.height} screen changed; this image is that region."
        return Frame(
            buf.getvalue(), x1 - x0, y1 - y0, f.t, seq=f.seq, meta=dict(f.meta, crop=[x0, y0, x1 - x0, y1 - y0])
        ), note

    async def _events(self) -> None:
        async for ev in self.backend.events():
            try:
                await self._on_event(ev)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.metrics.errors.append(f"{type(exc).__name__}: {exc}"[:200])
            if ev.kind == "closed":
                if self.s.live is self:
                    await self.s.live_stop(disconnected=True)
                return

    async def _on_event(self, ev: LiveEvent) -> None:
        s = self.s
        if ev.kind == "tool_call":
            # Tests and embedders may construct a LiveAgent with __new__ and
            # only the fields needed for a tool-call replay. Those optional
            # latency fields are not initialized in that case.
            if getattr(self, "_awaiting_action_after_speech", False) and getattr(self, "_speech_end_t", None) is not None:
                self.metrics.speech_end_to_action_ms.append(max(0.0, (s.clock.now() - self._speech_end_t) * 1000.0))
                self._awaiting_action_after_speech = False
            if ev.call_id and (ev.call_id in self._tool_tasks or ev.call_id in self._answered):
                # The same call again (a reconnect that resends it): never a
                # second click. A running call answers when it finishes.
                self.repeated_calls += 1
                self.trace.append({"t": round(s.clock.now(), 3), "repeated_call": ev.name})
                if ev.call_id in self._answered:
                    await self._reply(ev, self._answered[ev.call_id])
                return
            if self.heard_stop:
                self.trace.append({"t": round(s.clock.now(), 3), "refused_after_stop": ev.name})
                await self._reply(ev, {"ok": False, "error": HEARD_STOP})
                return
            t = asyncio.create_task(self._tool(ev))
            self.tasks.add(t)
            if ev.call_id:
                self._tool_tasks[ev.call_id] = t

            def _done(task: asyncio.Task, cid: str = ev.call_id) -> None:
                self.tasks.discard(task)
                if cid:
                    self._cancelled_calls.discard(cid)
                    self._barged.discard(cid)
                    # Cancelled before it answered: still never run again.
                    self._answered.setdefault(cid, {"ok": False, "error": "cancelled"})
                    if self._tool_tasks.get(cid) is task:
                        self._tool_tasks.pop(cid, None)

            t.add_done_callback(_done)
        elif ev.kind == "tool_cancel":
            for cid in ev.args.get("ids") or ():
                cid_str = str(cid)
                task = self._tool_tasks.get(cid_str)
                if task is not None and not task.done():
                    self._cancelled_calls.add(cid_str)
                    task.cancel()
        elif ev.kind == "transcript_in":
            self.user_text = (self.user_text + ev.text) if not ev.final else ev.text
            self.trace.append({"t": round(s.clock.now(), 3), "user": self.user_text[-200:]})
            await s.emit("live.transcript", role="user", text=self.user_text[-400:], final=ev.final)
            if ev.final and getattr(s, "confirm_pending", None):
                decision = voice_confirmation(ev.text)
                pending = s.confirm_pending
                if decision is not None and pending.get("id") in getattr(s, "pending", {}):
                    s.resolve(pending["id"], decision)
                    s.confirm_pending = None
                    await s.emit(
                        "live.transcript",
                        role="agent",
                        text="收到，已允许这一次。" if decision else "好，这一步已取消。",
                        final=True,
                    )
                    return
            if ev.final and self.duplex and is_stop(ev.text):
                await self._spoken_stop()
        elif ev.kind == "transcript_out":
            if self.heard_stop:
                return
            if self._awaiting_reply_after_speech and ev.text and self._speech_end_t is not None:
                self.metrics.speech_end_to_reply_ms.append(max(0.0, (s.clock.now() - self._speech_end_t) * 1000.0))
                self._awaiting_reply_after_speech = False
            self.agent_text += ev.text
            await s.emit("live.transcript", role="agent", text=self.agent_text[-400:], final=False)
        elif ev.kind == "audio_out":
            if self.speak and not self.heard_stop:
                now = s.clock.now()
                self.playing_until = max(now, self.playing_until) + len(ev.audio) / 2 / OUT_RATE
                await s.emit_media(3, ev.audio)
        elif ev.kind == "activity":
            now = s.clock.now()
            self.metrics.speech_events.append((now, ev.active))
            self.trace.append({"t": round(s.clock.now(), 3), "vad": "start" if ev.active else "end"})
            if ev.active:
                self._speech_active = isinstance(now, (int, float))
                self._speech_end_t = None
                self._awaiting_reply_after_speech = False
                self._awaiting_action_after_speech = False
                self.user_text = ""
                if self.duplex:
                    self.heard_stop = False
                    await self._barge_in()
            elif self._speech_active and self._speech_end_t is None and isinstance(now, (int, float)):
                # Some providers repeat speech_stopped; measure only the end
                # of a speech activity, never a duplicate event.
                self._speech_active = False
                self._speech_end_t = now
                self._awaiting_reply_after_speech = True
                self._awaiting_action_after_speech = True
            await s.emit("live.activity", who="user", active=ev.active)
        elif ev.kind == "interrupted":
            # Discard the partial reply before either turn_complete or the next reply arrives.
            self.agent_text = ""
            self.playing_until = NOT_PLAYING
            self.metrics.interrupts += 1
            await s.emit("live.activity", who="agent", active=False, interrupted=True)
        elif ev.kind == "turn_complete":
            if self.agent_text.strip():
                self.trace.append({"t": round(s.clock.now(), 3), "agent": self.agent_text[-200:]})
                await s.emit("live.transcript", role="agent", text=self.agent_text[-400:], final=True)
            self.agent_text = ""
        elif ev.kind == "usage" and ev.usage:
            self.metrics.usage.add(ev.usage)
        elif ev.kind == "error":
            self.metrics.errors.append(ev.text[:200])

    async def _barge_in(self) -> None:
        """The user started talking on a full-duplex backend, which sends no
        `interrupted` and cancels nothing itself: tool calls still running
        stop before their next line and answer that the user talked over
        them, and while the agent's voice is still playing the client is
        told to drop it (`interrupted`), as the server does on other models."""
        s = self.s
        for cid, task in list(self._tool_tasks.items()):
            if not task.done():
                self._barged.add(cid)
                task.cancel()
        if s.clock.now() < self.playing_until + PLAYBACK_SLACK_S:
            self.playing_until = NOT_PLAYING
            self.agent_text = ""
            self.metrics.interrupts += 1
            self.trace.append({"t": round(s.clock.now(), 3), "barge_in": True})
            await s.emit("live.activity", who="agent", active=False, interrupted=True)

    async def _spoken_stop(self) -> None:
        """The user's whole utterance was a stop word ("stop", "arrête"...):
        stop like Esc twice (tools, a delegated job), drop the agent's queued
        voice, and refuse its tool calls until the user speaks again."""
        s = self.s
        self.heard_stop = True
        self.playing_until = NOT_PLAYING
        self.agent_text = ""
        self.trace.append({"t": round(s.clock.now(), 3), "spoken_stop": True})
        await s.emit("live.activity", who="agent", active=False, interrupted=True)
        await s.stop()

    # ------------------------------------------------------------------- tools
    async def _tool(self, ev: LiveEvent) -> None:
        t0 = self.s.clock.now()
        self.last_tool_t = t0
        handler = {
            "act": self.tool_act,
            "find": self.tool_find,
            "check": self.tool_check,
            "say": self.tool_say,
            "task": self.tool_task,
            "draw": self.tool_draw,
            "paint": self.tool_paint,
        }.get(ev.name)
        try:
            result = await handler(**ev.args) if handler else {"ok": False, "error": f"unknown tool {ev.name}"}
        except asyncio.CancelledError:
            if ev.call_id in self._cancelled_calls:
                self._cancelled_calls.discard(ev.call_id)
                raise
            barged = ev.call_id in self._barged
            self._barged.discard(ev.call_id)
            result = {"ok": False, "error": BARGED_IN if barged else "stopped by the user"}
            await self._reply(ev, result)
            raise
        except TypeError as exc:
            result = {"ok": False, "error": f"bad arguments: {exc}"[:200]}
        except Exception as exc:
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
        done = self.s.clock.now()
        self.last_tool_t = done
        self.metrics.tool_calls.append(
            {"t": t0, "done_t": done, "name": ev.name, "args": ev.args, "ok": bool(result.get("ok", True))}
        )
        self.trace.append(
            {"t": round(t0, 3), "ms": round((done - t0) * 1000), "tool": ev.name, "args": ev.args, "result": result}
        )
        emit = getattr(self.s, "emit", None)
        if emit is not None:
            try:
                await emit(
                    "live.tool",
                    name=ev.name,
                    args=ev.args,
                    ok=bool(result.get("ok", True)),
                    ms=round((done - t0) * 1000),
                    result=result,
                )
            except Exception as exc:
                self.metrics.errors.append(f"tool log: {exc}"[:200])
        await self._reply(ev, result)

    async def _reply(self, ev: LiveEvent, result: dict) -> None:
        if ev.call_id:
            self._answered[ev.call_id] = result
            while len(self._answered) > 64:
                self._answered.pop(next(iter(self._answered)))
        try:
            await self.backend.send_tool_result(ev.call_id, ev.name, result)
        except Exception as exc:
            self.metrics.errors.append(f"tool reply: {exc}"[:200])

    def _ref(self, found: Found) -> str:
        key = f"t{len(self.refs) + 1}"
        self.refs[key] = found
        return key

    async def _current_table(self, frame: Frame | None, *, timeout: float = 0.25):
        if frame is None:
            return None
        elements = getattr(self.s, "elements", None)
        if elements is None:
            return None
        try:
            table = await elements.wait_for(
                frame.seq, frame.width, frame.height, timeout=timeout, display=frame.display
            )
        except Exception:
            table = None
        if table is not None and getattr(getattr(self.s, "cfg", None), "icon_boxes", True):
            cached = getattr(self, "_som_table", None)
            if cached is not None and cached.table == table.table and cached.fits(frame.width, frame.height):
                return cached
            try:
                from ..capture.icon_boxes import augment_table_with_icons

                table = augment_table_with_icons(frame, table)
                self._som_table = table
            except Exception:
                pass
        return table

    async def _visible_controls_summary(self, limit: int = 15) -> tuple[str, list[str]]:
        ring = getattr(self.s, "ring", None)
        frame = ring.newest() if ring is not None else None
        elements = getattr(self.s, "elements", None)
        state = getattr(self.s, "state", None)
        win = str(
            getattr(elements, "last_window", "")
            or (state.get("frontmost_app") if isinstance(state, dict) else "")
            or ""
        ).strip()
        table = await self._current_table(frame, timeout=0.2) if frame is not None else getattr(elements, "latest", None)
        if table is None:
            return win, []
        named: list[str] = []
        unnamed: list[str] = []
        for n, el in table.elements.items():
            if el.get("role") not in ACTIONABLE or el.get("enabled") is False:
                continue
            role = element_role(el)
            name = element_name(el)
            if name:
                named.append(f"#{n} {role} {quote(name[:36])}")
            elif el.get("icon_box"):
                unnamed.append(f"#{n} {role} (icon)")
            else:
                unnamed.append(f"#{n} {role}")
        return win, (named + unnamed)[:limit]

    async def _miss_message(self, desc: str) -> str:
        base = f"could not find {desc!r} on screen"
        win, items = await self._visible_controls_summary(limit=15)
        parts: list[str] = []
        if win:
            parts.append(f"front window: {quote(win[:60])}")
        if items:
            parts.append(f"visible controls: {', '.join(items)}; retry with press #N")
        return f"{base} ({'; '.join(parts)})" if parts else base

    async def tool_find(self, target: str = "") -> dict:
        f = await self.resolver.find(target, wait_s=0.6)
        if f is None:
            win, items = await self._visible_controls_summary(limit=15)
            out: dict[str, Any] = {"ok": True, "found": False, "target": target}
            if win:
                out["window"] = win
            if items:
                out["visible_controls"] = items
            return out
        await self.s.emit(
            "ink.draw",
            shape="circle",
            params={"x": f.x - 14, "y": f.y - 14, "w": 28, "h": 28},
            color="#4285ff",
            ttl_ms=900,
        )
        return {"ok": True, "found": True, "ref": self._ref(f), "label": f.label, "via": f.via}

    async def _resolve_line(self, line: str) -> tuple[str | None, str | None]:
        """Replace @"target" / @tN with coordinates. Returns (line, error)."""
        m_verb = _VERB.match(line)
        verb = VERB_ALIASES.get(m_verb.group(1).lower(), m_verb.group(1).lower()) if m_verb else ""
        resolved = line
        if verb in REF_VERBS and REF.search(resolved):
            parts: list[str] = []
            pos = 0
            target_at = len(line) - len(line[m_verb.end() :].lstrip())
            for m in REF.finditer(resolved):
                if verb == "point" and m.start() != target_at:
                    continue
                parts.append(resolved[pos : m.start()])
                desc = m.group(1) or m.group(2)
                if desc:
                    f = await self.resolver.find(desc)
                    if f is None:
                        return None, await self._miss_message(desc)
                    self._ref(f)
                else:
                    f = self.refs.get(m.group(3))
                    if f is None:
                        return None, f"unknown ref {m.group(3)}"
                parts.append(f"{f.x} {f.y}")
                pos = m.end()
            parts.append(resolved[pos:])
            resolved = "".join(parts)
        frame = self.s.ring.newest()
        table = None
        if "#" in resolved and frame is not None:
            table = await self._current_table(frame, timeout=0.4)
        p = parse_line(
            resolved,
            width=frame.width if frame else None,
            height=frame.height if frame else None,
            elements=table,
        )
        if isinstance(p, Rejected):
            return None, f"bad line {line!r}: {p.reason}"
        if p is None:
            return None, f"not a command: {line!r}"
        if p.verb == "el_press" and isinstance(p.args.get("element"), dict) and p.args["element"].get("icon_box"):
            el = p.args["element"]
            cx = int(el["x"]) + int(el["w"]) // 2
            cy = int(el["y"]) + int(el["h"]) // 2
            self._ref(Found(cx, cy, f"icon #{p.args.get('el')}", "icon_box", 0.0))
            return f"click {cx} {cy}", None
        if p.verb in POINTER:
            pts = (
                [(p.args["x1"], p.args["y1"]), (p.args["x2"], p.args["y2"])]
                if p.verb == "drag"
                else [(p.args["x"], p.args["y"])]
            )
            for x, y in pts:
                near = any(
                    abs(f.x - x) <= RAW_TOLERANCE_PX and abs(f.y - y) <= RAW_TOLERANCE_PX for f in self.refs.values()
                )
                if not near:
                    return None, f'{line!r}: use @"description" or a find ref, not raw coordinates'
        return resolved, None

    async def tool_act(self, lines: list[str] | str = ()) -> dict:
        if isinstance(lines, str):
            lines = [l for l in lines.splitlines() if l.strip()]
        if not lines:
            return {"ok": False, "error": "no lines"}
        # Refuse an oversized batch before taking the turn or sending a line.
        # Running only its first lines and reporting success would make the
        # model retry the whole batch and repeat the part that already ran.
        if len(lines) > ACT_LINE_LIMIT:
            return {"ok": False, "done": [], "error": f"act accepts at most {ACT_LINE_LIMIT} lines. No lines ran."}
        batch = tuple(lines)  # the checked batch, unchanged across awaits
        done: list[str] = []
        denials = self.denials
        async with self.act_lock:
            if self.denials != denials:
                return {"ok": False, "done": done, "error": QUEUED_AFTER_DENY}
            # One turn for the whole batch: a typed request, an instant
            # command or a delegated task cannot start between two lines
            # (while the next target is looked up) and act in the middle.
            with self.s.live_turn() as held:
                if not held:
                    return {
                        "ok": False,
                        "done": done,
                        "error": "busy: another action is running (task stop to cancel it)",
                    }
                for line in batch:
                    resolved, err = await self._resolve_line(line.strip())
                    if err:
                        return {"ok": False, "done": done, "error": err}
                    out = await self.s.live_act([resolved])
                    status = out[-1] if out else "no result"
                    done.append(status)
                    if act_failed(status):
                        if act_denied(status):
                            self.denials += 1
                        notice = getattr(getattr(self.s, "elements", None), "last_notice", None)
                        err_msg = f"{status} ({notice})" if notice else status
                        return {"ok": False, "done": done, "error": err_msg}
                    # Only a successful act starts the after-action timing and
                    # invalidates the previous observation.  A denied or failed
                    # act did not change the screen; recording it as an action
                    # would charge the next unrelated frame to that act.
                    self.last_act_t = self.s.clock.now()
                    mark = getattr(self, "_after_act_frame", None)
                    if mark is not None:
                        mark.clear()
                if getattr(self, "loops", None) and mark is not None:
                    # Give the frame pump a chance to deliver the screen change
                    # before the model replies. Qwen's 1 fps cap can otherwise
                    # make the next response beat the first post-action frame.
                    wait = max(0.25, min(1.25, 1.2 * self.frame_gap()))
                    await self._wait_for_after_act_frame(wait)
        return {"ok": True, "done": done}

    async def tool_draw(self, lines: list[str] | str = ()) -> dict:
        """Draw lines only (draw.py), through the same path as act: the brain's
        draw limits, the client's checks. @"target" becomes its centre."""
        if isinstance(lines, str):
            lines = [l for l in lines.splitlines() if l.strip()]
        if not lines:
            return {"ok": False, "error": "no lines"}
        frame = self.s.ring.newest()
        ready: list[str] = []
        for line in lines[:12]:
            line = line.strip()
            while m := REF.search(line):
                desc = m.group(1) or m.group(2)
                f = await self.resolver.find(desc) if desc else self.refs.get(m.group(3))
                if f is None:
                    err = await self._miss_message(desc) if desc else f"could not find {m.group(3)!r} on screen"
                    return {"ok": False, "error": err}
                if desc:
                    self._ref(f)
                line = line[: m.start()] + f"{f.x} {f.y}" + line[m.end() :]
            p = parse_line(line, width=frame.width if frame else None, height=frame.height if frame else None)
            if not isinstance(p, Command) or p.verb not in draw.ALL_DRAW_VERBS:
                reason = p.reason if isinstance(p, Rejected) else "not a draw line"
                return {"ok": False, "error": f"{line!r}: {reason}"}
            ready.append(p.raw)
        denials = self.denials
        async with self.act_lock:
            if self.denials != denials:
                return {"ok": False, "done": [], "error": QUEUED_AFTER_DENY}
            out = await self.s.live_act(ready)
            if any(act_denied(o) for o in out):
                self.denials += 1
        failed = any(o.startswith("busy") or "denied" in o or "error" in o or "not drawn" in o for o in out)
        return {"ok": not failed, "done": out}

    async def tool_paint(self, points: Any = ()) -> dict:
        """Draw one real freehand stroke in a drawing app with the mouse."""
        frame = self.s.ring.newest()
        if frame is None:
            return {"ok": False, "error": "no screen frame yet: wait for the screen to appear, then paint"}
        path, err = paint_points(points, frame.width, frame.height)
        if err:
            return {"ok": False, "error": err}
        # Send the hold/move/release sequence through the same safety-gated
        # command path as act. It is deliberately one raw batch: act's
        # per-line pointer resolver forbids raw pixel coordinates, but a
        # freehand stroke needs the intermediate move points.
        lines = [
            f"move {path[0][0]} {path[0][1]}",
            "hold mouse left",
            *(f"move {x} {y}" for x, y in path[1:]),
            "release mouse",
        ]
        denials = self.denials
        async with self.act_lock:
            if self.denials != denials:
                return {"ok": False, "done": [], "error": QUEUED_AFTER_DENY}
            out = await self.s.live_act(lines)
        if any(act_denied(o) for o in out):
            self.denials += 1
        failed = next((o for o in out if act_failed(o)), None)
        if failed is not None or len(out) != len(lines):
            detail = failed if failed is not None else f"paint stopped after {len(out)} of {len(lines)} commands"
            return {"ok": False, "error": detail, "done": len(out)}
        self.last_act_t = self.s.clock.now()
        mark = getattr(self, "_after_act_frame", None)
        if mark is not None:
            mark.clear()
            if getattr(self, "loops", None):
                wait = max(0.25, min(1.25, 1.2 * self.frame_gap()))
                await self._wait_for_after_act_frame(wait)
        return {"ok": True, "points": len(path)}

    async def tool_check(self, question: str = "") -> dict:
        if self.last_act_t is not None:
            # look at a frame taken after the last action
            await self.s.ring.wait_for(lambda f: f.t > self.last_act_t + 0.15, timeout=1.2)
        frame = self.s.ring.newest()
        if frame is None:
            return {"ok": False, "error": "no screen frame"}
        q = Question(name="check", kind="predicate", instructions=question or "Is the task done?")
        async with asyncio.timeout(8):
            answers = await self.decider.decide([q], images=[frame])
        self.metrics.decisions += 1
        p = answers[0].probability if answers else None
        if p is None:
            return {"ok": False, "error": "no answer"}
        return {"ok": True, "answer": "yes" if p >= 0.5 else "no", "probability": round(p, 2)}

    async def tool_say(self, text: str = "") -> dict:
        await self.s.emit("say", text=text[:300])
        return {"ok": True}

    async def tool_task(self, op: str = "status", text: str = "") -> dict:
        s = self.s
        if op == "delegate":
            if not text.strip():
                return {"ok": False, "error": "delegate needs text"}
            try:
                # The live model wrote this text: never a user task for memory.
                t = await s.start(text, user=False)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            watcher = asyncio.create_task(self._watch_delegate(t["task_id"]))
            self.tasks.add(watcher)
            watcher.add_done_callback(self.tasks.discard)
            return {
                "ok": True,
                "task_id": t["task_id"],
                "state": t["state"],
                "note": "the planner is working; you will get a note when it ends",
            }
        if op == "add":
            t = s.tasks.add(text)
            await s.publish_tasks()
            return {"ok": True, "task_id": t.id}
        if op == "stop":
            await s.stop()
            return {"ok": True}
        return {"ok": True, "tasks": [s.describe(t) for t in s.tasks.recent(8)]}

    async def _watch_delegate(self, task_id: int) -> None:
        job = self.s.job
        if job is not None:
            await asyncio.gather(job, return_exceptions=True)
        d = self.s.describe(self.s.tasks.get(task_id))
        note = (d.get("notes") or [""])[-1]
        await self.backend.send_text(f"[Freefall note] Delegated task #{task_id} ended ({d['state']}): {note}"[:500])

    # ----------------------------------------------------------------- report
    def summary(self) -> dict[str, Any]:
        m = self.metrics
        mins = max(1e-6, (self.s.clock.now() - m.started_t) / 60)
        return {
            "provider": self.backend.name,
            "frames_sent": m.frames_sent,
            "frames_per_min": round(m.frames_sent / mins, 1),
            "crops_sent": m.crops_sent,
            "audio_s": round(m.audio_s, 1),
            "tool_calls": len(m.tool_calls),
            "latency": {
                "frame_age_ms": latency_stats(m.frame_ages_ms),
                "after_act_frame_ms": latency_stats(m.after_act_frame_ms),
                "speech_end_to_reply_ms": latency_stats(m.speech_end_to_reply_ms),
                "speech_end_to_action_ms": latency_stats(m.speech_end_to_action_ms),
            },
            "usage": json.loads(json.dumps(m.usage.__dict__)),
            "cost_usd": round(m.usage.cost(self.backend.model) + mins * PER_MINUTE.get(self.backend.model, 0.0), 5),
            "resolver": dict(self.resolver.stats),
            "decisions": m.decisions,
            "interrupts": m.interrupts,
            "errors": m.errors[-5:],
        }
