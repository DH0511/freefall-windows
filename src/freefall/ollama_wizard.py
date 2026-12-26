"""Small, explicit onboarding helper for a local Ollama server.

The wizard only talks to the loopback Ollama API.  It never downloads a model
or starts an Ollama server on the user's behalf; choosing a model simply saves
``provider = "ollama:<name>"`` using the normal desktop settings path.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request


_VISION_HINTS = (
    "vl",
    "vision",
    "minicpm-v",
    "llava",
    "pixtral",
    "moondream",
    "gemma3",
    "bakllava",
    "internvl",
    "qwen3.5",
    "qwen3.6",
    "qwen3.7",
    "qwen3.8",
    "qwen4",
)


def looks_vision_capable(name: str, capabilities: list[str] | None = None) -> bool:
    """True when Ollama reports ``vision`` capability or the tag is a known VLM."""
    if capabilities is not None:
        return any(str(c).strip().lower() == "vision" for c in capabilities)
    low = str(name or "").strip().lower()
    return any(tok in low for tok in _VISION_HINTS)


def _query_capabilities(base_url: str, name: str, timeout: float = 0.6) -> list[str] | None:
    endpoint = base_url.rstrip("/") + "/api/show"
    body = json.dumps({"model": name}).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={"Accept": "application/json", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read(500_000).decode("utf-8", "replace"))
        caps = data.get("capabilities")
        if isinstance(caps, list):
            return [str(c) for c in caps]
    except Exception:
        pass
    return None


def probe_ollama(base_url: str = "http://127.0.0.1:11434", timeout: float = 1.2) -> dict:
    """Return the locally installed models (plus which ones support vision)."""
    endpoint = base_url.rstrip("/") + "/api/tags"
    req = urllib.request.Request(endpoint, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read(2_000_000).decode("utf-8", "replace"))
        models = []
        vision_models = []
        for item in data.get("models", []):
            name = str(item.get("name") or "").strip()
            if name and name not in models:
                models.append(name)
                caps = _query_capabilities(base_url, name)
                if looks_vision_capable(name, caps):
                    vision_models.append(name)
        return {
            "ok": True,
            "models": models,
            "vision_models": vision_models,
            "base_url": base_url.rstrip("/"),
        }
    except (OSError, ValueError, urllib.error.URLError) as exc:
        return {
            "ok": False,
            "models": [],
            "vision_models": [],
            "base_url": base_url.rstrip("/"),
            "error": f"没有找到本机 Ollama（{exc}）。先安装并打开 Ollama，再点一次检查。",
        }


def ollama_spec(name: str) -> str:
    """Validate an Ollama model tag and return the Freefall provider spec."""
    name = str(name or "").strip()
    if not name or len(name) > 180 or any(ord(ch) < 32 for ch in name):
        raise ValueError("请输入 Ollama 模型名")
    if ":" in name and (name.startswith("ollama:") or name.startswith("openai")):
        raise ValueError("请选择模型名，不需要加供应商前缀")
    return "ollama:" + name
