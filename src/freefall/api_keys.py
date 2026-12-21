"""Local API-key storage used by the desktop settings panel.

The normal CLI contract still reads keys from environment variables.  The
desktop window additionally offers password fields for people who do not want
to edit the Windows environment.  On Windows the saved values are encrypted
with CryptProtectData (the current-user DPAPI key), so ``api_keys.json`` does
not contain a usable key in plain text and another Windows account cannot
decrypt it.  Other platforms keep a user-only-readable file as a fallback.
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import tempfile
from pathlib import Path

_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")


def store_path() -> Path:
    override = os.environ.get("FREEFALL_KEY_STORE")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return root / "Freefall" / "api_keys.json"
    root = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return root / "freefall" / "api_keys.json"


if os.name == "nt":
    class _DataBlob(ctypes.Structure):
        _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.c_wchar_p,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DataBlob),
    ]
    _crypt32.CryptProtectData.restype = ctypes.c_int
    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DataBlob),
    ]
    _crypt32.CryptUnprotectData.restype = ctypes.c_int
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p


def _blob(data: bytes) -> tuple[_DataBlob, ctypes.Array[ctypes.c_char]]:
    buf = ctypes.create_string_buffer(data, len(data))
    blob = _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    return blob, buf


def _protect(value: str) -> str:
    raw = value.encode("utf-8")
    if os.name != "nt":
        return "plain:" + base64.b64encode(raw).decode("ascii")
    incoming, keepalive = _blob(raw)  # noqa: F841 - keeps the buffer alive
    outgoing = _DataBlob()
    if not _crypt32.CryptProtectData(
        ctypes.byref(incoming), "Freefall API key", None, None, None, 1, ctypes.byref(outgoing)
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        encrypted = ctypes.string_at(outgoing.pbData, outgoing.cbData)
    finally:
        _kernel32.LocalFree(outgoing.pbData)
    return "dpapi:" + base64.b64encode(encrypted).decode("ascii")


def _unprotect(stored: str) -> str:
    if stored.startswith("dpapi:"):
        if os.name != "nt":
            raise ValueError("DPAPI-protected key cannot be read on this platform")
        incoming, keepalive = _blob(base64.b64decode(stored[6:]))  # noqa: F841
        outgoing = _DataBlob()
        if not _crypt32.CryptUnprotectData(
            ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(outgoing)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            raw = ctypes.string_at(outgoing.pbData, outgoing.cbData)
        finally:
            _kernel32.LocalFree(outgoing.pbData)
        return raw.decode("utf-8")
    if stored.startswith("plain:"):
        return base64.b64decode(stored[6:]).decode("utf-8")
    raise ValueError("unknown credential encoding")


def _read_entries() -> dict[str, str]:
    path = store_path()
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entries = document.get("keys") if isinstance(document, dict) else None
    if not isinstance(entries, dict):
        return {}
    return {str(k): str(v) for k, v in entries.items() if _ENV_NAME.fullmatch(str(k))}


def _write_entries(entries: dict[str, str]) -> None:
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"version": 1, "keys": entries}, ensure_ascii=False, indent=2) + "\n"
    fd, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
        os.replace(temporary, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    finally:
        try:
            os.unlink(temporary)
        except OSError:
            pass


def validate_env_name(env_name: str) -> str:
    if not isinstance(env_name, str) or not _ENV_NAME.fullmatch(env_name):
        raise ValueError("invalid API-key variable name")
    return env_name


def validate_key(value: str) -> str:
    value = str(value or "").strip()
    if not value or len(value) > 8192:
        raise ValueError("API key is empty or too long")
    if any(ord(ch) < 33 or ord(ch) == 127 for ch in value):
        raise ValueError("API key contains whitespace or control characters")
    return value


def get_key(env_name: str) -> str | None:
    """The decrypted saved key for one environment-variable name, if any."""
    try:
        validate_env_name(env_name)
        stored = _read_entries().get(env_name)
        if not stored:
            return None
        return _unprotect(stored)
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def set_key(env_name: str, value: str) -> None:
    validate_env_name(env_name)
    value = validate_key(value)
    entries = _read_entries()
    entries[env_name] = _protect(value)
    _write_entries(entries)


def clear_key(env_name: str) -> None:
    validate_env_name(env_name)
    entries = _read_entries()
    if entries.pop(env_name, None) is not None:
        _write_entries(entries)


def stored_values() -> list[str]:
    """Decrypted values for redaction only; never expose these in responses."""
    values: list[str] = []
    for env_name in _read_entries():
        value = get_key(env_name)
        if value:
            values.append(value)
    return values
