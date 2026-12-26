# Freefall for Windows

> 15 秒演示、Windows 桌面窗口截图以及和上游 Freefall 的差异见[仓库主页 README](../../README.md)。

The Windows client: the shared Rust core (`../core`) plus real Windows
backends. One binary, `freefall-windows`, talks to the brain over the loopback
WebSocket like the macOS app does.

```
freefall-windows [--brain ws://127.0.0.1:8765/v1/session] [--text "..."]
                 [--mode dry-run|background|guide|drive] [--private APP] [--seconds N]
freefall-windows --fake ...      # fake backends, any OS: nothing captured or touched
```

Dry-run is the default. This local 0.3.1 self-build also enables `--mode
drive`: it sends real keyboard and mouse input after the terminal consent gate
accepts the recipients, and Esc twice or other user input takes over. Full
screen is the default capture scope; `--private APP` (the executable name,
e.g. `notepad`) binds the session to the topmost
running instance of that app (pid plus process creation time). Background
mode needs `--private APP`: it only acts on the bound app, and a full-screen
session binds none. The client prints what it shares before the first
frame, and Windows draws its yellow capture border around it while the run
lasts. `--private WindowsTerminal` is refused: its tabs can hold other
programs, so the agent could see or type into the wrong one. Start a shell in
a console window of its own (`conhost.exe powershell`) and name the shell.
A Store app is found by its own executable (`Notepad`, `CalculatorApp`), not by
ApplicationFrameHost, which draws every Store app's frame:
`--private ApplicationFrameHost` is refused for that reason. When no window
matches, the error lists the visible windows it considered (title, executable
file name, and why each did not count); titles can name your files, so edit
them before sharing that list.
Esc twice stops everything. On Windows the CLI input tap also registers
`Ctrl+Alt+Shift+Q` as a global emergency stop, so it works while another app
has focus. If the combination is already taken, the CLI prints a warning and
Esc twice remains available. `freefall doctor` checks the same combination
without keeping it registered. `freefall run --tray` shows an optional
notification-area icon whose menu offers **Stop now** (the same hotkey) and
**Close tray icon**; it closes automatically with the run. The Start-menu
Python CLI modes (Accessible desktop, Guide with annotations and Voice
session) pass `--tray` automatically; a direct `freefall run` still treats
it as opt-in. For an always-available notification-area entry between
tasks, run `freefall tray`. Its menu says **Freefall is ready (no task
running)**. **Start Live (voice + screen)** opens a fresh `freefall live --tray`
console with its own microphone/screen consent prompt and session tray; the
idle icon then closes. **Close tray icon** only exits the idle helper. Until
you choose Start Live, the idle helper does not keep a task or API call
running.
Pointer jitter under 4 px from the last accepted pointer position is ignored,
so a shaky mouse does not cancel a task by accident. Any larger pointer move,
click, scroll or key press still takes over immediately. The filter uses the
Windows low-level mouse coordinates; macOS keeps its existing tap behavior.

Command results and replies go to stdout. The exit status is 0 when the task
is done, when you stopped it with Esc twice, or when there was no `--text`
(a connection check); 1 when the brain stopped the task, `--seconds` ran out
first or the run failed (no brain, for one), with the reason on stderr; 2 for bad arguments, including a blank
`--text`. The Linux client (`freefall-linux`) shares this runner.

If every build script fails on Windows with `LNK1104: cannot open file
...build_script_build-*.exe`, the checkout path is too long: files under
`clients\target` add about 130 characters, and the linker cannot open paths
over 260. Clone to a shorter path, or point Cargo at a short folder for the
session:

```powershell
$env:CARGO_TARGET_DIR = "C:\ft"
```

## What each part does

| Part | Windows API | Decisions (tested on any OS) |
|---|---|---|
| Process identity, window list | `OpenProcess` + `GetProcessTimes` (exited processes refused), `EnumWindows`, `IsWindowVisible`, `IsIconic`, `DWMWA_CLOAKED`, `DWMWA_EXTENDED_FRAME_BOUNDS` | `winlist.rs` |
| Capture, full screen | Windows.Graphics.Capture monitor item, D3D11 staging readback, WIC JPEG | `frame.rs` (crop, fit the longer edge to 1920) |
| Capture, Private mode | one capture item per top-level window of the target, composited on black; no window or a failed window capture means no frame; `Frame.owner` is the target | `frame.rs` (composite), `winlist.rs` (paint order) |
| Accessibility | `IUIAutomation`, `ElementFromHandleBuildCache` on the target's windows, one cache request (control view, subtree) | `uia.rs` (`to_ax`, rect mapping, re-locating an element) |
| Secure fields | `IsPassword` cached; the value is never in the cache request and is read afterwards for plain fields only, never for a password field or under one; a password field is never acted on by element | `uia.rs` (`reads_value`, `plan_act`) |
| Act, background | `InvokePattern`, `TogglePattern`, `SelectionItemPattern`, `ExpandCollapsePattern`, `ValuePattern.SetValue`, `SetFocus`; raw lines as messages posted to the target's own windows (`WindowFromPoint` checked against the target; keys go to the target thread's focus window, or, when Windows reports none because the app is in the background, its caret window, active window, then topmost window). The pointer never moves. Shortcuts with modifiers need drive mode. | `uia.rs` (`plan_act`), `background.rs`, `winlist.rs` (`first_window`) |
| Act, drive | `SendInput`, every record tagged `EVENT_TAG` in `dwExtraInfo`; typed text goes one character per call with a 15 ms pause at every length (one burst lost and repeated characters in Windows 11 Notepad, and squeezing long lines down to 6 ms still corrupted 2,000-character runs, public #939); the brain refuses a Drive `type` line over 1,000 characters (about 15 s) and tells the model to split it; before each character after the first, a user key or button press, a scroll, lost hooks, a held modifier or another window in front stops the line and lets go of held keys; refused while the user holds left or right Shift, Ctrl, Alt or Win (keys the agent holds itself are left out); in Private mode every point and press must be on the target's window and keys go out only while it is in front; punctuation through `VkKeyScanExW` on the foreground layout | `keys.rs` (`drive`, `pace_typing`, `modifier_guard`, `require_on_target`) |
| Held keys and buttons | what the agent holds (`hold control`, `hold mouse`) is tracked and let go of on Esc twice, takeover, `release all`, a `SendInput` that Windows cuts short (including a character left half typed) and exit; `computer.input.nack` lists what was released | core `plan::Held`, `Input::release_all`; `keys.rs` |
| Esc twice, takeover | `WH_KEYBOARD_LL` and `WH_MOUSE_LL` on their own thread, never swallowing input; the session polls them between brain messages and before every command; if the hook loop fails (`GetMessageW` returns -1) the session stops as if Esc was pressed twice | `hooks.rs`, core `safety.rs`, `session.rs` (`poll_user`) |

Esc twice stops the session in every mode. Takeover (user input interrupting
the agent) applies while commands run or the agent holds a key or button,
and not in background or guide mode, as in the macOS app: the rest of the
batch never runs and held keys are let go.

Esc twice may not reach Freefall while a window running as administrator
has focus: Windows does not pass input meant for an elevated window to a
non-elevated process's hooks. Click a normal window first, or close the
terminal running `freefall-windows`. The client says so before the first frame.

Drive mode is enabled in this local self-build. The headless runner sets
`drive_consent` in `session.create` for `--mode drive`, while still showing the
terminal consent gate before the first frame; non-Drive sessions never claim
Drive consent. Upstream had not run this path on a real Windows desktop yet,
so treat this as a local validation build rather than an upstream release.
The drive fixes above are tested with fakes on any OS and, on the Windows
runner, by `tests/e2e_windows.rs`.

### Local self-build additions

These are in the local 0.3.1 fork, not upstream Windows behaviour:

- **Standing custom instructions.**  `custom_instructions` in the user
  config adds your preferences to both the normal planner prompt and the
  Qwen Live prompt.  Set it with `freefall settings set custom_instructions
  "Reply in Chinese; prefer keyboard shortcuts."` (up to 4000 characters).
  The current task and safety rules still win; restart a running task to
  apply a change.
- **Screen watch while a task runs.**  For a real (not dry-run or Guide) run,
  the brain checks for a frame the task did not cause about every 100 ms.  It
  asks the decider whether the change needs a new plan; a plan-worthy change
  interrupts the current turn and plans from the newest screenshot.  The
  screen must have been quiet for a moment and the change must be more than a
  local repaint.  Pass `--no-screen-watch` to turn this off.  The normal
  screenshot → plan → act loop still drives every action; this is an
  interruption check, not a live video stream.
- **Foreground accessibility elements in the CLI.**  On Windows, each live
  CLI turn reads the foreground window's UI Automation tree and shows its
  controls as the normal `#N` element table.  The planner can use `press #N`
  instead of guessing a pixel coordinate; the local executor clicks the
  measured centre of that element.  This covers buttons, fields and menus.
  It is a per-turn snapshot, not a UIA pattern invoke, and the voice/CLI path
  still only captures the primary display.
- **Visible annotations.**  When the planner uses a `draw` command (boxes,
  highlights, lines, arrows, circles and labels), the Windows CLI shows it in
  a topmost, click-through WPF overlay.  The overlay runs in a hidden
  PowerShell process and reads the brain's small scene file.  Coordinates are
  fractions of the current screenshot, so the marks follow the captured
  resolution.  This gives guide mode real visible marks on Windows; it does
  not turn every task into a tutorial, and multi-monitor coordinates remain
  limited to the primary display.  Element-backed marks (`step #N`, `box #N`,
  `point #N`) use the same foreground UI Automation rectangle; a `step #N`
  becomes a small number badge in that element's corner so it does not hide
  the control or overlap the next button.  After the
  answer, the marks stay up for eight seconds by default (`--guide-hold 0`
  turns the pause off, another number changes it).
- **A repeated successful type is skipped.**  If the planner tries the same
  successful text entry again on the next turn, the brain refuses that one
  repeat (covers both `type` and element `el_type`) and tells the planner the
  text was already entered.  A second repeat stops as stuck rather than
  writing the text a third time.  Retrying after a failed entry still works.
- **Voice corrections while working.**  Start the voice session (menu 6), say
  a request, then say a follow-up while it is running.  A partial or final
  transcript replaces the task and interrupts the action in flight; say
  "stop" (or 停止) to end the task.  The launcher starts the voice session
  again after a stopped or finished task.
  Chinese, Japanese and Korean are counted by character for the early-intent
  threshold (punctuation does not count), so a Chinese speaker can start
  acting before the utterance ends rather than waiting for the final text.
- **True Live with Qwen-Omni-Realtime.**  `freefall live --tray` (Start menu choice 9)
  opens a two-way Qwen realtime voice session with continuous screen frames.
  Speak to give a task, keep speaking to redirect it, and say "stop" to end the
  task.  The same Windows drive safety gate asks before risky or unknown-focus
  actions.  Esc twice or the global `Ctrl+Alt+Shift+Q` stop key ends Live from
  any app; the tray icon offers the same Stop now action.
  `--voice-file WAV --yes-live --reply-timeout SECONDS` exercises the
  same path non-interactively.  Configure `live_provider =
  "qwen:qwen3.8-omni-flash-realtime"` and the DashScope realtime base URL;
  `DASHSCOPE_API_KEY` is required.  Microphone capture uses the bundled
  sounddevice dependency.  Add `--log --runs-dir DIR` to write an opt-in local
  JSONL transcript and timing summary for the Live session; nothing is written
  by default, and the directory may contain spoken text so treat it as private.
  The `live.summary` record also has local `latency` diagnostics:
  `frame_age_ms` (screen capture to model send), `after_act_frame_ms` (end of
  the last successful action to the first newer changed frame), and
  `speech_end_to_reply_ms` / `speech_end_to_action_ms` (only for a turn whose
  server VAD ended before the first reply or tool call). Each has `n`, `p50_ms`,
  `p95_ms` and `max_ms`; they describe local pipeline timing, not total
  provider/network latency. A `speech_end_to_action_ms` value means a tool call
  arrived, not that its action succeeded or ran; `after_act_frame_ms` only
  starts after a successful action (a denied or failed action does not start
  the timer), needs a newer changed frame sample and can be absent. Qwen sends at most the
  officially recommended one image per second and changed frames immediately
  after an action use that same cap.
  After a successful batch of actions, Live briefly waits (at most about 1.25
  seconds, bounded by the current send interval) for a newer changed screen
  frame before returning the tool result. This lets the next model turn see
  the result of its click or typing instead of answering immediately. There
  is no wait for a denied or failed action, and the wait times out rather than
  hanging if the screen does not change.
  `live_provider = "qwen-webrtc:qwen3.8-omni-flash-realtime"` selects the
  WebRTC transport: a real 48 kHz audio track and a screen video track at up to
  2 fps travel over RTP, rather than JPEGs in `input_image_buffer.append`.
  The Windows MSI includes the `webrtc` extra (aiortc/av/numpy and their
  pinned transitive dependencies). The default endpoint is
  `https://cn-beijing.maas.qianwenaiapi.com/api/v1/webrtc/realtime`; override
  it with `base_urls.qwen-webrtc`. Local Windows accessibility queries also
  run for this provider (`ax.query`), so `find` can match the Chinese-named
  Calculator buttons `num7Button`, `plusButton`, `num8Button`,
  `equalButton` and then click them for real.
  In file-driven Live runs, after the opening WAV ends the local host sends a
  20 ms PCM silence chunk every 20 ms while a task is pending, keeping the
  realtime session's audio input alive through confirmation delays and tool
  handling. It also waits for pending tool results before treating an agent
  transcript as the file-mode reply. VAD can split a long TTS sentence into
  several user turns, so prefer one concise sentence for a scripted check.
- **Desktop window for Live.** Start menu **Freefall 桌面** (or `freefall app`,
  alias `desktop`) opens a Chrome/Edge app window with the Live conversation.
  There is no terminal in this path. The window has a consent checkbox for
  sending the screen and microphone to the configured model, an optional
  local-log checkbox, Start/Stop buttons, a transcript and a modal for every
  action confirmation: **允许一次** sends `y` to the same Live process's
  stdin and **拒绝** sends `n`; the existing 60-second safety gate is not
  bypassed. The server binds only to `127.0.0.1`, uses a random per-process
  token on every API request, refuses requests from other origins and never
  returns API keys. Closing the app window stops the Live child through a
  stop file (with a bounded terminate fallback). `--no-window --port N` serves
  the UI without opening the browser. The desktop window is local HTML in a
  dedicated Chromium profile, not a native Skydive-style companion window.
  Its **模型选择** panel offers the Live video/voice model, the task
  planner/actor model, and an optional prolonged-stall escalation model.
  Choosing a value saves it to the config only after validation; changes take
  effect on the next conversation, and the picker is locked while one is
  active. Existing custom model values stay selectable in the same panel.
  **API 密钥** below it accepts DashScope, DeepSeek, Gemini and OpenAI keys
  in password fields. Keys are saved only on this computer, encrypted with
  Windows DPAPI in `%LOCALAPPDATA%\Freefall\api_keys.json` (never the TOML),
  and the page later shows only configured/not configured. Blank fields keep
  the existing key, saving does not return the value, and the inputs and save
  button lock during an active conversation. A saved key is used on the next
  connection in preference to the same environment variable; the original
  environment-variable setup still works when no key is saved in the panel.
- **Built-in browser research.**  `freefall browse "question"` uses installed
  Chrome headlessly, Bing's RSS search, page text extraction and the
  configured model to produce a cited Markdown report (`--json --output PATH`
  are available).  On Windows the normal `freefall run --text` entry point
  detects research requests ("搜索/查资料/调研", "search the web", "look it up")
  and routes them to this workflow.  Chinese/Japanese/Korean questions first
  get a short English keyword query from the configured model.  Search result
  quality varies by query and network; login walls and CAPTCHAs are reported
  as inaccessible sources rather than bypassed.  This is search, read and
  summarize, not an always-on interactive browser.
- **Local status dashboard.**  `freefall dashboard --runs runs --limit 10
  --open` writes a read-only, self-contained HTML page (default
  `DATA_DIR\dashboard.html`) showing the planner, safety checker, Live voice
  provider, safety flags, standing instructions and recent recorded runs.
  It needs no server, contains no API keys or screenshots, and is a snapshot
  rather than a graphical settings editor.  `--output` chooses the file;
  `--runs` and `--limit` choose the history shown.
  `freefall history` and the dashboard also summarise the opt-in Live JSONL
  logs: the spoken request is prefixed `[Live]`, warnings are counted, and
  Live tool calls appear in the commands column.
- **Editable local settings page.** `freefall settings ui` (also
  `freefall settings --config PATH ui --port PORT --no-open`) starts a
  loopback-only HTTP form for every editable scalar setting, including
  `custom_instructions`. It has a per-run CSRF token, is bound to
  `127.0.0.1`, never shows keys/screenshots/transcripts, and validates the
  complete form before atomically replacing the config file. Press Ctrl+C in
  the terminal to stop it and restart a running session after saving. This
  is an optional browser UI; the read-only `dashboard` remains a separate
  command.

This is still a primary-display helper and not
Skydive parity yet: UIA covers the foreground window only, annotations depend
on the planner/tutorial/Live `draw` calls rather than a complete automatic
layer, and there is no native always-on companion or graphical settings
window (the Live desktop window above is a local-browser app; the opt-in
Windows notification-area helper is available with `--tray`; settings are
editable at `http://127.0.0.1:8767` when you start
`freefall settings ui`). The planner's screen watcher is a change
interrupt rather than a live video stream (opt-in Qwen Live is separate).
`Ctrl+Alt+Shift+Q` is the global emergency stop while a CLI task is running.

The session sends `platform: "windows"` in `session.create`, so the brain plans
ctrl shortcuts (`cmd` is the Windows key there), the safety gate confirms
Shift+Delete and checks other combos for risk, and typed text goes through
the Windows shell deny rules.

Coordinates: the client is per-monitor DPI aware (v2), so global points are
physical pixels and every display reports scale 1. Full-screen capture uses
the primary monitor (display 1). At startup, `--private APP` picks the monitor
showing the largest part of the app's topmost visible window. It stays on
that monitor for the session. If you move the app to another monitor, start
a new session there.

## Tests

```
make test-windows      # every decision above, on any OS
make check-windows     # the real backends type-check for x86_64-pc-windows-msvc, warnings denied
make test-clients      # plus the real brain: tests/brain_platform.rs checks ctrl is planned for this client
```

`tests/e2e_windows.rs` runs on a real Windows desktop only (the
`windows-latest` CI job sets `FREEFALL_WINDOWS_E2E=1`): it starts the brain
with a scripted fake model and the fixture app (`src/bin/fixture.rs`: a Name
field, a Password field holding a known secret, a button), binds to the
fixture in Private mode, types into the field and presses the button through
UI Automation, and checks that the fixture saw the press, the secret never
appeared in any tree, every read and frame was the fixture's, a full-screen
frame is a JPEG of the primary display, and the hooks turn the user's Esc
twice into a stop while ignoring the agent's own tagged Esc.

## Windows CI coverage

The [CI workflow](../../.github/workflows/ci.yml) runs Clippy and the Rust
client tests on a Windows runner, then the desktop end-to-end tests against
the fixture app: capture, UI Automation and the hooks. The separate `msi` job
builds the installer, then installs, checks and removes it.

Try the release on your own setup and report differences, especially for
particular apps, Windows versions and display configurations.

## Packaging

`packaging/build-msi.ps1` builds `Freefall-<version>-x64.msi` (WiX 5, pinned):
the release client in `bin\` (added to PATH), the python.org Windows
embeddable Python in `brain\python\` (version and SHA-256 pinned in the
script), the brain and its dependencies next to it, `freefall-brain.cmd`
to start it on loopback, `freefall.cmd` (the **Freefall** Start menu entry)
and **Freefall 桌面** (the `pythonw.exe -I -B -m freefall.cli app` shortcut,
no terminal). Only
`bin\` goes on PATH, so `bin\freefall-brain.cmd` runs the brain launcher one
folder up: `freefall-brain.cmd` (arguments pass through, e.g. `--port 8799`)
and `freefall-windows` both work by name in a new terminal (public #1105).

- **Started by hand.** `freefall-windows` run from a terminal, without
  `--fake`, starts the bundled brain itself when nothing listens at `--brain`
  (public #1213: it used to stop at "connection refused"). It finds the brain
  one folder above its own `bin\` (`brain\python\python.exe`), runs it the
  way `freefall-brain.cmd` does on the `--brain` port, waits up to a minute
  for it to listen, prints its notes (a missing model key, for one), and
  stops it when the run ends; the brain also exits when the client's pipe to
  it closes. If the brain exits before it listens, never listens, or dies
  during the run, the error ends with the brain's own output, one `brain:`
  line each. `--fake` never starts one (it is the Start menu entry's check),
  and a client outside an install adds how to start a brain to "cannot reach
  the brain".

- **The brain proves it is ours.** A brain the client or the Start menu entry
  starts gets a fresh 32-byte owner token in `FREEFALL_OWNER_TOKEN` (the
  entry makes it with the bundled Python). Every client run sends a fresh
  nonce and HMAC-SHA256(token, "freefall owner app\n" + nonce) in
  `session.create` and needs HMAC-SHA256(token, "freefall owner brain\n" +
  nonce) back in `session.created`: the Mac app's handshake. Until then the
  client acts on nothing the brain sends (no command, element table or
  confirmation reply), and without it the run stops with "brain not
  verified" before any frame. The token never crosses the socket. If another
  program (not a Freefall brain) holds the asked port, the client starts its
  brain on the next free one, up to 10 ports on. A brain started by hand
  (`freefall-brain.cmd`, no token) is used as it is, and the run prints
  "brain not verified: this launch did not start the brain".

- **A second launch.** A brain started with a token serves only the
  Freefall that started it. A second Start menu launch, or
  `freefall-windows` in a terminal, while that brain runs is refused by
  it: the client says "another Freefall is running ... Close that Freefall
  first (on Windows, the "Freefall brain" window on the taskbar)" and exits
  3, and the Start menu entry prints "Freefall is already running" at once
  instead of waiting a minute for a second brain that cannot get the port.
  If the first launch's brain window was closed, `freefall-windows` starts
  its own brain with a fresh token.

- **Keys and hosted services.** The brain the client or the Start menu entry
  starts keeps the keys set in the shell (that is where the planner's key
  lives on Windows), but runs with `serve --only-named-hosted`: the safety
  check and speech-to-text use a hosted model only when you named one
  (`decider` / `stt` in the brain's config file, `FREEFALL_DECIDER` /
  `FREEFALL_STT`, or `--decider` / `--stt` to `freefall-brain.cmd`).
  Otherwise the safety check is the offline `local` checker and push to talk
  is off, even with `OPENAI_API_KEY` set, and the brain prints a `note:`
  saying so (public #1250). Every run then prints which hosted services the
  brain sends the screen, text or audio to, from its `session.created`, for
  example `hosted services the brain sends screen, text or audio to:
  Anthropic (planner)`. A self-hosted server is named when its
  `FREEFALL_<VENDOR>_BASE_URL` in this shell is not loopback; an
  OpenAI-compatible server without one is named as "set in the brain's
  config". `freefall-brain.cmd` run by hand does not add the flag.

- **What a user sees.** The installer shows the license, its progress and a
  last page that says where Freefall was installed and that it is in the
  Start menu (WiX's UI extension, pinned to the WiX version). The Start menu
  entry "Freefall" (all users) runs `freefall.cmd`. It first says that this
  local self-build has real Windows actions. It starts the brain in its own minimized window through
  `freefall-brain.cmd`, unless a brain already answers. It waits up to a
  minute for the connection check to pass (`freefall-windows --fake` with no
  task: fake backends, so the check installs no input hooks and captures no
  screen), then asks how to act: 1 Desktop (`--mode drive`), 2 one app in
  front (`--mode drive --private APP`), 3 one app in the background
  (`--mode background --private APP`), 4 annotated guide, 5 dry-run, 6 voice session,
  7 desktop with accessibility (the default is 7), 8 browser research, or
  9 true Live voice (Qwen-Omni-Realtime, continuous screen and microphone).
  Choice 8 asks for a question and runs `freefall.cli browse`, which searches
  with Chrome, reads the top result pages and prints a cited summary; it
  never moves the mouse or types. Choice 4 runs the
  Python CLI in annotated Guide mode: it asks the planner to explain and to
  draw its point, boxes, arrows or step labels in the click-through overlay,
  and refuses clicks and typing. A task that starts like "教我…", "怎么…",
  "如何…" or "teach me…" automatically selects this Guide path even when the
  launcher offered `--live`, so asking for an explanation cannot turn into
  clicks. After an automatic Guide explanation, an interactive terminal asks
  whether to actually do it: only typing `你来` (or `do it`) starts the live
  handoff; every other answer leaves the computer untouched. Choice 7 runs the
  Python CLI path: it reads the foreground window's UI Automation controls
  and then clicks and types, asking the user to type `live` first. Choice 6
  runs the brain's own `freefall.cli run --voice
  --live --yes-live --max-turns 12`: speak one request, DeepSeek
  speech-to-text turns it into text, and the desktop drive loop acts on it.
  The microphone stays open during the task: a later spoken request interrupts
  the current action and becomes the new task, and a spoken "stop" (for
  example 停止) ends the running task. After each task it listens again for
  the next request; close the Freefall
  window to leave the session. Press Esc twice to stop a running task. The
  launcher menu choice is the
  live-run consent; the CLI still asks before dangerous actions. The one-app choices ask for the app's executable name and bring its
  window to the front before starting Drive; every mode asks for a
  time limit (default 180 seconds) and then loops asking for tasks. Real runs
  still wait for the terminal consent gate before the first frame. Close the
  window and start Freefall again to change mode. `cmd.exe` runs both launchers, so no new program ships for them;
  the build writes them with CRLF line ends. Apps and features lists Freefall
  with links to the project and its issues, and removes it.
- **Package check.** Before installing anything, the `msi` CI job and the
  release job run `scripts/ci/check_msi.py tables` on the built MSI. It reads
  the MSI's own database and fails unless it ships `freefall.cmd`, both
  `freefall-brain.cmd` copies, the client, the brain's `python.exe` and
  `LICENSE.txt`, the Start menu entry running `freefall.cmd`, the PATH entry,
  the setup pages and the upgrade code. The v0.2.0 MSI had no launchers, no
  Start menu entry and no setup pages (public #1440, #1462). The same script
  runs locally with msitools: `python3 scripts/ci/check_msi.py tables <msi>`.
- **No Visual C++ runtime needed.** The client links the C runtime in
  (`+crt-static`): a clean Windows has no Visual C++ runtime, and the
  v0.2.0 client needed `VCRUNTIME140.dll`. The CI runners have that runtime,
  so the build checks the client's imports (`check_msi.py imports`) instead.
- **Install check.** The `msi` CI job and the release job run
  `packaging/check-msi.ps1` on the runner after the build. It installs the
  MSI silently and checks the Apps and features entry (name, version,
  publisher, uninstall command), the Start menu entry and its target, the
  installed files, that the installed brain imports, and, with the PATH a
  new terminal gets, that `freefall-brain.cmd` and `freefall-windows` are
  found by name and the brain starts by name. Then it uninstalls
  and checks that the entry, the Start menu entry and the folder are gone.

- **Signed Python.** Windows Smart App Control, which runs only signed or
  reputable code, blocked the unsigned `_asyncio.pyd` and `_overlapped.pyd` of
  the earlier standalone CPython, so the brain could not start (public #810).
  python.org's embeddable Python is signed, and the build fails unless every
  `.exe`, `.dll` and `.pyd` in it has a valid signature from an exact,
  expected signer, matched by certificate thumbprint and common name: the
  Python Software Foundation for everything except `vcruntime140.dll` and
  `vcruntime140_1.dll`, which are Microsoft's: their own signature ("Microsoft
  Windows Software Compatibility Publisher"), or the Windows system catalog's
  ("Microsoft Windows"), which Windows can report instead because it ships the
  same DLLs. The SHA-256 pin on the archive fixes the files themselves. A
  failed check lists every file that did not match.
- **Hash-locked dependencies,** as the macOS DMG does: every dependency is an
  exact pin in `pyproject.toml` (with `pywin32`, mcp's Windows-only
  dependency, under a `sys_platform == 'win32'` marker), installed from
  `scripts/brain-lock-windows.txt` (`python3 scripts/dmg_brain.py lock`
  regenerates it with `uv pip compile --python-platform x86_64-pc-windows-msvc
  --generate-hashes`) with `--require-hashes --no-deps`, wheels only, from
  PyPI only, with `PIP_CONFIG_FILE` set to the null device and no `PIP_*`
  variable from the build machine. The build fails if the lock and the pins
  differ or if pip installed anything that is not an exact pin. The embeddable
  Python has no pip, so a host Python of the same minor version installs into
  its `Lib\site-packages` through a throwaway build venv, and the brain itself
  is built offline (`--no-build-isolation --no-index`) with the locked
  setuptools.
- **Only what the brain runs,** as the macOS DMG does (`PRUNE_SITE` in
  `scripts/dmg_brain.py`). setuptools is left out after the build: its
  unsigned launchers would ship, and its `distutils-precedence.pth` would run
  at every brain start. Of pywin32 only what mcp imports stays: `pywintypes`,
  `win32api`, `win32con` and `win32job` (with `_win32sysloader` and the
  pywintypes DLL). Pythonwin, COM, ISAPI, the service host, the demos, tests,
  headers and the other extension modules are left out. The build, and the
  install check on the installed copy, import these modules and fail if they
  do not load.
- **Still unsigned:** the client and the compiled parts of some dependency
  wheels (cffi, cryptography, msgpack, pillow, pydantic-core, pywin32,
  rpds-py, websockets). The build prints them; Smart App Control judges those
  by reputation.
- **Isolated brain:** `freefall-brain.cmd` runs `python.exe -I -B`, so user
  site-packages, `PYTHONPATH` and `PYTHONUSERBASE` cannot load code into it.
- **No build-machine paths:** the client is built with `--remap-path-prefix`
  for the checkout and the cargo home, pip installs with `--no-compile`,
  `direct_url.json` and the console-script launchers are removed, byte-code is
  compiled once with
  `python -B -m compileall -f -s <stage> -p brain\python --invalidation-mode unchecked-hash`,
  and the build fails if any staged file still names the checkout, the stage
  folder or the cargo home.

It builds a file; it does not sign, upload or publish. The `msi` CI job runs it
on every pull request, with Python 3.13 as the host.

```
pwsh clients/windows/packaging/build-msi.ps1 -HostPython python
```

### 0.3.1 Windows optimization checklist

The Windows build now uses an in-process UI Automation reader (cached comtypes
attributes, bounded TreeWalker traversal that does not trust Chromium's
`IsOffscreen` flag for pruning), native UIA
Invoke/Toggle/Value actions before falling back to pointer clicks, and
per-display physical-pixel coordinate mapping.  The annotation overlay is
excluded from capture, is driven over stdin and covers the virtual desktop.

`freefall ... --privacy-window "Notepad"` (or a process exe stem such as
`notepad.exe`) Windows-only: grabs only the matching top-level window rectangle
and blacks out everything outside it.  `--exclude-app APP` blacks out matching
windows instead.  Missing targets fail closed.  Window matching is by exe stem
or a case-insensitive part of the window title; the screen grab can still
contain another window that overlaps the target rectangle.

On Windows, long typing uses a clipboard round-trip only when the old clipboard
is empty or plain text (default threshold 40 characters; `clipboard_type` and
`clipboard_type_threshold` in the config set it).  Rich clipboard contents are
never replaced.  `freefall.cmd` only starts the legacy brain for modes 1/2/3/5;
Live and Python UIA modes run directly.  The tray Stop command uses the local
`Local\FreefallStop` named event.  The launcher, shortcuts and executable carry
the Freefall icon and 0.3.1 PE version metadata.

### Three-phase Windows build (2026-12-23)

**Phase 1 — small-model speed and accuracy.** `capture/viewport.py` carries an
optional viewport in the frame metadata and the Excel-like coordinate mapper
uses its scale and origin. `capture/roi.py` crops to the foreground window
(with a full-desktop fallback for maximized, system, self or too-large
windows). `brain/reflex.py` adds an Action Reflex hint after a frame-verified
action so Flash does not repeat a successful click. `#N` annotations now reach
the element table in Live and Guide, while Guide still never clicks. Exact
Windows high-frequency phrases are handled by `instant.py` without a model
call and still pass the normal safety gate.

**Phase 2 — conversation and memory.** `live/voice_confirm.py` handles short
affirmative/negative answers on the pending confirmation only; long or fuzzy
utterances cannot confirm. The Routine library saves only successful visible
role/name steps (never raw coordinates or password values) in
`routines.json`, can be recorded from the desktop or
`freefall run --live --text ... --save-routine NAME`, and replays with a
planner fallback when the UI changes. `--capture-backend wgc
--privacy-window APP` uses Windows Graphics Capture for a single window
surface so an occluding window does not hide the target.

**Phase 3 — ready-to-try desktop experience.** The bundled WebView2
floating HUD (`hud.py`, `assets/webview2/`) is topmost and non-activating,
polls state and exposes a close button; disable it with
`FREEFALL_NO_HUD=1`. The desktop Ollama wizard only probes
`127.0.0.1:11434` and switches the task planner, never realtime voice. The
three beginner playground cards only fill the task box and do not auto-run.

Validation: focused three-phase suite, 331 passed in the normal Python 3.13
runtime; WGC occluded-window capture and an installed-build HUD launch were
also checked. Packaging includes the WebView2 DLLs, `hud_host.ps1` and `desktop_host.ps1`,
and prunes unused OpenCV FFmpeg videoio binaries, NumPy test suites and `.pyi`
stubs; a regression test guards the package-data entries. Final MSI:
**93,013,981 bytes**, SHA-256
`89E419151EA3C170CABE77CD1B6A9AE04089247A169B166CA5885CC4FCD5FE9B`.
No OSWorld re-run was made.

### Chromium / Windows UIA input fix (2026-12-24)

After real-use feedback that Freefall could not locate the message box in
webpages/dialogs, the Windows UIA reader now exposes `AXEdit` controls (they
were missing from `ACTIONABLE`, the live text resolver and the safety gate's
text-input roles), carries `HelpText` as the accessible name for unlabelled
edits, and keeps descendants that Chromium marks `IsOffscreen` while still
bounding depth and node count. On a real Chrome test page the element table
now includes `edit "想说的话"`, `edit "搜索内容"` and `button "发送"`; without
the fix Chrome could expose only 15–17 chrome/root nodes and none of its
page inputs. Full Python suite passes after also removing a duplicate server
routine acknowledgement and making two old platform-specific test assumptions
portable.

### Live freehand paint and visible tool trace (2026-12-26)

Real-use feedback after a Skydive-style “draw a car” request exposed a gap in
the Live toolset. `draw` was an instructional overlay only, and the Live prompt
only had `act` for individual mouse/keyboard commands; it had no reliable way
to send a continuous freehand stroke. Live now exposes `paint(points)`:

- The model supplies 2–80 `[x, y]` points on the same 0–1000 screen grid used
  for clicks. The host rejects booleans, non-finite/out-of-range values and
  paths that collapse to one distinct point, maps the path to the newest
  frame, and sends `move`, `hold mouse left`, `move …`, `release mouse` as one
  `live_act` batch. It uses the normal safety gate and `act_lock`, records
  denials, sets `last_act_t`, and waits for the post-action frame just like
  `act`. The prompt directs the model to choose a pen/brush/colour first with
  `act`; `draw` remains annotation-only and puts no ink in a canvas.
- Every Live tool invocation now emits a compact `live.tool` descriptor with
  name, arguments, success, duration and result. `live_windows` prints it as
  `live: tool …`, which enters the desktop recent-lines buffer (and official
  `--log` telemetry when explicitly enabled); it is a local diagnostic, not
  an extra cloud upload. The default desktop transcript remains the spoken
  user/assistant text.
- Desktop child commands now pass `-X utf8` alongside `-I`. `-I` ignores
  `PYTHONUTF8`/`PYTHONIOENCODING`, which previously made a GBK console emit
  mojibake that the desktop decoded as UTF-8 replacements.
- New `tests/test_live_paint.py` covers grid conversion, validation, exact
  stroke lines, no-frame and denial paths, truncation and trace/dispatch.
  Live tool-name assertions include `paint`, and the desktop test checks the
  UTF-8 flag. Full suite: **5,379 passed, 118 skipped** on Python 3.13 with
  installed runtime dependencies (an earlier collection failure came from
  using test-venv's MCP 2.3; the installed runtime's MCP 1.30 runs it).
  This is unit/integration coverage; no new paid Qwen long task or OSWorld
  run was made for this change.
- Rebuilt and installed this change: MSI **93,013,981 bytes**, SHA-256
  `89E419151EA3C170CABE77CD1B6A9AE04089247A169B166CA5885CC4FCD5FE9B`,
  product code `{92B88CA9-F681-4F96-8974-75B16473807E}`. The previous
  `{D6E26BAE-F64B-4686-90C1-704FA5385E18}` uninstalled with rc 0 and the new
  MSI installed with rc 0. Installed `live/agent.py` SHA-256 matches source;
  its `TOOLS` list exposes `paint`, and `install/desktop` carry the matching
  `live.tool` and `-X utf8` changes.
