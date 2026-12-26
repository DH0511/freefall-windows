"""Local Windows Live host: one continuous voice + screen realtime session.

The desktop app normally owns this wiring.  This module is the self-build's
local equivalent: the same Session/LiveAgent backend that the app drives over
a websocket, with a real Windows Executor attached directly.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from .safety import KillSwitch


async def _hold_silence(session, reply) -> None:
    """Keep the microphone-like PCM stream alive until the reply is complete.

    Qwen's VAD consumes audio and images a turn at a time. A WAV has an end,
    but a real microphone does not: after the file and its settling silence,
    keep appending 20 ms silent chunks so screen frames produced by a tool
    action still belong to a live audio stream.
    """
    silence = b"\x00\x00" * 480
    while session.live is not None and not reply.is_set():
        session.live.feed_audio(silence)
        await asyncio.sleep(0.02)


async def _watch_input_jsonl(session, killswitch, path: Path) -> None:
    """Feed typed follow-ups without touching stdin (which answers [y/N])."""
    offset = 0
    while session.live is not None and not killswitch.stopped:
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError:
            raw = ""
        if len(raw) > offset:
            new = raw[offset:]
            offset = len(raw)
            for line in new.splitlines():
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                text = str(item.get("text") or "").strip()
                if not text:
                    continue
                await session.emit("live.transcript", role="user", text=text, final=True)
                try:
                    backend = session.live.backend
                    await backend.send_text(text)
                except Exception as exc:
                    print(f"live: could not send typed text: {exc}", file=sys.stderr, flush=True)
        await asyncio.sleep(0.1)


async def _run_async(args, cfg) -> int:
    if sys.platform != "win32":
        print("freefall live is built for Windows in this tree; the desktop app owns Live on macOS")
        return 2
    from .act.backend import make_input_backend
    from .act.executor import Executor
    from .act.windows_uia import WindowsUIA
    from .audio.sources import mic_chunks, resample, wav_chunks
    from .providers._http import aclose_all
    from .server.session import LiveStartError, Session

    if args.voice_file is not None and not args.voice_file.strip():
        print("error: --voice-file requires a nonblank WAV path", file=sys.stderr)
        return 2
    if not args.voice_file and not args.yes_live:
        print("LIVE mode streams your microphone and screen to the configured live model,")
        print("and moves your mouse and types on this computer. Esc twice stops it.")
        from .safety.terminal import ask_line

        try:
            answer = ask_line("Type 'live' to continue: ")
        except EOFError:
            print("aborted: no terminal to type the confirmation in; use --yes-live to skip it")
            return 2
        if answer.strip() != "live":
            print("aborted")
            return 2

    session = Session(cfg)
    session.owner = True
    session.local_confirm = True
    if session.telemetry is not None:
        print(f"live: local session log {session.telemetry.path}", flush=True)
        session.telemetry.event(
            "live.start",
            provider=cfg.live_provider,
            voice_file=bool(args.voice_file),
            speak=bool(getattr(args, "speak", False)),
            tray=bool(getattr(args, "tray", False)),
        )
    killswitch = KillSwitch()
    monitor = None
    tray_proc = None
    executor = Executor(
        make_input_backend(
            True,
            clipboard_type=cfg.clipboard_type,
            clipboard_type_threshold=cfg.clipboard_type_threshold,
        ),
        session.clock,
        killswitch,
        live=True,
        action_pause_s=cfg.action_pause_s,
    )
    executor.privacy_window = cfg.privacy_window
    executor.safety_checks = cfg.safety_checks
    try:
        from .act.windows_overlay import WindowsOverlay

        executor.draw_renderer = WindowsOverlay()
    except Exception as exc:
        print(f"annotations unavailable: {exc}", file=sys.stderr)
    session.local_executor = executor
    session.elements = WindowsUIA(privacy_window=cfg.privacy_window)
    executor.uia = session.elements
    try:
        from .act.windows_focus import release_console

        release_console()
    except Exception:
        pass

    reply = asyncio.Event()
    original_emit = session.emit

    async def emit(kind, **data):
        if session.telemetry is not None:
            session.telemetry.event(kind, **data)
        if getattr(cfg, "hud_overlay", True):
            hud = getattr(executor.draw_renderer, "set_hud", None)
            if hud is not None:
                try:
                    if kind == "live.activity" and data.get("who") == "user":
                        hud("listening" if data.get("active") else "thinking")
                    elif kind == "computer.label.updated":
                        label = data.get("label")
                        if label == "Waiting for you":
                            hud("confirm")
                        elif label == "Working":
                            hud("acting")
                        elif label == "Listening":
                            hud("listening")
                    elif kind == "live.transcript" and data.get("final"):
                        if data.get("role") in ("agent", "assistant"):
                            hud("reply", str(data.get("text") or ""))
                        elif data.get("role") == "user":
                            hud("thinking")
                    elif kind == "say":
                        hud("reply", str(data.get("text") or ""))
                except Exception:
                    pass
        if kind == "live.transcript":
            if data.get("final"):
                text = data.get("text") or ""
                if data.get("role") == "user":
                    print(f"You: {text}", flush=True)
                else:
                    print(f"Freefall: {text}", flush=True)
                    # A response that requested a tool can also contain a
                    # spoken preamble ("Okay, pressing Win+R").  Its
                    # turn_complete does not mean the task is finished: wait
                    # for the response after the tool result.
                    live = session.live
                    if live is None or not live.awaiting_tools():
                        reply.set()
        elif kind == "live.tool":
            # Keep a compact local trail of what the voice model actually did.
            # This goes into the desktop window's recent-lines buffer and into
            # the JSONL telemetry (when the user enabled recording).
            print(
                f"live: tool {data.get('name')} ok={data.get('ok')} ({data.get('ms')}ms) "
                f"{str(data.get('args'))[:300]}",
                flush=True,
            )
        elif kind == "say":
            print(f"Freefall: {data.get('text') or ''}", flush=True)
            reply.set()
        elif kind == "live.state":
            if data.get("on"):
                print(f"live: {data.get('provider')} connected", flush=True)
            elif data.get("error"):
                print(f"live: {data.get('error')}", file=sys.stderr, flush=True)
        await original_emit(kind, **data)

    session.emit = emit  # type: ignore[method-assign]

    audio_task = None
    stop_watch = None
    input_watch = None
    input_path: Path | None = None
    try:
        stop_file = getattr(args, "stop_file", None)
        if stop_file:
            stop_path = Path(stop_file)

            async def watch_stop_file():
                # The desktop window cannot deliver Ctrl+C to a no-window
                # child.  An empty stop file uses the same KillSwitch path as
                # Esc twice and Ctrl+Alt+Shift+Q, then the ordinary cleanup
                # below runs in this event loop.
                while not killswitch.stopped:
                    try:
                        if stop_path.exists():
                            try:
                                stop_path.unlink()
                            except OSError:
                                pass
                            killswitch.trigger("desktop Stop")
                            reply.set()
                            return
                    except OSError:
                        pass
                    await asyncio.sleep(0.2)

            stop_watch = asyncio.create_task(watch_stop_file())
        input_jsonl = getattr(args, "input_jsonl", None)
        if input_jsonl:
            input_path = Path(input_jsonl)
            try:
                input_path.read_text(encoding="utf-8")
            except OSError as exc:
                print(f"error: --input-jsonl is not readable: {exc}", file=sys.stderr)
                return 2
        await session.create(
            {
                "modes": ["drive", "background", "guide", "dry-run"],
                "drive_consent": True,
                "mode": "drive",
                "platform": "windows",
                "confirmations": bool(cfg.confirmations),
                "capabilities": ["draw", "draw.visible", "ax.query"],
            }
        )
        # The packaged app answers ax.query over its client link.  This host
        # has no client, so answer it from the same foreground Windows UIA
        # probe that already feeds the element store.
        async def local_ax_query():
            frame = session.ring.newest()
            if frame is None:
                return []
            table = await session.elements.wait_for(
                frame.seq, frame.width, frame.height, display=frame.display
            )
            return list(table.elements.values()) if table is not None else []

        session.ax_query = local_ax_query  # type: ignore[method-assign]
        await session.call("observe")
        from .act.interrupt import EMERGENCY_HOTKEY_LABEL, UserInputMonitor

        loop = asyncio.get_running_loop()
        monitor = UserInputMonitor(
            killswitch,
            on_kill=lambda: loop.call_soon_threadsafe(
                print,
                f"KILL SWITCH: {killswitch.reason or 'stopping'}",
                flush=True,
            ),
        ).start()
        if monitor.error:
            print(
                f"warning: {monitor.error}; Esc x2 and the global stop hotkey may be OFF",
                file=sys.stderr,
                flush=True,
            )
        else:
            print("input tap on: Esc twice within 1 s stops Live", flush=True)
            if monitor.hotkey_registered:
                print(
                    f"global emergency hotkey: {EMERGENCY_HOTKEY_LABEL} stops Live from any app",
                    flush=True,
                )
            elif monitor.hotkey_error:
                print(
                    f"warning: global emergency hotkey unavailable ({monitor.hotkey_error}); "
                    "Esc twice still stops Live",
                    file=sys.stderr,
                    flush=True,
                )
        if getattr(args, "tray", False):
            try:
                import subprocess

                tray_proc = subprocess.Popen(
                    [sys.executable, "-I", "-B", "-m", "freefall.tray_win"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                print(
                    "tray: right-click the Freefall icon in the notification area to stop or close it",
                    flush=True,
                )
            except Exception as exc:
                print(f"tray unavailable: {exc}", file=sys.stderr, flush=True)
        print(
            f"live: provider={cfg.live_provider} | screen captured | listening on "
            + (f"file {args.voice_file}" if args.voice_file else "microphone"),
            flush=True,
        )
        await session.live_start(speak=bool(getattr(args, "speak", False)))
        if input_path is not None:
            # Start only after session.live exists; starting earlier would make
            # the watcher see session.live is None and exit immediately.
            input_watch = asyncio.create_task(_watch_input_jsonl(session, killswitch, input_path))
        hud = getattr(executor.draw_renderer, "set_hud", None)
        if hud is not None and getattr(cfg, "hud_overlay", True):
            try:
                hud("listening")
            except Exception:
                pass

        async def feed_audio():
            if args.voice_file:
                async for pcm, rate in wav_chunks(args.voice_file, realtime=True):
                    if session.live is None:
                        break
                    session.live.feed_audio(pcm if rate == 24000 else resample(pcm, rate, 24000))
                # A WAV often ends in the middle of the last syllable. Server VAD
                # only commits after hearing silence, so leave 2 s of room air
                # for it just as a live microphone would.
                if session.live is not None:
                    silence = b"\x00\x00" * (24000 * 2)
                    for i in range(0, len(silence), 960):
                        session.live.feed_audio(silence[i : i + 960])
                        await asyncio.sleep(0.02)
                    await _hold_silence(session, reply)
            else:
                async for pcm, _rate in mic_chunks(rate=24000, chunk_ms=30):
                    if session.live is None:
                        break
                    session.live.feed_audio(pcm)

        audio_task = asyncio.create_task(feed_audio())
        if args.voice_file:
            timeout = 60.0 if args.reply_timeout <= 0 else args.reply_timeout
            reply_wait = asyncio.create_task(reply.wait())
            try:
                done, _ = await asyncio.wait(
                    {reply_wait, audio_task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
                )
                if audio_task in done:
                    audio_task.result()
                    if not reply.is_set():
                        print("live: audio input ended before a complete reply", file=sys.stderr)
                        return 1
                if not reply.is_set():
                    print("live: no complete reply before the timeout", file=sys.stderr)
                    return 1
            finally:
                reply_wait.cancel()
                await asyncio.gather(reply_wait, return_exceptions=True)
        else:
            # The microphone is an endless stream. Stay in Live until the
            # emergency hotkey / Esc twice or Ctrl+C stops this session.
            while not killswitch.stopped and session.live is not None:
                await asyncio.sleep(0.2)
            if killswitch.stopped:
                print("live: stopped", flush=True)
        return 0
    except LiveStartError as exc:
        print(f"live: could not start: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        killswitch.trigger("Ctrl+C")
        print("\\nlive: stopped (Ctrl+C)", flush=True)
        return 130
    finally:
        if stop_watch is not None:
            stop_watch.cancel()
            await asyncio.gather(stop_watch, return_exceptions=True)
        if input_watch is not None:
            input_watch.cancel()
            await asyncio.gather(input_watch, return_exceptions=True)
        if audio_task is not None and not audio_task.done():
            audio_task.cancel()
            await asyncio.gather(audio_task, return_exceptions=True)
        if monitor is not None:
            monitor.stop()
        if tray_proc is not None:
            tray_proc.terminate()
        if session.live is not None and session.telemetry is not None:
            try:
                session.telemetry.event("live.summary", **session.live.summary())
            except Exception as exc:
                session.telemetry.event(
                    "live.summary_error", error=f"{type(exc).__name__}: {exc}"[:300]
                )
        executor.release_all()
        clear_hud = getattr(executor.draw_renderer, "clear_hud", None)
        if clear_hud is not None:
            try:
                clear_hud()
            except Exception:
                pass
        if session.capture is not None:
            session.capture.stop()
        try:
            await session.live_stop(notify=False)
        finally:
            await aclose_all()
            if session.telemetry is not None:
                session.telemetry.event("live.end")
                session.telemetry.close()


def cmd_live(args) -> int:
    """`freefall live`: local Windows host for the realtime voice + screen session."""
    from .cli import _config_from_args

    cfg = _config_from_args(args)
    if getattr(args, "log", False):
        cfg.log_sessions = True
    try:
        return asyncio.run(_run_async(args, cfg))
    except KeyboardInterrupt:
        print("\\nlive: stopped (Ctrl+C)")
        return 130
