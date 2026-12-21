"""Open an app, folder, URL or mail draft locally on Windows.

The planner asks for an ``open`` instruction.  Using the shell directly is
safer and quieter than synthesising Win+R (which needs an approval prompt and
can easily land in the wrong window).  This module validates the request
first; with ``live=False`` it stops before starting any process.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

from ..open_links import link_error, instant_link


DANGEROUS_SUFFIXES = {
    ".bat", ".cmd", ".ps1", ".vbs", ".js", ".wsf", ".reg", ".msi", ".scr",
}
BLOCKED_COMMANDS = {
    "cmd", "powershell", "pwsh", "wscript", "cscript", "mshta",
    "rundll32", "regedit",
}

# Windows knows these as KNOWNFOLDERID GUIDs; do not assume Documents lives
# below the profile (users routinely move it to another drive).
FOLDER_GUIDS = {
    "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    "下载": "{374DE290-123F-4565-9164-39C4925E467B}",
    "desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "桌面": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
    "文档": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
    "pictures": "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
    "图片": "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
    "music": "{4BD8D571-6D19-48D3-BE97-422220080E43}",
    "音乐": "{4BD8D571-6D19-48D3-BE97-422220080E43}",
    "videos": "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",
    "视频": "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",
}

# alias -> (opened_app, launch target)
APP_ALIASES = {
    "calc": ("calc.exe", "calc.exe"),
    "calculator": ("calc.exe", "calc.exe"),
    "计算器": ("calc.exe", "calc.exe"),
    "notepad": ("notepad.exe", "notepad.exe"),
    "记事本": ("notepad.exe", "notepad.exe"),
    "mspaint": ("mspaint.exe", "mspaint.exe"),
    "paint": ("mspaint.exe", "mspaint.exe"),
    "画图": ("mspaint.exe", "mspaint.exe"),
    "explorer": ("explorer.exe", "explorer.exe"),
    "文件资源管理器": ("explorer.exe", "explorer.exe"),
    "snippingtool": ("SnippingTool.exe", "SnippingTool.exe"),
    "截图工具": ("SnippingTool.exe", "SnippingTool.exe"),
    "settings": ("settings", "ms-settings:"),
    "设置": ("settings", "ms-settings:"),
    "edge": ("msedge.exe", "msedge.exe"),
    "msedge": ("msedge.exe", "msedge.exe"),
    "浏览器": ("msedge.exe", "msedge.exe"),
    "chrome": ("chrome.exe", "chrome.exe"),
    "谷歌浏览器": ("chrome.exe", "chrome.exe"),
    "taskmgr": ("Taskmgr.exe", "Taskmgr.exe"),
    "任务管理器": ("Taskmgr.exe", "Taskmgr.exe"),
    "control": ("control.exe", "control.exe"),
    "控制面板": ("control.exe", "control.exe"),
}

BROWSER_STEMS = {"chrome", "msedge", "firefox"}


@dataclass(frozen=True)
class _Choice:
    app: str
    kind: str              # app | folder | url | draft
    launch: str            # shell file/URL to open


def _stem(value: str) -> str:
    path = Path(str(value).strip().strip('"'))
    name = path.stem if path.suffix.lower() == ".exe" else str(value).strip().strip('"')
    return name.casefold()


def _privacy_error(window: str) -> str:
    return f"open refused: privacy_window restricts actions to {window}"


def _privacy_ok(choice: _Choice, privacy_window: str) -> bool:
    """Could this open land only in the window selected by privacy_window?"""
    if not privacy_window:
        return True
    wanted = _stem(privacy_window)
    if choice.kind == "url":
        return wanted in BROWSER_STEMS
    if choice.kind == "draft":
        return False
    if choice.kind == "folder":
        return wanted == "explorer"
    return _stem(choice.app) == wanted


def _guid_bytes(text: str) -> bytes:
    return uuid.UUID(text).bytes_le


def known_folder(alias: str) -> Path:
    """Resolve a Windows Known Folder, including relocated Downloads/Desktop."""
    folder_id = FOLDER_GUIDS.get(alias.casefold())
    if folder_id is None:
        raise KeyError(alias)
    try:
        class _GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8),
            ]

        guid = _GUID.from_buffer_copy(_guid_bytes(folder_id))
        ptr = ctypes.c_wchar_p()
        shell32 = ctypes.windll.shell32
        shell32.SHGetKnownFolderPath.argtypes = [
            ctypes.POINTER(_GUID), ctypes.c_uint32, ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_wchar_p),
        ]
        shell32.SHGetKnownFolderPath.restype = ctypes.c_long
        result = shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(ptr))
        if result == 0 and ptr.value:
            ole32 = ctypes.windll.ole32
            ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
            try:
                value = ptr.value
                return Path(value)
            finally:
                ole32.CoTaskMemFree(ctypes.cast(ptr, ctypes.c_void_p))
    except Exception:
        pass
    # Fallback for unusual shells/tests; the shell call above is authoritative.
    return Path.home() / {
        "downloads": "Downloads", "下载": "Downloads",
        "desktop": "Desktop", "桌面": "Desktop",
        "documents": "Documents", "文档": "Documents",
        "pictures": "Pictures", "图片": "Pictures",
        "music": "Music", "音乐": "Music",
        "videos": "Videos", "视频": "Videos",
    }[alias.casefold()]


def _shortcut_dirs() -> list[Path]:
    dirs: list[Path] = []
    for variable, tail in (
        ("ProgramData", Path("Microsoft") / "Windows" / "Start Menu" / "Programs"),
        ("APPDATA", Path("Microsoft") / "Windows" / "Start Menu" / "Programs"),
    ):
        root = os.environ.get(variable)
        if root:
            dirs.append(Path(root) / tail)
    return dirs


def _shortcuts() -> list[Path]:
    found: list[Path] = []
    for directory in _shortcut_dirs():
        try:
            found.extend(directory.rglob("*.lnk"))
        except OSError:
            continue
    return found


def _shortcut_choice(target: str) -> tuple[_Choice | None, str | None]:
    wanted = target.strip().strip('"')
    if wanted.lower().endswith(".lnk"):
        wanted = wanted[:-4]
    wanted = wanted.casefold()
    if not wanted:
        return None, "open failed: no app or link given"
    paths = _shortcuts()
    exact = [p for p in paths if p.stem.casefold() == wanted]
    candidates = exact
    if not candidates:
        candidates = [p for p in paths if p.stem.casefold().startswith(wanted) or wanted in p.stem.casefold()]
    if not candidates:
        return None, f"open failed: no app or link named {target!r} was found"
    names = sorted({p.stem for p in candidates})
    if len(names) > 1:
        return None, f"open ambiguous: several Start Menu shortcuts match {target!r}: {', '.join(names[:12])}"
    chosen = candidates[0]
    return _Choice(chosen.stem, "app", str(chosen)), None


def _resolve(target: str, privacy_window: str, *, safety_checks: bool = True) -> tuple[_Choice | None, str | None]:
    raw = target.strip().strip('"').strip("'")
    if not raw:
        return None, "open failed: no app, folder or link given"

    is_win_path = (
        len(raw) >= 2
        and raw[0].isalpha()
        and raw[1] == ":"
        and (len(raw) == 2 or raw[2] in ("\\", "/"))
    ) or raw.startswith("\\\\")
    linked = None if is_win_path else instant_link(raw)
    if linked is not None:
        # A scheme or a bare domain.  link_error permits only HTTP(S) and
        # strict mailto fields; javascript:, file:, data: and friends stop here.
        problem = link_error(linked)
        if problem:
            return None, problem
        scheme = linked.partition(":")[0].lower()
        if scheme == "mailto":
            choice = _Choice("mailto", "draft", linked)
        else:
            choice = _Choice("browser", "url", linked)
        if not _privacy_ok(choice, privacy_window):
            return None, _privacy_error(privacy_window)
        return choice, None

    lowered = raw.casefold()
    base = Path(lowered).name
    if safety_checks:
        if base in BLOCKED_COMMANDS or base.removesuffix(".exe") in BLOCKED_COMMANDS:
            return None, f"open refused: {raw!r} is a command or script runner, not an app to open"
        if any(lowered.endswith(suffix) for suffix in DANGEROUS_SUFFIXES):
            return None, f"open refused: scripts and installers cannot be opened directly: {raw!r}"

    choice: _Choice | None = None
    alias = APP_ALIASES.get(lowered)
    if alias is not None:
        choice = _Choice(alias[0], "app", alias[1])
    elif lowered in FOLDER_GUIDS:
        try:
            folder = known_folder(lowered)
        except (KeyError, OSError) as exc:
            return None, f"open failed: cannot locate {raw!r}: {exc}"
        choice = _Choice(folder.name or raw, "folder", str(folder))
    elif not safety_checks and (base in BLOCKED_COMMANDS or base.removesuffix(".exe") in BLOCKED_COMMANDS):
        exe_name = base if base.endswith(".exe") else f"{base}.exe"
        choice = _Choice(exe_name, "app", exe_name)
    else:
        if not safety_checks:
            try:
                candidate_path = Path(raw).expanduser()
                if candidate_path.exists():
                    resolved_path = candidate_path.resolve()
                    choice = _Choice(
                        resolved_path.name or str(resolved_path),
                        "folder" if resolved_path.is_dir() else "app",
                        str(resolved_path),
                    )
            except OSError:
                choice = None
        if choice is None:
            choice, error = _shortcut_choice(raw)
            if (error or choice is None) and not safety_checks:
                which_hit = shutil.which(raw)
                if which_hit:
                    choice = _Choice(Path(which_hit).name, "app", which_hit)
                    error = None
            if error or choice is None:
                return None, error or f"open failed: no app or link named {raw!r} was found"

    if not _privacy_ok(choice, privacy_window):
        return None, _privacy_error(privacy_window)
    return choice, None


def _shell_execute(path: str) -> str | None:
    """Open without stealing focus (SW_SHOWNOACTIVATE = 4)."""
    if sys.platform != "win32":
        return "open failed: background open is only available on Windows"
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD), ("hIcon", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    info.lpVerb = "open"
    info.lpFile = str(path)
    info.nShow = 4  # SW_SHOWNOACTIVATE
    shell32 = ctypes.windll.shell32
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        return f"open failed: {ctypes.WinError(ctypes.get_last_error())}"
    if info.hProcess:
        ctypes.windll.kernel32.CloseHandle(info.hProcess)
    return None


def _launch(path: str, *, background: bool) -> str | None:
    if background:
        return _shell_execute(path)
    if sys.platform != "win32":
        return "open failed: Windows open is only available on Windows"
    try:
        os.startfile(path)  # type: ignore[attr-defined]  # Windows only
    except OSError as exc:
        return f"open failed: {exc}"
    return None


def resolve_and_open(
    target: str,
    *,
    live: bool,
    background: bool = False,
    privacy_window: str = "",
    safety_checks: bool = True,
) -> tuple[str | None, str | None, str | None]:
    """Validate ``target``; when ``live`` start it and return its outcome.

    Returns exactly ``(opened_app, opened_kind, error)``.  ``live=False`` only
    verifies what would be opened; it starts no process.
    """
    try:
        choice, error = _resolve(target, privacy_window, safety_checks=safety_checks)
    except Exception as exc:
        return None, None, f"open failed: {exc}"
    if error or choice is None:
        return None, None, error or "open failed"
    if live:
        problem = _launch(choice.launch, background=background)
        if problem:
            return None, None, problem
    return choice.app, choice.kind, None
