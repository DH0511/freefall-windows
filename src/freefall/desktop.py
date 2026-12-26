"""Local desktop window for Freefall Live.

The bundled Python intentionally stays small (it has no Tk/Qt).  A normal
Windows install already has a browser, so the desktop window is a loopback
HTTP app opened in its own Chromium app window with a dedicated profile.
There is no terminal and no public network listener; the browser and the Live
child still talk to the configured model through the existing Live code.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


CONFIRM_SECONDS = 60.0
_PROMPT_SUFFIX = "[y/N] "
_ACTIVE = {"starting", "live", "stopping"}

# The picker is deliberately curated instead of scraping a live catalogue on
# every page load: changing the brain's model must stay quick and must work
# offline.  A value already in the user's config is added by the page even if
# it is not in this list, so hand-written/custom provider specs stay editable.
MODEL_CHOICES: dict[str, list[dict[str, str]]] = {
    "live_provider": [
        {
            "value": "qwen-webrtc:qwen3.8-omni-flash-realtime",
            "label": "Qwen3.8-Omni-Flash · 实时视频",
            "hint": "WebRTC 连续画面 + 语音（推荐）",
        },
        {
            "value": "qwen:qwen3.8-omni-flash-realtime",
            "label": "Qwen3.8-Omni-Flash · 实时语音",
            "hint": "WebSocket；屏幕变化时发送截图",
        },
    ],
    "provider": [
        {
            "value": "openai-compatible:qwen3.8-flash",
            "label": "Qwen3.8-Flash",
            "hint": "反应快，适合日常操作",
        },
        {
            "value": "openai-compatible:qwen3.8-max-0902",
            "label": "Qwen3.8-Max",
            "hint": "更聪明，适合复杂任务",
        },
        {
            "value": "openai-compatible:qwen4-max",
            "label": "Qwen4-Max",
            "hint": "新一代旗舰，较慢",
        },
    ],
    "escalation_provider": [
        {
            "value": "",
            "label": "不自动升级",
            "hint": "始终使用上面的任务模型",
        },
        {
            "value": "openai-compatible:qwen3.8-max-0902",
            "label": "Qwen3.8-Max",
            "hint": "任务连续卡住时自动换用强模型",
        },
        {
            "value": "openai-compatible:qwen4-max",
            "label": "Qwen4-Max",
            "hint": "任务连续卡住时升级到旗舰模型",
        },
    ],
}

# Password fields for the providers used by the default Qwen setup.  The
# window never receives the key back: the snapshot only contains booleans
# saying whether a key is configured.  The values go to the per-user
# protected store (Windows DPAPI), not to config.toml.
API_KEY_FIELDS: list[dict[str, str]] = [
    {
        "vendor": "dashscope",
        "env": "DASHSCOPE_API_KEY",
        "label": "通义千问 / DashScope",
        "hint": "实时视频 / 语音与 Qwen 任务模型",
    },
    {
        "vendor": "deepseek",
        "env": "DEEPSEEK_API_KEY",
        "label": "DeepSeek",
        "hint": "安全判断与语音转写",
    },
    {
        "vendor": "gemini",
        "env": "GEMINI_API_KEY",
        "label": "Gemini",
        "hint": "屏幕控件定位",
    },
    {
        "vendor": "openai",
        "env": "OPENAI_API_KEY",
        "label": "OpenAI",
        "hint": "OpenAI 模型（可选）",
    },
]


def _config_summary(config_path: str | None) -> tuple[dict[str, Any], str]:
    """Only non-secret display fields; never return key names or values."""
    from .settings import effective_settings

    cfg, where = effective_settings(config_path)
    return {
        "provider": str(cfg.provider),
        "live_provider": str(cfg.live_provider),
        "escalation_provider": str(cfg.escalation_provider),
        "stt": str(cfg.stt),
        "confirmations": bool(cfg.confirmations),
        "safety_checks": bool(cfg.safety_checks),
        "risk_check": str(cfg.risk_check),
        "max_edge": int(cfg.max_edge),
        "data_dir": str(cfg.data_dir),
        "api_keys": {row["vendor"]: bool(cfg.api_key(row["vendor"])) for row in API_KEY_FIELDS},
    }, where


def _strip_confirm_prompt(prompt: str) -> str:
    """The human-readable part of terminal_confirm's stdout prompt."""
    text = prompt.strip()
    if text.startswith("[confirm]"):
        text = text[len("[confirm]") :].strip()
    if text.endswith("[y/N]"):
        text = text[: -len("[y/N]")].rstrip()
    return text


def list_desktop_windows() -> list[dict[str, str]]:
    """Visible, titled top-level windows that a task may target (name only)."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
        ]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        out: list[dict[str, str]] = []
        seen: set[str] = set()

        def each(hwnd: int, _lparam: int) -> bool:
            try:
                if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                    return True
                n = int(user32.GetWindowTextLengthW(hwnd))
                if n <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                title = buf.value.strip()
                if not title or title == "Freefall 桌面":
                    return True
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                exe = ""
                hp = kernel32.OpenProcess(0x1000, False, pid.value)
                if hp:
                    try:
                        pbuf = ctypes.create_unicode_buffer(1024)
                        size = wintypes.DWORD(len(pbuf))
                        if kernel32.QueryFullProcessImageNameW(hp, 0, pbuf, ctypes.byref(size)):
                            exe = Path(pbuf.value).stem
                    finally:
                        kernel32.CloseHandle(hp)
                key = (exe + "\0" + title).lower()
                if key in seen:
                    return True
                seen.add(key)
                out.append({"exe": exe, "title": title[:240]})
            except Exception:
                pass
            return True

        cb = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(each)
        user32.EnumWindows(cb, 0)
        return out
    except Exception:
        return []


class DesktopController:
    """Own one Live child process and the small state machine shown in the UI.

    stdout is read one character at a time on purpose: a confirmation prompt
    ends in ``[y/N] `` with *no newline*, so a getline() reader would deadlock.
    The confirmation itself is still answered through the child's stdin, which
    means the existing safety gate (including its 60-second timeout) remains
    the only path to ``y``.
    """

    def __init__(
        self,
        config_path: str | None = None,
        *,
        child_argv: list[str] | None = None,
        stop_file: str | Path | None = None,
        manage_focus: bool | None = None,
    ) -> None:
        self.config_path = str(config_path) if config_path else None
        self._child_argv = list(child_argv) if child_argv is not None else None
        self._manage_focus = (child_argv is None) if manage_focus is None else bool(manage_focus)
        self._fixed_stop_file = Path(stop_file) if stop_file else None
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[str] | None = None
        self._reader: threading.Thread | None = None
        self._phase = "idle"
        self._status = "点「开始实时对话」，然后直接说话。"
        self._error = ""
        self._transcript: list[dict[str, str]] = []
        self._confirm: dict[str, Any] | None = None
        self._recent: list[str] = []
        self._session_started: float | None = None
        self._stop_file: Path | None = None
        self._target_hwnd: int | None = None
        self._logged = False
        self._mode = "live"
        self._input_jsonl: Path | None = None
        self._privacy_window = ""
        self._config_error = ""
        try:
            self._config, self._config_path_shown = _config_summary(self.config_path)
        except Exception as exc:
            self._config = {}
            self._config_path_shown = self.config_path or ""
            self._config_error = f"{type(exc).__name__}: {exc}"
            self._phase = "error"
            self._error = f"配置读取失败：{self._config_error}"
            self._status = self._error
        self._routine_file = (
            Path(self._config.get("data_dir") or (Path.home() / ".freefall")) / "routines.json"
        )
        self._demo_recorder: Any = None

    # ------------------------------------------------------------------
    # harmless reads
    # ------------------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = time.time()
            if self._confirm is not None and now >= self._confirm["deadline"]:
                self._confirm = None
                self._append_system("确认已超时（60 秒），这一步没有执行。")
                self._status = "确认超时，这一步不会执行。"
            confirm = None
            if self._confirm is not None:
                confirm = {k: v for k, v in self._confirm.items() if k != "target_hwnd"}
                confirm["seconds_left"] = max(0, int(confirm["deadline"] - now + 0.999))
            try:
                from .skills import listing as routine_listing

                routines = routine_listing(self._routine_file, include_meta=True)
            except Exception:
                routines = []
            demo = None
            if self._demo_recorder is not None and getattr(self._demo_recorder, "active", False):
                demo = {
                    "name": self._demo_recorder.name,
                    "steps": self._demo_recorder.step_count(),
                    "preview": self._demo_recorder.preview_labels(),
                    "parameterize_input": self._demo_recorder.parameterize_input,
                }
            return {
                "phase": self._phase,
                "status": self._status,
                "error": self._error,
                "transcript": [dict(m) for m in self._transcript],
                "confirm": confirm,
                "config": dict(self._config),
                "model_choices": MODEL_CHOICES,
                "api_key_fields": API_KEY_FIELDS,
                "config_path": self._config_path_shown,
                "config_error": self._config_error,
                "logged": self._logged,
                "mode": self._mode,
                "elapsed": (
                    int(max(0.0, now - self._session_started)) if self._session_started else 0
                ),
                "recent": self._recent[-10:],
                "routines": routines,
                "demo_recording": demo,
            }

    # ------------------------------------------------------------------
    # commands: start / answer confirmation / stop
    # ------------------------------------------------------------------
    def start(
        self,
        *,
        consent: bool,
        logged: bool = False,
        mode: str = "live",
        text: str = "",
        privacy_window: str = "",
        save_routine: str = "",
    ) -> tuple[bool, str]:
        with self._lock:
            if self._phase in _ACTIVE:
                return False, "已经有一段实时对话在进行了。"
            if self._config_error:
                return False, self._error
            if not consent:
                return False, "请先勾选「允许发送屏幕和麦克风」，这表示你已经同意本次连接。"
            if mode not in {"live", "drive", "guide", "dry-run"}:
                return False, "不支持这种任务模式。"
            text = str(text or "").strip()
            if mode != "live" and not text:
                return False, "请先输入文字任务。"
            self._transcript = []
            self._recent = []
            self._error = ""
            self._confirm = None
            self._logged = bool(logged)
            self._mode = mode
            self._privacy_window = str(privacy_window or "").strip()
            save_routine = str(save_routine or "").strip() if mode == "drive" else ""
            self._phase = "starting"
            self._status = (
                "正在连接实时模型和屏幕…" if mode == "live" else "正在启动桌面任务…"
            )
            self._session_started = time.time()
            self._stop_file = (
                self._fixed_stop_file
                if self._fixed_stop_file is not None
                else Path(tempfile.gettempdir()) / f"freefall-desktop-{os.getpid()}-{secrets.token_hex(4)}.stop"
            )
            try:
                self._stop_file.unlink()
            except OSError:
                pass
            self._input_jsonl = None
            if mode == "live":
                self._input_jsonl = (
                    Path(tempfile.gettempdir())
                    / f"freefall-desktop-{os.getpid()}-{secrets.token_hex(4)}.jsonl"
                )
                try:
                    self._input_jsonl.write_text("", encoding="utf-8")
                except OSError as exc:
                    self._phase = "error"
                    self._error = f"无法创建文字输入通道：{exc}"
                    self._status = self._error
                    return False, self._error
            command = self._command(
                logged,
                mode=mode,
                text=text,
                privacy_window=self._privacy_window,
                save_routine=save_routine,
            )
            env = os.environ.copy()
            env["PYTHONUTF8"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUNBUFFERED"] = "1"
            try:
                self._proc = subprocess.Popen(
                    command,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    env=env,
                    creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0),
                )
            except OSError as exc:
                self._phase = "error"
                self._error = f"无法启动 Freefall Live 子进程：{exc}"
                self._status = self._error
                self._session_started = None
                return False, self._error
            proc = self._proc
            self._reader = threading.Thread(
                target=self._read_child, args=(proc,), name="freefall-desktop-stdout", daemon=True
            )
            self._reader.start()
        if self._manage_focus:
            try:
                from .act.windows_focus import capture_target_window, yield_desktop_window

                target = capture_target_window()
                with self._lock:
                    self._target_hwnd = target
                yield_desktop_window(target)
            except Exception:
                pass
        return True, ""

    def set_safety(self, enabled: bool) -> tuple[bool, str]:
        """Toggle safety_checks + confirmations + risk_check in the user TOML."""
        with self._lock:
            if self._phase in _ACTIVE:
                return False, "请先停止当前会话，再切换安全开关。"
            target = self.config_path or str(Path.home() / ".config" / "freefall" / "config.toml")
            try:
                from .settings import write_setting

                flag = "true" if enabled else "false"
                write_setting(target, "safety_checks", flag)
                write_setting(target, "confirmations", flag)
                write_setting(target, "risk_check", "mutating" if enabled else "off")
                self._config, self._config_path_shown = _config_summary(self.config_path)
                self._config_error = ""
                if self._phase == "error":
                    self._phase = "idle"
                self._error = ""
                return True, ""
            except Exception as exc:
                return False, f"保存安全开关失败：{exc}"

    def set_api_key(self, env_name: str, value: str) -> tuple[bool, str]:
        """Save one of the offered API keys in the user-protected store.

        Only fixed environment-variable names are accepted.  The snapshot
        exposes configured/not-configured booleans, never the saved value.
        """
        env_name = str(env_name or "")
        allowed = {row["env"] for row in API_KEY_FIELDS}
        if env_name not in allowed:
            return False, "不支持这个 API 密钥设置。"
        value = str(value or "").strip()
        if not value:
            return False, "请输入 API 密钥。"
        if len(value) > 8192 or any(ord(ch) < 33 or ord(ch) == 127 for ch in value):
            return False, "API 密钥格式无效。"
        with self._lock:
            if self._phase in _ACTIVE:
                return False, "请先停止当前会话，再修改 API 密钥。"
            try:
                from .api_keys import set_key

                set_key(env_name, value)
                self._config, self._config_path_shown = _config_summary(self.config_path)
                self._config_error = ""
                if self._phase == "error":
                    self._phase = "idle"
                self._error = ""
                self._status = "API 密钥已保存到这台电脑，下次连接时生效。"
                return True, ""
            except ValueError:
                return False, "API 密钥格式无效。"
            except Exception:
                return False, "无法把 API 密钥保存到这台电脑。"

    def probe_ollama(self) -> dict[str, Any]:
        """Ask the local Ollama daemon which models are already installed."""
        from .ollama_wizard import probe_ollama

        return probe_ollama()

    def connect_ollama(self, model_name: str) -> tuple[bool, str]:
        """Save a discovered local model through the same validated path."""
        from .ollama_wizard import ollama_spec

        try:
            spec = ollama_spec(model_name)
        except ValueError as exc:
            return False, str(exc)
        return self.set_model("provider", spec)

    def set_model(self, field: str, value: str) -> tuple[bool, str]:
        """Persist a model choice without handing arbitrary text to the UI."""
        allowed_fields = ("live_provider", "provider", "escalation_provider")
        field = str(field or "")
        value = str(value or "").strip()
        if field not in allowed_fields:
            return False, "不支持这个模型设置。"
        if not value and field != "escalation_provider":
            return False, "请选择一个模型。"
        if len(value) > 240 or any(ord(ch) < 32 for ch in value):
            return False, "模型名称无效。"
        with self._lock:
            if self._phase in _ACTIVE:
                return False, "请先停止当前会话，再切换模型。"
            try:
                if value:
                    from .config import split_spec
                    vendor, model = split_spec(value)
                    if field == "live_provider":
                        from .live import LIVE_VENDORS as vendors
                    else:
                        from .providers import VENDORS as vendors
                    if vendor not in vendors:
                        return False, f"不支持的模型供应商：{vendor or '空'}"
                    if not model:
                        return False, "模型名不能为空。"
                target = self.config_path or str(Path.home() / ".config" / "freefall" / "config.toml")
                from .settings import write_setting

                write_setting(target, field, value)
                self._config, self._config_path_shown = _config_summary(self.config_path)
                self._config_error = ""
                if self._phase == "error":
                    self._phase = "idle"
                self._error = ""
                self._status = "模型已保存，下次开始对话时生效。"
                return True, ""
            except Exception as exc:
                return False, f"保存模型失败：{exc}"

    def answer_confirm(self, allow: bool) -> tuple[bool, str]:
        with self._lock:
            confirm = self._confirm
            if confirm is None:
                return False, "现在没有等待确认的操作。"
            if time.time() >= confirm["deadline"]:
                self._confirm = None
                return False, "确认已超时，这一步没有执行。"
            proc = self._proc
            if proc is None or proc.stdin is None:
                self._confirm = None
                return False, "会话已经结束。"
            target_hwnd = confirm.get("target_hwnd") or self._target_hwnd
            self._confirm = None
            self._status = "已允许这一步。" if allow else "已拒绝这一步。"
        if allow and self._manage_focus:
            try:
                from .act.windows_focus import yield_desktop_window

                yield_desktop_window(target_hwnd)
            except Exception:
                pass
        with self._lock:
            try:
                proc.stdin.write("y\n" if allow else "n\n")
                proc.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                self._error = f"无法把回答送回 Live：{exc}"
                self._status = self._error
                return False, self._error
            return True, ""

    def stop(self) -> tuple[bool, str]:
        with self._lock:
            proc = self._proc
            if proc is None:
                return False, "现在没有正在进行的实时对话。"
            if self._phase == "stopping":
                return True, ""
            self._phase = "stopping"
            self._status = "正在停止…"
            self._confirm = None
            path = self._stop_file
        if path is not None:
            try:
                path.write_text("stop", encoding="ascii")
            except OSError:
                pass
        if os.name == "nt" and self._child_argv is None:
            try:
                from .act.interrupt_win import signal_stop_event

                signal_stop_event()
            except Exception:
                pass
        threading.Thread(
            target=self._force_stop, args=(proc,), name="freefall-desktop-stop", daemon=True
        ).start()
        return True, ""

    def delete_routine(self, name: str) -> tuple[bool, str]:
        """Remove one validated local routine; the file is never left partial."""
        from .skills import RoutineLibraryError, delete

        try:
            removed = delete(self._routine_file, str(name or "").strip())
        except RoutineLibraryError as exc:
            return False, str(exc)
        return (True, "") if removed else (False, "技能库里没有这个名字。")

    def start_demo_recording(
        self,
        name: str,
        *,
        privacy_window: str = "",
        parameterize_input: bool = True,
        recorder_factory: Any = None,
    ) -> tuple[bool, str]:
        """Begin passive human-demonstration recording ('watch me do it once')."""
        from .demo_recorder import DemoRecorder
        from .skills import RoutineLibraryError, _checked_name

        try:
            checked = _checked_name(name)
        except RoutineLibraryError as exc:
            return False, f"请先输入有效的技能名称：{exc}"
        with self._lock:
            if self._phase in _ACTIVE:
                return False, "请先停止当前任务或对话，再开始人工录制。"
            if self._demo_recorder is not None and getattr(self._demo_recorder, "active", False):
                return False, "已经在录制人工操作了。"
            factory = recorder_factory or DemoRecorder
            rec = factory(
                checked,
                target=str(privacy_window or "").strip() or "Windows desktop",
                parameterize_input=bool(parameterize_input),
            )
            ok, err = rec.start()
            if not ok:
                return False, err
            self._demo_recorder = rec
            self._error = ""
            self._status = f"正在录制示教「{checked}」：请直接在目标软件里点击和输入，做完点「完成录制」。"
        if self._manage_focus:
            try:
                from .act.windows_focus import capture_target_window, yield_desktop_window

                target = capture_target_window()
                yield_desktop_window(target)
            except Exception:
                pass
        return True, ""

    def stop_demo_recording(self, *, save_it: bool = True) -> tuple[bool, str]:
        """Finish or cancel an active human-demonstration recording."""
        from .skills import RoutineLibraryError, save
        from .tasks.routines import RoutineError

        with self._lock:
            rec = self._demo_recorder
            self._demo_recorder = None
        if rec is None:
            return False, "当前没有正在进行的示教录制。"
        if not save_it:
            try:
                rec.cancel()
            except Exception:
                pass
            with self._lock:
                self._status = "已取消人工示教录制。"
            return True, ""
        try:
            routine = rec.finish()
            save(self._routine_file, rec.name, routine)
        except (RoutineError, RoutineLibraryError, ValueError) as exc:
            with self._lock:
                self._error = str(exc)
                self._status = self._error
            return False, str(exc)
        with self._lock:
            self._error = ""
            slot_hint = "（含 {input} 参数槽位）" if routine.has_input_slot else ""
            self._status = f"技能「{rec.name}」已保存（{len(routine.steps)} 步{slot_hint}），点击技能即可回放。"
        return True, ""

    def send_text(self, text: str, *, consent: bool = False) -> tuple[bool, str]:
        """Send a typed message to the live conversation (or start a text task)."""
        text = str(text or "").strip()
        if not text:
            return False, "请先输入要发送的文字。"
        with self._lock:
            if self._mode == "live":
                if self._phase not in _ACTIVE:
                    return False, "实时对话没有在运行。"
                path = self._input_jsonl
                if path is None:
                    return False, "这个模式不支持中途输入。"
                try:
                    with path.open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps({"text": text}, ensure_ascii=False) + "\n")
                except OSError as exc:
                    return False, f"无法把文字送进 Live：{exc}"
                return True, ""
            if self._phase in _ACTIVE:
                return False, "当前任务仍在运行，请先停止或等它结束。"
        return self.start(
            consent=consent, mode=self._mode, text=text, privacy_window=self._privacy_window
        )

    def shutdown(self) -> None:
        """Stop a session (gracefully, then by force) when the window goes away."""
        with self._lock:
            rec, self._demo_recorder = self._demo_recorder, None
            proc = self._proc
        if rec is not None:
            try:
                rec.cancel()
            except Exception:
                pass
        if proc is None:
            return
        self.stop()
        thread = self._reader
        if thread is not None:
            thread.join(timeout=5.5)
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # child process wiring
    # ------------------------------------------------------------------
    def _command(
        self,
        logged: bool,
        *,
        mode: str = "live",
        text: str = "",
        privacy_window: str = "",
        save_routine: str = "",
    ) -> list[str]:
        if self._child_argv is not None:
            return list(self._child_argv)
        if mode in {"drive", "guide", "dry-run"}:
            cmd = [sys.executable, "-I", "-B", "-u", "-X", "utf8", "-m", "freefall.cli", "run"]
            if self.config_path:
                cmd += ["--config", self.config_path]
            if mode == "drive":
                cmd += ["--live", "--yes-live"]
            elif mode == "guide":
                cmd += ["--guide"]
            else:
                cmd += ["--dry-run"]
            if privacy_window:
                cmd += ["--privacy-window", privacy_window]
            cmd += ["--routines-file", str(self._routine_file)]
            if save_routine and mode == "drive":
                cmd += ["--save-routine", save_routine]
            if logged:
                cmd += ["--runs-dir", str(Path.home() / ".freefall" / "runs")]
            cmd += ["--text", text]
            return cmd
        cmd = [
            sys.executable,
            "-I",
            "-B",
            "-u",
            "-X",
            "utf8",
            "-m",
            "freefall.cli",
            "live",
            "--yes-live",
            "--stop-file",
            str(self._stop_file),
        ]
        if self.config_path:
            cmd += ["--config", self.config_path]
        if privacy_window:
            cmd += ["--privacy-window", privacy_window]
        if logged:
            cmd += ["--log"]
        if self._input_jsonl is not None:
            cmd += ["--input-jsonl", str(self._input_jsonl)]
        return cmd

    def _force_stop(self, proc: subprocess.Popen[str]) -> None:
        # live_windows watches the stop file every 0.2 s and should exit via
        # its normal cleanup path.  Only a wedged child gets terminated.
        try:
            proc.wait(timeout=4.0)
        except subprocess.TimeoutExpired:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _append_system(self, text: str) -> None:
        self._transcript.append({"role": "system", "text": text})

    def _handle_line(self, line: str) -> None:
        text = line.rstrip("\r\n").strip()
        if not text:
            return
        with self._lock:
            self._recent.append(text[:1600])
            self._recent = self._recent[-60:]
            if text.startswith("[confirm-resolved]"):
                allowed = "allow" in text.lower()
                target_hwnd = (self._confirm or {}).get("target_hwnd") or self._target_hwnd
                self._confirm = None
                self._status = "语音已允许，正在执行…" if allowed else "语音已取消这一步。"
                if allowed and self._manage_focus and target_hwnd:
                    try:
                        from .act.windows_focus import yield_desktop_window

                        yield_desktop_window(target_hwnd)
                    except Exception:
                        pass
                return
            if text.startswith("You:"):
                body = text[4:].strip()
                if body:
                    self._transcript.append({"role": "user", "text": body})
                return
            if text.startswith("Freefall:"):
                body = text[len("Freefall:") :].strip()
                if body:
                    self._transcript.append({"role": "assistant", "text": body})
                return
            lowered = text.lower()
            if "connected" in lowered and text.startswith("live:"):
                self._phase = "live"
                self._status = (
                    "正在实时对话：直接说话，说「停止」或按两次 Esc 结束。"
                    if self._mode == "live"
                    else "任务正在运行。"
                )
                return
            if self._mode != "live" and self._phase == "starting" and (
                text.startswith("capture:") or text.startswith("turn ") or text.startswith("task #")
            ):
                self._phase = "live"
                self._status = "正在执行任务：按两次 Esc 或点「停止」可随时中断。"
            if text in {"live: stopped", "live: stopped (Ctrl+C)"} or "KILL SWITCH:" in text:
                if self._phase != "stopping":
                    self._phase = "stopping"
                    self._status = "正在停止…"
                return
            if (
                text.startswith("live: could not start:")
                or text.startswith("error:")
                or text.startswith("live: no complete reply")
                or text.startswith("live: audio input ended")
            ):
                self._error = text
                self._status = text
                return
            if "Traceback (most recent call last)" in text:
                self._error = "Live 子进程出现了异常，详情见高级信息。"
                self._status = self._error
            elif self._mode != "live" and not text.startswith("live:"):
                self._transcript.append({"role": "system", "text": text[:2000]})

    def _handle_confirm(self, prompt: str) -> None:
        human = _strip_confirm_prompt(prompt)
        target_hwnd = None
        if self._manage_focus:
            try:
                from .act.windows_focus import capture_target_window

                target_hwnd = capture_target_window()
            except Exception:
                target_hwnd = None
        with self._lock:
            if target_hwnd:
                self._target_hwnd = target_hwnd
            self._confirm = {
                "id": secrets.token_hex(6),
                "text": human or "这一步需要你的确认。",
                "deadline": time.time() + CONFIRM_SECONDS,
                "asked_at": time.time(),
                "target_hwnd": target_hwnd or self._target_hwnd,
            }
            self._status = "有一个操作正在等你确认。"
        if self._manage_focus:
            try:
                from .act.windows_focus import present_desktop_window

                present_desktop_window()
            except Exception:
                pass

    def _read_child(self, proc: subprocess.Popen[str]) -> None:
        stream = proc.stdout
        buf = ""
        try:
            while stream is not None:
                ch = stream.read(1)
                if not ch:
                    break
                buf += ch
                if ch == "\n":
                    line = buf
                    buf = ""
                    self._handle_line(line)
                # The prompt ends in "[y/N] " with a trailing space and no
                # newline; rstrip() would remove that space.
                elif buf.lstrip().startswith("[confirm]") and buf.rstrip().endswith("[y/N]"):
                    prompt = buf
                    buf = ""
                    self._handle_confirm(prompt)
        except Exception as exc:
            with self._lock:
                if self._error == "":
                    self._error = f"读取 Live 输出失败：{exc}"
                    self._status = self._error
        finally:
            if buf.strip():
                self._handle_line(buf)
            try:
                rc = proc.wait()
            except Exception:
                rc = -1
            self._on_exit(proc, rc)

    def _on_exit(self, proc: subprocess.Popen[str], rc: int) -> None:
        with self._lock:
            if self._proc is not proc:
                return
            stopping = self._phase == "stopping"
            error = self._error
            self._proc = None
            self._confirm = None
            self._session_started = None
            self._logged = False
            if self._input_jsonl is not None:
                try:
                    self._input_jsonl.unlink()
                except OSError:
                    pass
                self._input_jsonl = None
            if stopping and rc in (0, 1, 130):
                self._phase = "idle"
                self._status = "已停止。"
                self._error = ""
            elif error:
                self._phase = "error"
                self._status = error
            elif rc == 0:
                self._phase = "idle"
                self._status = (
                    "这次实时对话已结束。可以再次开始。"
                    if self._mode == "live"
                    else "任务已完成。可以继续输入新任务。"
                )
            else:
                self._phase = "error"
                self._error = self._error or f"Live 异常结束（退出码 {rc}）。"
                self._status = self._error
        if self._stop_file is not None:
            try:
                self._stop_file.unlink()
            except OSError:
                pass


# ----------------------------------------------------------------------
# HTTP layer
# ----------------------------------------------------------------------


class DesktopHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], controller: DesktopController) -> None:
        self.controller = controller
        self.token = secrets.token_urlsafe(32)
        self._hud_proc: subprocess.Popen[bytes] | None = None
        self._hud_lock = threading.Lock()
        super().__init__(address, _Handler)

    def start_hud(self) -> tuple[bool, str]:
        """Open (or keep) the native WebView2 heads-up display."""
        with self._hud_lock:
            if self._hud_proc is not None and self._hud_proc.poll() is None:
                return True, ""
            try:
                from .hud import start_hud

                url = f"http://127.0.0.1:{self.server_port}/hud"
                self._hud_proc = start_hud(url)
                return True, ""
            except Exception as exc:
                return False, f"悬浮小窗启动失败：{type(exc).__name__}: {exc}"

    def stop_hud(self) -> None:
        with self._hud_lock:
            proc, self._hud_proc = self._hud_proc, None
        if proc is not None:
            from .hud import stop_hud

            stop_hud(proc)


class _Handler(BaseHTTPRequestHandler):
    server_version = "FreefallDesktop/0.3.1"
    server: DesktopHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
            "connect-src 'self'; img-src 'self' data:",
        )
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code: int, payload: dict[str, Any]) -> None:
        self._send(
            code,
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
        )

    def _authed(self) -> bool:
        got = self.headers.get("X-Freefall-Token", "")
        return hmac.compare_digest(got, self.server.token)

    def _body_json(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return None
        if length < 0 or length > 65536:
            return None
        try:
            obj = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return obj if isinstance(obj, dict) else None

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/":
            page = render_desktop_page(self.server.token).encode("utf-8")
            self._send(200, page, "text/html; charset=utf-8")
            return
        if path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
            return
        if path == "/hud":
            from .hud import render_hud_page

            page = render_hud_page(self.server.token).encode("utf-8")
            self._send(200, page, "text/html; charset=utf-8")
            return
        if path == "/api/state":
            if not self._authed():
                self._json(403, {"error": "Forbidden"})
                return
            self._json(200, self.server.controller.snapshot())
            return
        if path == "/api/windows":
            if not self._authed():
                self._json(403, {"error": "Forbidden"})
                return
            self._json(200, {"windows": list_desktop_windows()})
            return
        if path == "/api/ollama":
            if not self._authed():
                self._json(403, {"error": "Forbidden"})
                return
            self._json(200, self.server.controller.probe_ollama())
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        # Drain the (small) request body before returning 403.  On Windows,
        # closing a socket with an unread body sends RST and the client sees
        # a connection-abort instead of our JSON 403.
        data = self._body_json()
        if not self._authed():
            self._json(403, {"error": "Forbidden"})
            return
        ctrl = self.server.controller
        if data is None:
            self._json(400, {"error": "invalid JSON"})
            return
        if path == "/api/start":
            ok, error = ctrl.start(
                consent=bool(data.get("consent")),
                logged=bool(data.get("log")),
                privacy_window=str(data.get("privacy_window") or ""),
            )
        elif path == "/api/task":
            ok, error = ctrl.start(
                consent=bool(data.get("consent")),
                logged=bool(data.get("log")),
                mode=str(data.get("mode") or "live"),
                text=str(data.get("text") or ""),
                privacy_window=str(data.get("privacy_window") or ""),
                save_routine=str(data.get("save_routine") or ""),
            )
        elif path == "/api/routine/delete":
            ok, error = ctrl.delete_routine(str(data.get("name") or ""))
        elif path == "/api/routine/record/start":
            ok, error = ctrl.start_demo_recording(
                str(data.get("name") or ""),
                privacy_window=str(data.get("privacy_window") or ""),
                parameterize_input=bool(data.get("parameterize_input", True)),
            )
        elif path == "/api/routine/record/stop":
            ok, error = ctrl.stop_demo_recording(save_it=bool(data.get("save", True)))
        elif path == "/api/send_text":
            ok, error = ctrl.send_text(
                str(data.get("text") or ""), consent=bool(data.get("consent"))
            )
        elif path == "/api/confirm":
            ok, error = ctrl.answer_confirm(bool(data.get("allow")))
        elif path == "/api/safety":
            ok, error = ctrl.set_safety(bool(data.get("enabled")))
        elif path == "/api/model":
            ok, error = ctrl.set_model(str(data.get("field") or ""), str(data.get("value") or ""))
        elif path == "/api/key":
            ok, error = ctrl.set_api_key(
                str(data.get("env") or ""), str(data.get("value") or "")
            )
        elif path == "/api/ollama":
            ok, error = ctrl.connect_ollama(str(data.get("model") or ""))
        elif path == "/api/hud":
            ok, error = self.server.start_hud()
        elif path == "/api/stop":
            ok, error = ctrl.stop()
        elif path == "/api/clear":
            snapshot = ctrl.snapshot()
            if snapshot["phase"] in _ACTIVE:
                ok, error = False, "会话进行中时不能清空对话。"
            else:
                with ctrl._lock:  # deliberate: clear is a view operation on the same controller
                    ctrl._transcript = []
                    ctrl._recent = []
                    ctrl._error = ""
                    ctrl._status = "点「开始实时对话」，然后直接说话。"
                ok, error = True, ""
        else:
            self._json(404, {"error": "not found"})
            return
        if not ok:
            self._json(400, {"error": error})
            return
        self._json(200, {"ok": True, "state": ctrl.snapshot()})


def make_desktop_server(controller: DesktopController, port: int = 0) -> DesktopHTTPServer:
    return DesktopHTTPServer(("127.0.0.1", port), controller)


def _find_browser() -> str | None:
    """A Chromium browser for a clean app-style window, never a new shell."""
    override = os.environ.get("FREEFALL_DESKTOP_BROWSER")
    candidates: list[str] = [override] if override else []
    for name in ("chrome.exe", "msedge.exe", "chrome", "msedge", "chromium"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local = os.environ.get("LOCALAPPDATA", "")
    candidates += [
        os.path.join(pf, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(pf86, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(local, "Google", "Chrome", "Application", "chrome.exe") if local else "",
        os.path.join(pf86, "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(pf, "Microsoft", "Edge", "Application", "msedge.exe"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def _launch_browser_window(url: str) -> subprocess.Popen[bytes] | None:
    """Fallback: open the loopback UI in a standalone Chromium --app window."""
    browser = _find_browser()
    if browser is None:
        webbrowser.open(url)
        return None
    profile = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "Freefall" / "DesktopWindow"
    profile.mkdir(parents=True, exist_ok=True)
    args = [
        browser,
        f"--app={url}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-mode",
        "--window-size=480,820",
    ]
    try:
        return subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        webbrowser.open(url)
        return None


def launch_desktop_window(url: str) -> subprocess.Popen[bytes] | None:
    """Open the loopback UI in the bundled native WebView2 host (or fallback browser)."""
    if not os.environ.get("FREEFALL_DESKTOP_BROWSER") and os.environ.get("FREEFALL_NO_WEBVIEW2") != "1":
        try:
            from .hud import desktop_available, start_desktop_host

            if desktop_available():
                return start_desktop_host(url)
        except Exception:
            pass
    return _launch_browser_window(url)


def serve_desktop(
    config_path: str | None = None, port: int = 0, *, open_window: bool = True
) -> int:
    """Run the loopback UI.  Closing its app window stops the Live session."""
    controller = DesktopController(config_path)
    server = make_desktop_server(controller, port)
    url = f"http://127.0.0.1:{server.server_port}/"
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.1},
        name="freefall-desktop-http",
        daemon=True,
    )
    thread.start()
    print(f"Freefall desktop: {url}", flush=True)
    print("Leave this window open.  Close the Freefall window to stop the session.", flush=True)
    if os.environ.get("FREEFALL_NO_HUD") != "1":
        ok, error = server.start_hud()
        if not ok:
            print(f"Freefall desktop: {error}", file=sys.stderr, flush=True)
    stop_event = threading.Event()
    if os.name == "nt":
        try:
            from .config import load_config
            from .tray_win import DesktopWindowToggle, _run as _tray_run

            cfg = load_config(config_path)
            tray = threading.Thread(
                target=_tray_run,
                kwargs={
                    "on_toggle": DesktopWindowToggle(),
                    "on_exit": stop_event.set,
                    "summon_hotkey": cfg.summon_hotkey,
                },
                name="freefall-desktop-tray",
                daemon=True,
            )
            tray.start()
        except Exception as exc:
            # The tray and hotkey are conveniences: the HTTP window still works.
            print(f"Freefall desktop: tray/hotkey unavailable: {exc}", file=sys.stderr, flush=True)
    proc = launch_desktop_window(url) if open_window else None
    try:
        if proc is not None:
            while not stop_event.is_set():
                rc = proc.poll()
                if rc is None:
                    time.sleep(0.25)
                    continue
                if rc == 72 and open_window:
                    # WebView2 runtime unavailable on this OS: seamlessly fall back once.
                    proc = _launch_browser_window(url)
                    if proc is not None:
                        continue
                break
        else:
            # --no-window is useful to inspect/log the local URL.  It is also
            # the fallback if every Chromium browser is missing.
            while thread.is_alive() and not stop_event.is_set():
                time.sleep(0.25)
    except KeyboardInterrupt:
        pass
    finally:
        controller.shutdown()
        server.stop_hud()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)
        if proc is not None and proc.poll() is None:
            proc.terminate()
    return 0


def render_desktop_page(token: str) -> str:
    return _PAGE.replace("__FF_TOKEN__", token)


_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta id="ff-token" name="ff-token" content="__FF_TOKEN__">
<title>Freefall 桌面</title>
<style>
:root{color-scheme:dark;--bg:#0b1018;--panel:#121a26;--panel2:#172233;--line:#26374e;--text:#e8eef7;--muted:#91a3ba;--blue:#5aa7ff;--green:#5fd2a0;--amber:#f0b85a;--red:#ff7d86}
*{box-sizing:border-box}
html,body{margin:0;height:100%}
body{font:15px/1.55 "Segoe UI",system-ui,-apple-system,"Microsoft YaHei",sans-serif;color:var(--text);background:radial-gradient(1100px 600px at 80% -10%,#1c3153 0,transparent 62%),var(--bg);}
button{font:inherit}
.shell{display:grid;grid-template-columns:270px minmax(0,1fr);min-height:100vh}
.rail{padding:28px 24px;border-right:1px solid var(--line);background:rgba(9,14,22,.72);display:flex;flex-direction:column;gap:26px}
.brand{display:flex;align-items:center;gap:12px}.logo{width:43px;height:43px;border-radius:12px;display:grid;place-items:center;font-weight:800;font-size:22px;background:linear-gradient(145deg,#3e8bff,#875dff);box-shadow:0 6px 24px #3e8bff33}.brand h1{font-size:21px;margin:0;letter-spacing:.4px}.brand small{display:block;color:var(--muted);font-size:12px;margin-top:2px}
.lead{font-size:17px;line-height:1.65;color:#d9e3f1;margin:0}
.steps{margin:0;padding-left:20px;color:var(--muted);font-size:13.5px;line-height:1.85}.steps li::marker{color:var(--blue)}
.hintbox{border:1px solid var(--line);border-radius:12px;padding:13px 14px;background:#0f1924;color:var(--muted);font-size:12.5px}.hintbox b{color:#dce8f6;font-weight:600}
.shortcuts{margin-top:auto;font-size:12.5px;color:var(--muted)}kbd{font:12px ui-monospace,Consolas,monospace;background:#1e2a3a;border:1px solid #40516a;border-bottom-width:2px;border-radius:5px;padding:2px 6px;color:#d5e1ef}
.main{padding:32px 42px 34px;max-width:1120px;min-width:0}
.eyebrow{text-transform:uppercase;letter-spacing:.16em;font-size:11px;font-weight:700;color:#73b2ff}
.top{display:flex;justify-content:space-between;gap:24px;align-items:flex-start}
h2#statusTitle{font-size:30px;line-height:1.25;margin:8px 0 8px;font-weight:700;text-wrap:balance}
#statusText{margin:0;color:var(--muted);min-height:24px}
.timer{min-width:92px;text-align:right;font:600 22px ui-monospace,Consolas,monospace;color:#9ab3d3;padding-top:30px}.timer small{font:12px "Segoe UI",sans-serif;color:var(--muted);display:block;letter-spacing:.08em;margin-top:2px}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#6d7e93;margin-right:7px;vertical-align:middle}.phase-live .dot{background:var(--green);box-shadow:0 0 12px var(--green)}.phase-starting .dot,.phase-stopping .dot{background:var(--amber);animation:pulse 1.2s ease-in-out infinite}.phase-error .dot{background:var(--red)}@keyframes pulse{50%{opacity:.35}}
.panel{margin-top:22px;border:1px solid var(--line);border-radius:16px;background:linear-gradient(180deg,#131d2b 0%,#101823 100%);box-shadow:0 18px 44px #00000030;overflow:hidden}
.consent{padding:18px 22px 17px;border-bottom:1px solid var(--line);background:#122132}
.consent label{display:flex;align-items:flex-start;gap:11px;cursor:pointer;font-weight:600;color:#e3edf8}.consent input{margin-top:4px;width:17px;height:17px;accent-color:#50a1ff;flex:none}
.consent .minor{font-weight:400;color:var(--muted);font-size:13px;margin-top:8px}.consent .minor input{width:15px;height:15px;margin-top:2px}
.consent.invalid{outline:2px solid var(--red);outline-offset:-4px;animation:nudge .28s ease 1}@keyframes nudge{50%{transform:translateX(3px)}}
.actions{display:flex;gap:12px;flex-wrap:wrap;align-items:center;padding:19px 22px 21px}
button.primary{border:0;border-radius:11px;padding:12px 25px;color:#fff;font-weight:700;font-size:16px;background:linear-gradient(135deg,#3478f6,#675af5);box-shadow:0 6px 20px #376cb84d;cursor:pointer}button.primary:hover{filter:brightness(1.12)}button.primary:disabled{opacity:.4;filter:saturate(.4);cursor:not-allowed;box-shadow:none}
button.secondary{border:1px solid #38516f;border-radius:11px;padding:11px 20px;color:#d7e5f7;background:#19283a;font-weight:600;cursor:pointer}button.secondary:hover:not(:disabled){background:#203751}button.secondary:disabled{opacity:.35;cursor:not-allowed}
.stealth{font-size:12.5px;color:var(--muted);margin-left:2px}
.banner{margin:0 22px 17px;padding:11px 14px;border-radius:9px;border:1px solid #5a3b3f;background:#321e24;color:#ffc4c8;font-size:13.5px;display:none}.banner.on{display:block}
.sectionhead{display:flex;justify-content:space-between;align-items:center;padding:17px 22px 10px}.sectionhead h3{margin:0;font-size:14px;letter-spacing:.03em}.sectionhead .mini{font-size:12px;color:var(--muted)}
.transcript{min-height:200px;max-height:calc(100vh - 516px);overflow:auto;padding:6px 22px 24px}
.empty{color:#6f849d;font-size:14px;padding:13px 0}
.msg{display:flex;margin:11px 0;gap:11px;align-items:flex-start}.msg .who{flex:none;width:62px;font-size:11px;font-weight:700;letter-spacing:.04em;color:#7da7dc;margin-top:5px;text-transform:uppercase}.msg.assistant .who{color:#8fd8bd}.msg.system .who{color:#c9a666}
.bubble{border:1px solid #2a3a50;border-radius:4px 14px 14px 14px;background:#172334;padding:10px 14px;max-width:78%;white-space:pre-wrap;overflow-wrap:anywhere;font-size:14.5px}.msg.user .bubble{background:#1b2d44;border-color:#2f4b6a}.msg.system .bubble{background:#231d16;border-color:#514326;color:#e8d8b7}
.foot{display:flex;justify-content:space-between;gap:12px;color:#6f8299;font-size:12px;padding:15px 2px 0}.foot code{font:12px Consolas,monospace;color:#a4bad5}
.overlay{position:fixed;inset:0;background:#03070dcc;backdrop-filter:blur(5px);display:flex;align-items:center;justify-content:center;padding:24px;z-index:20}.overlay.hidden{display:none}
.card{width:min(540px,100%);border:1px solid #665532;border-radius:19px;background:#181d26;padding:26px 28px 24px;box-shadow:0 35px 90px #000a;animation:rise .16s ease-out}@keyframes rise{from{transform:translateY(9px);opacity:.6}}
.badge{display:inline-block;font-size:11px;font-weight:800;letter-spacing:.12em;text-transform:uppercase;color:#f0bd6d;background:#3b2e17;border:1px solid #67512a;border-radius:99px;padding:3px 11px}.card h3{font-size:23px;margin:14px 0 8px}.card p{color:var(--muted);margin:0 0 15px;font-size:13.5px}
.confirm-text{background:#101923;border:1px solid #32455d;border-radius:10px;padding:15px 16px;white-space:pre-wrap;overflow-wrap:anywhere;font-size:15px;line-height:1.6}
.cardbtns{display:flex;gap:11px;margin-top:19px}.allow{border:0;border-radius:10px;background:#2f9b74;color:#fff;font-weight:700;padding:11px 21px;cursor:pointer;font-size:15px}.deny{border:1px solid #4f5a6b;border-radius:10px;background:#222b39;color:#d8e1ec;font-weight:600;padding:11px 20px;cursor:pointer;font-size:15px}.allow:disabled,.deny:disabled{opacity:.5}.count{color:#a6b6cb;font-size:13px;margin-left:auto;align-self:center}
.modes{display:flex;gap:8px;flex-wrap:wrap;margin:17px 0 4px}.mode{border:1px solid #2e425c;border-radius:9px;padding:7px 10px;background:#111c2b;color:var(--muted);font-size:12.5px;cursor:pointer}.mode.on{border-color:#4b91f7;background:#1b3150;color:#eaf3ff}.mode input{display:none}.hudrow{display:flex;justify-content:flex-end;gap:8px;flex-wrap:wrap;margin:-4px 0 0}.hudrow button{padding:6px 12px;font-size:12.5px}.hudrow button.active{border-color:#4b91f7;background:#1b3150;color:#eaf3ff}
.scope{display:flex;gap:8px;align-items:center;padding:12px 22px 0;color:var(--muted);font-size:12.5px}.scope select{max-width:260px;background:#172233;color:var(--text);border:1px solid #344861;border-radius:7px;padding:5px 8px}
.modelpanel{margin-top:16px;border:1px solid #294464;border-radius:16px;background:linear-gradient(135deg,#12243a,#111a28);box-shadow:0 16px 38px #00000022;overflow:hidden}
.modelhead{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;padding:14px 22px 0}.modelhead .eyebrow{color:#9ac9ff}.modelhead h3{font-size:14px;margin:0}.modelhead .mini{font-size:12px;color:var(--muted)}
.modelgrid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:11px;padding:11px 22px 16px}
.modelfield{display:flex;flex-direction:column;gap:4px;min-width:0;font-size:11.5px;color:#8fa8c3;letter-spacing:.02em}
.modelfield select{width:100%;min-width:0;background:#0d1b2a;color:#deebfb;border:1px solid #365677;border-radius:8px;padding:7px 8px;font:13px "Segoe UI",sans-serif;cursor:pointer}
.modelfield select:hover:not(:disabled){border-color:#5796df}.modelfield select:disabled{opacity:.55;cursor:not-allowed}
.modelfield .mhint{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-height:16px;color:#7f97b0}
.keypanel{margin-top:14px;border-color:#35506b;background:linear-gradient(135deg,#111c2b,#101823)}
.keyinput{width:100%;min-width:0;background:#0d1b2a;color:#deebfb;border:1px solid #365677;border-radius:8px;padding:7px 8px;font:13px "Segoe UI",sans-serif}
.keyinput::placeholder{color:#5f7895}.keyinput:focus{outline:2px solid #5796df;outline-offset:1px}.keyinput:disabled{opacity:.55}
.keyactions{display:flex;gap:12px;align-items:center;padding:0 22px 16px}.keyactions .secondary{padding:8px 14px;font-size:13px}
.composer{display:flex;gap:8px;padding:0 22px 18px}.composer input{flex:1;min-width:0;border:1px solid #344861;border-radius:9px;padding:10px 12px;background:#0e1826;color:var(--text);font:inherit}.composer button{padding:9px 15px;font-size:13px}
.playground{margin:14px 0 0;border:1px solid #31513f;border-radius:14px;background:linear-gradient(135deg,#10251d,#111a24);padding:12px 18px}.playground summary{cursor:pointer;font-weight:700;color:#c9f5da}.playground .mini{display:block;margin:6px 0 10px;color:var(--muted);font-size:12px}.playground .quests{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}.playground button{border:1px solid #3f7359;border-radius:9px;background:#173326;color:#dff7e9;padding:9px 11px;text-align:left;cursor:pointer;font:12.5px inherit}.playground button:hover{border-color:#72d6a3}.playground button b{display:block;color:#7de1ad;font-size:11px;margin-bottom:3px}
.ollamachoices{display:flex;flex-wrap:wrap;gap:8px;padding:0 22px 16px}.ollamachoices button{border:1px solid #3b6a88;border-radius:8px;background:#122638;color:#d8edf9;padding:7px 11px;cursor:pointer;font:12px "Segoe UI",sans-serif}.ollamachoices button:hover{border-color:#70b7dd}
.routinelist{display:flex;flex-direction:column;gap:8px;padding:10px 22px 12px}.routinerow{display:flex;gap:8px;flex-wrap:wrap;align-items:center}.routinerow .slotinput{width:155px;background:#0d1b2a;color:#deebfb;border:1px solid #365677;border-radius:8px;padding:7px 9px;font:12.5px "Segoe UI",sans-serif}
.demobar{display:flex;gap:10px;flex-wrap:wrap;align-items:center;padding:0 22px 14px}.demobar .recbtn{border-color:#4b795e;background:#153126;color:#c9f5da}.demobar .recbtn:hover:not(:disabled){background:#1c4132}.demostatus{font-size:12px;color:#8fd8bd}
body.docked .shell{grid-template-columns:1fr}body.docked .rail{display:none}body.docked .main{padding:18px 16px 24px}body.docked h2#statusTitle{font-size:22px}body.docked .modelgrid{grid-template-columns:1fr}body.docked .playground .quests{grid-template-columns:1fr}
@media(max-width:760px){.shell{grid-template-columns:1fr}.rail{border-right:0;border-bottom:1px solid var(--line);padding:18px 22px;gap:12px}.steps,.hintbox,.shortcuts{display:none}.main{padding:22px 18px}.top{gap:10px}h2#statusTitle{font-size:24px}.timer{display:none}.transcript{max-height:46vh}.modelgrid{grid-template-columns:1fr}}
</style>
</head>
<body>
<div class="shell">
  <aside class="rail">
    <div class="brand"><div class="logo">F</div><div><h1>Freefall</h1><small>桌面版 · 自建</small></div></div>
    <p class="lead">让 AI 看见屏幕，听懂你的话，替你动手。</p>
    <ol class="steps">
      <li>点「开始实时对话」并允许本次连接。</li>
      <li>直接说出你想做的事。</li>
      <li id="stepSafety">要按键、输入或执行敏感操作前，这里会先问你。</li>
    </ol>
    <div class="hintbox"><b>安全停手</b><br>按两次 <kbd>Esc</kbd>，或随时按 <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>Q</kbd>。<br>也可以点红色「停止」。</div>
    <div class="shortcuts">关闭这个窗口也会停止实时会话。</div>
  </aside>
  <main class="main">
    <div class="top">
      <div><div class="eyebrow" id="modeEyebrow">实时语音 + 屏幕</div><h2 id="statusTitle"><span class="dot"></span>待命</h2><p id="statusText">正在准备…</p></div>
      <div class="timer"><span id="timer">00:00</span><small>本次对话</small></div>
    </div>
    <div class="modes" role="radiogroup" aria-label="任务模式">
      <label class="mode on"><input type="radio" name="mode" value="live" checked>实时语音 + 屏幕</label>
      <label class="mode"><input type="radio" name="mode" value="drive">自动操作</label>
      <label class="mode"><input type="radio" name="mode" value="guide">屏幕画框教学</label>
      <label class="mode"><input type="radio" name="mode" value="dry-run">仅规划预演</label>
    </div>
    <div class="hudrow"><button class="secondary" id="dockButton" type="button" title="切换右侧窄栏停靠模式，边看目标软件边指挥">窄栏停靠</button><button class="secondary" id="trayHideButton" type="button" title="最小化收进系统托盘，按 Ctrl+Shift+Space 随时呼出">收进托盘</button><button class="secondary" id="hudButton" type="button" title="原生 WebView2 悬浮小窗：不抢焦点，始终显示当前步骤">打开悬浮小窗</button></div>
    <details class="playground"><summary>新手游乐场 · 点一个任务试试看</summary><span class="mini">不会自动执行：点击只会把任务放进下面的输入框；确认好再按“发送文字”或点“开始实时对话”。确认弹窗和急停照常生效。</span><div class="quests"><button type="button" data-task="打开计算器，计算 7 加 8，告诉我结果。"><b>关卡 1 · 算术</b>打开计算器算 7 + 8</button><button type="button" data-task="打开记事本，输入“你好，Freefall”，不要保存。"><b>关卡 2 · 输入</b>在记事本里写一句话</button><button type="button" data-task="打开文件资源管理器，看看当前文件夹里有什么。"><b>关卡 3 · 观察</b>打开资源管理器看一看</button></div></details>
    <section class="modelpanel" aria-labelledby="modelTitle">
      <div class="modelhead"><span class="eyebrow">MODEL</span><h3 id="modelTitle">模型选择</h3><span class="mini">选好立即保存 · 下次开始对话时生效 · 对话中不能切换</span></div>
      <div class="modelgrid">
        <label class="modelfield" for="liveModelPick">实时视频 / 语音<select id="liveModelPick" class="modelpick" data-field="live_provider" aria-label="实时模型"></select><span class="mhint" id="liveModelHint"></span></label>
        <label class="modelfield" for="taskModelPick">任务规划 / 自动操作<select id="taskModelPick" class="modelpick" data-field="provider" aria-label="任务规划模型"></select><span class="mhint" id="taskModelHint"></span></label>
        <label class="modelfield" for="escalationModelPick">连续卡住时自动升级<select id="escalationModelPick" class="modelpick" data-field="escalation_provider" aria-label="难题升级模型"></select><span class="mhint" id="escalationModelHint"></span></label>
      </div>
    </section>
    <section class="modelpanel ollamapanel" aria-labelledby="ollamaTitle">
      <div class="modelhead"><span class="eyebrow">LOCAL</span><h3 id="ollamaTitle">Ollama 本地模型 · 一键接入</h3><span class="mini">只查本机 127.0.0.1:11434 · 不下载模型 · 只替换任务规划模型，实时语音仍用 Qwen</span></div>
      <div class="keyactions"><button class="secondary" id="ollamaProbe" type="button">检查本机 Ollama</button><span class="mini" id="ollamaStatus" aria-live="polite">先装好并打开 Ollama，再点检查。</span></div>
      <div class="ollamachoices" id="ollamaChoices"></div>
    </section>
    <section class="modelpanel keypanel" aria-labelledby="apiKeyTitle">
      <div class="modelhead"><span class="eyebrow">API</span><h3 id="apiKeyTitle">API 密钥</h3><span class="mini">只保存在这台电脑（Windows 加密） · 留空不改 · 对话中不能修改</span></div>
      <div class="modelgrid">
        <label class="modelfield" for="key_dashscope">通义千问 / DashScope<input id="key_dashscope" class="keyinput" data-env="DASHSCOPE_API_KEY" data-vendor="dashscope" type="password" autocomplete="new-password" placeholder="粘贴 API Key" spellcheck="false"><span class="mhint" id="keyHint_dashscope">未配置</span></label>
        <label class="modelfield" for="key_deepseek">DeepSeek<input id="key_deepseek" class="keyinput" data-env="DEEPSEEK_API_KEY" data-vendor="deepseek" type="password" autocomplete="new-password" placeholder="粘贴 API Key" spellcheck="false"><span class="mhint" id="keyHint_deepseek">未配置</span></label>
        <label class="modelfield" for="key_gemini">Gemini<input id="key_gemini" class="keyinput" data-env="GEMINI_API_KEY" data-vendor="gemini" type="password" autocomplete="new-password" placeholder="粘贴 API Key" spellcheck="false"><span class="mhint" id="keyHint_gemini">未配置</span></label>
        <label class="modelfield" for="key_openai">OpenAI<input id="key_openai" class="keyinput" data-env="OPENAI_API_KEY" data-vendor="openai" type="password" autocomplete="new-password" placeholder="粘贴 API Key" spellcheck="false"><span class="mhint" id="keyHint_openai">未配置</span></label>
      </div>
      <div class="keyactions"><button class="secondary" id="saveApiKeys" type="button">保存 API 密钥</button><span class="mini" id="keySaveState" aria-live="polite"></span></div>
    </section>
    <section class="modelpanel routinepanel" aria-labelledby="routineTitle">
      <div class="modelhead"><span class="eyebrow">ROUTINES</span><h3 id="routineTitle">Routine 技能库 · 做一遍就学会</h3><span class="mini">支持人工示教录制与 {input} 参数槽位 · 小模型 0 失误回放</span></div>
      <div id="routineList" class="routinelist"></div>
      <div class="keyactions" style="flex-wrap:wrap"><label><input type="checkbox" id="saveRoutine"> 自动操作完成后存为技能</label><input id="routineName" class="keyinput" style="max-width:240px" type="text" maxlength="80" autocomplete="off" placeholder="技能名，例如：站内搜索"></div>
      <div class="demobar">
        <button class="secondary recbtn" id="recordDemoBtn" type="button">录制我的操作（看我做一遍）</button>
        <button class="allow" id="finishDemoBtn" type="button" style="display:none;padding:8px 15px;font-size:13px">完成并保存技能</button>
        <button class="secondary" id="cancelDemoBtn" type="button" style="display:none;padding:8px 14px;font-size:13px">取消录制</button>
        <label class="mini" style="display:flex;align-items:center;gap:5px;cursor:pointer"><input type="checkbox" id="demoParam" checked> 输入设为 <code>{input}</code> 参数</label>
        <span class="demostatus" id="demoStatus" aria-live="polite"></span>
      </div>
    </section>
    <section class="panel" aria-label="开始实时对话">
      <div class="scope"><label for="privacy">操作窗口</label><select id="privacy"><option value="">整个屏幕</option></select></div>
      <div class="consent" id="consentBox">
        <label><input type="checkbox" id="consent" checked><span>允许把<strong>屏幕画面</strong>和<strong>麦克风声音</strong>发送给已配置的实时模型 <span id="liveProvider"></span>，用于本次对话。</span></label>
        <label class="minor"><input type="checkbox" id="noSafety"><span><strong>免确认直跑</strong>：关闭全部安全询问弹窗与动作拦截（按两次 Esc 仍可随时急停）</span></label>
        <label class="minor"><input type="checkbox" id="logsave"><span>在电脑上保存本次对话的 JSON 记录（默认关闭）</span></label>
      </div>
      <div class="actions">
        <button class="primary" id="start" type="button">开始实时对话</button>
        <button class="secondary" id="stop" type="button">停止</button>
        <span class="stealth">全程实时听你说话，屏幕有变化就会看见。</span>
      </div>
      <div id="errorBox" class="banner" role="alert"></div>
      <div class="composer"><input id="taskText" type="text" placeholder="输入文字任务；实时模式中可在对话时补充一句话" autocomplete="off"><button class="secondary" id="sendTask" type="button">发送文字</button></div>
    </section>
    <section class="panel">
      <div class="sectionhead"><h3>对话</h3><span class="mini">你说的话会显示在这里</span></div>
      <div id="transcript" class="transcript" aria-live="polite"></div>
    </section>
    <div class="foot"><span>热键：<kbd>Ctrl+Shift+Space</kbd> 显隐 · <kbd>Esc</kbd>×2 急停</span><span>配置：<code id="cfg">…</code></span></div>
  </main>
</div>
<div id="confirmOverlay" class="overlay hidden">
  <div class="card" role="alertdialog" aria-modal="true" aria-labelledby="confirmTitle">
    <span class="badge">需要你确认</span><h3 id="confirmTitle">要执行这一步吗？</h3>
    <p>Freefall 想在你的电脑上做这件事。你同意后它才会执行。</p>
    <div class="confirm-text" id="confirmText"></div>
    <div class="cardbtns"><button class="allow" id="allow" type="button">允许一次</button><button class="deny" id="deny" type="button">拒绝</button><span class="count" id="count"></span></div>
  </div>
</div>
<div id="closeOverlay" class="overlay hidden">
  <div class="card" role="dialog" aria-modal="true" aria-labelledby="closeTitle">
    <span class="badge">关闭窗口</span><h3 id="closeTitle">要最小化到托盘，还是彻底退出？</h3>
    <p>收进系统托盘后，Freefall 会保持待命，随时可按 <kbd>Ctrl+Shift+Space</kbd> 或点击托盘图标秒级呼出。</p>
    <label class="minor" style="display:flex;align-items:center;gap:8px;color:var(--muted);font-size:13px;cursor:pointer"><input type="checkbox" id="rememberClose"> 记住我的选择（下次点 × 直接执行）</label>
    <div class="cardbtns"><button class="allow" id="closeToTray" type="button">最小化到托盘</button><button class="deny" id="closeExit" type="button">彻底退出</button><button class="secondary" id="closeCancel" type="button">取消</button></div>
  </div>
</div>
<script>
const TOKEN = document.getElementById('ff-token').content;
let latest = null;
let busy = false;
let confirmId = '';
function $(id){return document.getElementById(id)}
function fmt(sec){sec=Math.max(0,Math.floor(sec));return String(Math.floor(sec/60)).padStart(2,'0')+':'+String(sec%60).padStart(2,'0')}
async function api(path, opts={}){
 const method=opts.method||'GET'; const headers={'X-Freefall-Token':TOKEN};
 if(opts.body!==undefined){headers['Content-Type']='application/json'}
 const r=await fetch(path,{method,headers,body:opts.body===undefined?undefined:JSON.stringify(opts.body),cache:'no-store'});
 let data=null; try{data=await r.json()}catch(_){}
 if(!r.ok) throw new Error(data&&data.error||('请求失败（'+r.status+'）'));
 return data;
}
function showError(text){$('errorBox').textContent=text||'';$('errorBox').classList.toggle('on',!!text)}
const MODEL_FIELDS=[['liveModelPick','live_provider','liveModelHint'],['taskModelPick','provider','taskModelHint'],['escalationModelPick','escalation_provider','escalationModelHint']];
const KEY_FIELDS=[['key_dashscope','dashscope','keyHint_dashscope'],['key_deepseek','deepseek','keyHint_deepseek'],['key_gemini','gemini','keyHint_gemini'],['key_openai','openai','keyHint_openai']];
function fillModelPicker(s){
 const active=['starting','live','stopping'].includes(s.phase);
 for(const [id,field,hintId] of MODEL_FIELDS){
  const sel=$(id), hint=$(hintId), rows=(s.model_choices&&s.model_choices[field])||[], cur=(s.config&&s.config[field])||'';
  const sig=JSON.stringify(rows);
  if(sel.dataset.sig!==sig){
   sel.innerHTML='';
   for(const row of rows){const o=document.createElement('option');o.value=row.value;o.textContent=row.label||row.value||'不自动升级';o.title=row.hint||'';sel.append(o)}
   sel.dataset.sig=sig;
  }
  if(![...sel.options].some(o=>o.value===cur)){const o=document.createElement('option');o.value=cur;o.textContent=cur||'不自动升级';sel.append(o)}
  sel.value=cur; sel.disabled=active;
  const row=rows.find(r=>r.value===cur);
  hint.textContent=row?(row.hint||''):'当前配置（自定义）';
 }
}
function fillApiKeyState(s){
 const active=['starting','live','stopping'].includes(s.phase);
 const status=(s.config&&s.config.api_keys)||{};
 for(const [id,vendor,hintId] of KEY_FIELDS){$(id).disabled=active;$(hintId).textContent=status[vendor]?'已配置（留空则保持不变）':'未配置'}
 $('saveApiKeys').disabled=active;
}
function render(s){
 latest=s;
 const wasDocked=document.body.classList.contains('docked');
 document.body.className='phase-'+(s.phase||'idle')+(wasDocked?' docked':'');
 const titles={idle:'待命',starting:'正在连接…',live:(s.mode==='live'?'正在实时对话':'正在执行任务'),stopping:'正在停止…',error:'需要注意'};
 $('statusTitle').innerHTML='';
 const dot=document.createElement('span');dot.className='dot';$('statusTitle').append(dot);
 $('statusTitle').append(document.createTextNode(titles[s.phase]||s.phase));
 $('statusText').textContent=s.status||'';
 $('timer').textContent=fmt(s.elapsed||0);
 $('liveProvider').textContent=s.config.live_provider?('('+s.config.live_provider+')'):'';
 $('cfg').textContent=s.config.live_provider||'未配置';
 const active=['starting','live','stopping'].includes(s.phase);
 fillModelPicker(s);
 fillApiKeyState(s);
 {
  const demo=s.demo_recording;
  const box=$('routineList'); if(box){
   const sig=JSON.stringify(s.routines||[])+'|'+active+'|'+!!demo;
   if(box.dataset.sig!==sig){
    box.dataset.sig=sig;
    box.innerHTML='';
    if(!(s.routines||[]).length){const emp=document.createElement('span');emp.className='mini';emp.textContent='还没有保存的技能。填好技能名后可点「录制我的操作」亲手示范一遍。';box.append(emp)}
    for(const r of (s.routines||[])){
     const row=document.createElement('div');row.className='routinerow';
     let slot=null;
     if(r.accepts_input||r.has_input_slot){
      slot=document.createElement('input');slot.type='text';slot.className='slotinput';slot.maxLength=40;
      slot.placeholder=r.has_input_slot?'填入 {input} 参数':'替换输入词（可选）';
     }
     const run=document.createElement('button');run.type='button';run.className='secondary';
     run.textContent=r.name+' · '+r.steps+' 步'+(r.has_input_slot?' · {input}':'');run.disabled=active||!!demo;
     run.addEventListener('click',()=>{
      const arg=slot?slot.value.trim():'';
      if(r.has_input_slot&&!arg){showError('请先在该技能右侧填入 {input} 参数词（不含空格）。');slot.focus();return}
      const inp=document.querySelector('input[name="mode"][value="drive"]');if(inp){inp.checked=true;updateMode()}
      $('taskText').value=arg?('run '+r.name+' '+arg):('run '+r.name);
      $('taskText').focus();$('taskText').scrollIntoView({block:'center',behavior:'smooth'});
     });
     const del=document.createElement('button');del.type='button';del.className='secondary';del.textContent='删除';del.disabled=active||!!demo;
     del.addEventListener('click',async()=>{try{await api('/api/routine/delete',{method:'POST',body:{name:r.name}});showError('')}catch(e){showError(e.message)}refresh(true)});
     if(slot)row.append(run,slot,del);else row.append(run,del);
     box.append(row);
    }
   }
  }
  if($('saveRoutine')){$('saveRoutine').disabled=active||!!demo;$('routineName').disabled=active||!!demo}
  if($('recordDemoBtn')){
   $('recordDemoBtn').style.display=demo?'none':'';
   $('recordDemoBtn').disabled=active;
   $('finishDemoBtn').style.display=demo?'':'none';
   $('cancelDemoBtn').style.display=demo?'':'none';
   $('demoParam').disabled=active||!!demo;
   $('demoStatus').textContent=demo?('录制中（已捕获 '+demo.steps+' 步'+(demo.preview&&demo.preview.length?'：'+demo.preview.join(' → '):'')+'）'):'';
  }
 }
 $('start').disabled=active||!!s.config_error;
 $('stop').disabled=!active;
 $('consent').disabled=active;
 $('noSafety').disabled=active;
 const unrestricted=!!(s.config&&s.config.safety_checks===false);
 $('noSafety').checked=unrestricted;
 const stepEl=$('stepSafety');
 if(stepEl)stepEl.textContent=unrestricted?'已开启免确认直跑：打开应用、点击、输入会直接执行，不再弹窗询问。':'要按键、输入或执行敏感操作前，这里会先问你。';
 $('logsave').disabled=active;
 showError(s.error||s.config_error||'');
 const box=$('transcript');box.innerHTML='';
 if(!s.transcript.length){const e=document.createElement('div');e.className='empty';e.textContent='还没有对话。点「开始实时对话」，然后直接说话。';box.append(e)}
 else for(const m of s.transcript){
   const row=document.createElement('div');row.className='msg '+(m.role||'system');
   const who=document.createElement('span');who.className='who';who.textContent=m.role==='user'?'你':m.role==='assistant'?'Freefall':'提示';
   const bubble=document.createElement('div');bubble.className='bubble';bubble.textContent=m.text;
   row.append(who,bubble);box.append(row);
 }
 const c=s.confirm; $('confirmOverlay').classList.toggle('hidden',!c);
 if(c){
   if(confirmId!==c.id){confirmId=c.id;$('confirmText').textContent=c.text;$('allow').disabled=false;$('deny').disabled=false}
   $('count').textContent='约 '+c.seconds_left+' 秒后自动取消';
 }else confirmId='';
}
async function refresh(force=false){
 if(busy&&!force)return;busy=true;
 try{render(await api('/api/state'))}
 catch(e){if(latest&&latest.phase)showError('桌面界面连接中断：'+e.message)}
 finally{busy=false}
}
const MODE_NAMES={live:'实时语音 + 屏幕',drive:'自动操作',guide:'屏幕画框教学','dry-run':'仅规划预演'};
function currentMode(){const el=document.querySelector('input[name="mode"]:checked');return el?el.value:'live'}
function updateMode(){
 const mode=currentMode();
 $('modeEyebrow').textContent=MODE_NAMES[mode]||MODE_NAMES.live;
 $('start').textContent=mode==='live'?'开始实时对话':'开始任务';
 document.querySelectorAll('.mode').forEach(el=>el.classList.toggle('on',el.querySelector('input').checked));
}
async function loadWindows(){
 try{
  const data=await api('/api/windows'); const sel=$('privacy'), old=sel.value;
  sel.innerHTML=''; const all=document.createElement('option');all.value='';all.textContent='整个屏幕';sel.append(all);
  for(const w of (data.windows||[])){const o=document.createElement('option');o.value=w.exe||'';o.textContent=(w.title||'')+(w.exe?' · '+w.exe:'');sel.append(o)}
  if([...sel.options].some(o=>o.value===old))sel.value=old;
 }catch(_){}
}
document.querySelectorAll('input[name="mode"]').forEach(el=>el.addEventListener('change',updateMode));
 $('taskText').addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();$('sendTask').click()}});
 document.querySelectorAll('.playground [data-task]').forEach(b=>b.addEventListener('click',()=>{ $('taskText').value=b.getAttribute('data-task')||''; $('taskText').focus(); $('taskText').scrollIntoView({block:'center',behavior:'smooth'}); }));
$('start').addEventListener('click',async()=>{
 if(!$('consent').checked){$('consentBox').classList.remove('invalid');void $('consentBox').offsetWidth;$('consentBox').classList.add('invalid');showError('请先勾选允许发送屏幕和麦克风。');return}
 const mode=currentMode(); const text=$('taskText').value.trim();
 if(mode!=='live'&&!text){showError('请在窗口下方的输入框写下文字任务。');$('taskText').focus();return}
 if(mode==='drive'&&$('saveRoutine').checked&&!$('routineName').value.trim()){showError('给要保存的技能起个名字，或取消保存。');$('routineName').focus();return}
 try{
  if(mode==='live')await api('/api/start',{method:'POST',body:{consent:true,log:$('logsave').checked,privacy_window:$('privacy').value}});
  else await api('/api/task',{method:'POST',body:{consent:true,log:$('logsave').checked,mode,text,privacy_window:$('privacy').value,save_routine:mode==='drive'&&$('saveRoutine').checked?$('routineName').value.trim():''}});
 }catch(e){showError(e.message)}
 refresh(true);
});
$('sendTask').addEventListener('click',async()=>{
 const text=$('taskText').value.trim(); if(!text){$('taskText').focus();return}
 const mode=currentMode();
 const active=latest&&['starting','live','stopping'].includes(latest.phase);
 try{
  if(active){await api('/api/send_text',{method:'POST',body:{text}});$('taskText').value='';showError('')}
  else if(mode==='live'){showError('请先点「开始实时对话」，连接后再发送文字。');return}
  else{
   if(!$('consent').checked){$('consentBox').classList.remove('invalid');void $('consentBox').offsetWidth;$('consentBox').classList.add('invalid');showError('请先勾选允许发送屏幕和麦克风。');return}
   if(mode==='drive'&&$('saveRoutine').checked&&!$('routineName').value.trim()){showError('给要保存的技能起个名字，或取消保存。');$('routineName').focus();return}
   await api('/api/task',{method:'POST',body:{consent:true,log:$('logsave').checked,mode,text,privacy_window:$('privacy').value,save_routine:mode==='drive'&&$('saveRoutine').checked?$('routineName').value.trim():''}});$('taskText').value='';showError('');$('saveRoutine').checked=false
  }
 }catch(e){showError(e.message)}
 refresh(true);
});
$('stop').addEventListener('click',async()=>{try{await api('/api/stop',{method:'POST',body:{}})}catch(e){showError(e.message)}refresh(true)});
$('noSafety').addEventListener('change',async()=>{const unrestricted=$('noSafety').checked;try{await api('/api/safety',{method:'POST',body:{enabled:!unrestricted}});showError('')}catch(e){showError(e.message)}refresh(true)});
document.querySelectorAll('.modelpick').forEach(sel=>sel.addEventListener('change',async()=>{
 try{const data=await api('/api/model',{method:'POST',body:{field:sel.dataset.field,value:sel.value}});showError('');if(data.state)render(data.state)}catch(e){showError(e.message);refresh(true)}
}));
$('ollamaProbe').addEventListener('click',async()=>{
 $('ollamaChoices').innerHTML=''; $('ollamaProbe').disabled=true; $('ollamaStatus').textContent='正在检查本机 Ollama…';
 try{
  const d=await api('/api/ollama');
  if(!d.ok){$('ollamaStatus').textContent=d.error||'没有找到本机 Ollama。'; return}
  if(!d.models.length){$('ollamaStatus').textContent='Ollama 在运行，但还没有模型。请拉取带视觉能力的模型（如 qwen3-vl:8b 或 minicpm-v）。'; return}
  const visionSet=new Set(d.vision_models||[]);
  $('ollamaStatus').textContent='发现 '+d.models.length+' 个本地模型（看屏规划请选择带“视觉”标记的模型）：';
  for(const name of d.models){
   const hasVision=visionSet.has(name);
   const b=document.createElement('button'); b.type='button';
   b.textContent=hasVision?(name+' · 视觉'):(name+' · 仅文本');
   if(!hasVision){b.style.opacity='0.6';b.title='该模型不支持传入屏幕截图，仅支持纯文本，建议选择带 VL/Vision 的视觉模型'}
   b.addEventListener('click',async()=>{try{await api('/api/ollama',{method:'POST',body:{model:name}}); $('ollamaStatus').textContent=(hasVision?'已接入本地视觉模型 ':'已保存模型 ')+name+(hasVision?'，下次开始任务时生效。':'（注意：该模型可能不支持看屏幕截图，建议改用 qwen3-vl:8b）。'); refresh(true)}catch(e){$('ollamaStatus').textContent=e.message}});
   $('ollamaChoices').appendChild(b);
  }
 }catch(e){$('ollamaStatus').textContent=e.message}finally{$('ollamaProbe').disabled=false}
});
$('saveApiKeys').addEventListener('click',async()=>{
 const pending=KEY_FIELDS.map(([id])=>({input:$(id),env:$(id).dataset.env,value:$(id).value.trim()})).filter(x=>x.value);
 if(!pending.length){showError('请先在 API 密钥栏里填入密钥。');return}
 $('saveApiKeys').disabled=true;
 try{
  for(const item of pending){await api('/api/key',{method:'POST',body:{env:item.env,value:item.value}});item.input.value=''}
  showError('');$('keySaveState').textContent='已保存（下次连接生效）';await refresh(true)
 }catch(e){showError(e.message);await refresh(true)}
 finally{$('saveApiKeys').disabled=false}
});
$('allow').addEventListener('click',async()=>{ $('allow').disabled=true;$('deny').disabled=true;try{await api('/api/confirm',{method:'POST',body:{allow:true}})}catch(e){showError(e.message)}refresh(true)});
$('deny').addEventListener('click',async()=>{ $('allow').disabled=true;$('deny').disabled=true;try{await api('/api/confirm',{method:'POST',body:{allow:false}})}catch(e){showError(e.message)}refresh(true)});
if($('hudButton'))$('hudButton').addEventListener('click',async()=>{try{await api('/api/hud',{method:'POST',body:{}});showError('')}catch(e){showError(e.message)}});
if($('recordDemoBtn'))$('recordDemoBtn').addEventListener('click',async()=>{
 const name=$('routineName').value.trim();
 if(!name){showError('请先在上方填写要录制的技能名称。');$('routineName').focus();return}
 try{
  await api('/api/routine/record/start',{method:'POST',body:{name,privacy_window:$('privacy').value,parameterize_input:$('demoParam').checked}});
  showError('');refresh(true);
 }catch(e){showError(e.message)}
});
if($('finishDemoBtn'))$('finishDemoBtn').addEventListener('click',async()=>{
 try{await api('/api/routine/record/stop',{method:'POST',body:{save:true}});$('routineName').value='';showError('')}
 catch(e){showError(e.message)}
 refresh(true);
});
if($('cancelDemoBtn'))$('cancelDemoBtn').addEventListener('click',async()=>{
 try{await api('/api/routine/record/stop',{method:'POST',body:{save:false}});showError('')}
 catch(e){showError(e.message)}
 refresh(true);
});
const wvHost=(window.chrome&&window.chrome.webview)?window.chrome.webview:null;
function setDockedUi(on){
 document.body.classList.toggle('docked',!!on);
 if($('dockButton')){$('dockButton').classList.toggle('active',!!on);$('dockButton').textContent=on?'恢复宽窗':'窄栏停靠'}
}
if($('dockButton'))$('dockButton').addEventListener('click',()=>{
 if(wvHost)wvHost.postMessage({op:'dock_toggle'});
 else setDockedUi(!document.body.classList.contains('docked'));
});
if($('trayHideButton')){
 if(!wvHost)$('trayHideButton').style.display='none';
 $('trayHideButton').addEventListener('click',()=>{if(wvHost)wvHost.postMessage({op:'hide_to_tray'})});
}
window.__ffAskClose=function(){if($('closeOverlay'))$('closeOverlay').classList.remove('hidden')};
if($('closeCancel'))$('closeCancel').addEventListener('click',()=>{$('closeOverlay').classList.add('hidden')});
if($('closeToTray'))$('closeToTray').addEventListener('click',()=>{
 $('closeOverlay').classList.add('hidden');
 if(wvHost)wvHost.postMessage({op:'hide_to_tray',remember:!!($('rememberClose')&&$('rememberClose').checked)});
});
if($('closeExit'))$('closeExit').addEventListener('click',()=>{
 $('closeOverlay').classList.add('hidden');
 if(wvHost)wvHost.postMessage({op:'exit_app',remember:!!($('rememberClose')&&$('rememberClose').checked)});
});
if(wvHost){
 wvHost.addEventListener('message',ev=>{
  const d=ev.data||{};
  if(d.op==='host_ready'||d.op==='dock_state')setDockedUi(!!d.docked);
 });
 wvHost.postMessage({op:'ready'});
}
window.addEventListener('focus',()=>{if(window.innerWidth>=760)setTimeout(()=>{const t=$('taskText');if(t&&!t.disabled)t.focus()},80)});
setInterval(refresh,400);
refresh(true);
updateMode();
loadWindows();
</script>
</body>
</html>
"""
