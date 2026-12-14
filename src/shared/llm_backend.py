"""Pluggable LLM Backend with Ollama (Qwen 4) and memory-aware context sizing."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from typing import Any, Callable, Protocol
from urllib.parse import urlparse
from urllib.request import Request, urlopen


@dataclass
class LLMResponse:
    """Normalized response and real token telemetry from an LLM provider."""

    text: str
    prompt_tokens: int
    completion_tokens: int
    model: str
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class LLMBackend(Protocol):
    """Protocol implemented by local (Ollama) or remote LLM providers."""

    model_name: str
    context_limit: int

    def generate(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        images: list[str] | None = None,
        json_mode: bool = False,
    ) -> LLMResponse:
        """Generate a completion and return text + exact token counts."""
        ...


def get_available_memory_bytes() -> int:
    """Return available host RAM in bytes using psutil or OS sysconf fallback."""
    try:
        import psutil  # type: ignore

        return int(psutil.virtual_memory().available)
    except Exception:
        pass

    try:
        page_size = os.sysconf("SC_PAGE_SIZE")
        avail_pages = os.sysconf("SC_AVPHYS_PAGES")
        if page_size > 0 and avail_pages > 0:
            return int(page_size * avail_pages)
    except (ValueError, OSError, AttributeError):
        pass
    return 8 * 1024**3  # Conservative 8 GB fallback


def compute_context_limit_from_memory(
    available_bytes: int,
    model_max_ctx: int | None = None,
) -> int:
    """Map available host RAM after hosting the local LLM to a safe `num_ctx` window."""
    avail_gb = available_bytes / (1024**3)
    if avail_gb < 4.0:
        tier = 8192
    elif avail_gb < 8.0:
        tier = 16384
    elif avail_gb < 16.0:
        tier = 32768
    elif avail_gb < 32.0:
        tier = 65536
    else:
        tier = 131072

    if model_max_ctx is not None and model_max_ctx > 0:
        return min(tier, model_max_ctx)
    return tier


HttpJsonTransport = Callable[[str, str, dict[str, Any] | None], dict[str, Any]]


def _default_http_json(url: str, method: str, payload: dict[str, Any] | None) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = Request(url, data=data, headers=headers, method=method)
    with urlopen(req, timeout=120.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


class OllamaBackend:
    """Self-hosted Ollama LLM backend (e.g., open-source `qwen4`) with memory-sized `num_ctx`."""

    def __init__(
        self,
        model_name: str = "qwen4",
        base_url: str = "http://localhost:11434",
        num_ctx: int | None = None,
        temperature: float = 0.2,
        transport: HttpJsonTransport | None = None,
        available_memory_fn: Callable[[], int] | None = None,
    ) -> None:
        self.model_name = model_name
        self.base_url = base_url.rstrip("/")
        self.temperature = temperature
        self._transport = transport or _default_http_json
        self._avail_mem_fn = available_memory_fn or get_available_memory_bytes
        self.context_limit = self._resolve_context_limit(num_ctx)

    def _resolve_context_limit(self, explicit_num_ctx: int | None) -> int:
        if explicit_num_ctx is not None and explicit_num_ctx > 0:
            return explicit_num_ctx

        env_ctx = os.environ.get("OLLAMA_NUM_CTX")
        if env_ctx and env_ctx.isdigit() and int(env_ctx) > 0:
            return int(env_ctx)

        model_max_ctx = self._probe_ollama_context_length()
        avail_bytes = self._avail_mem_fn()
        return compute_context_limit_from_memory(avail_bytes, model_max_ctx=model_max_ctx)

    def _probe_ollama_context_length(self) -> int | None:
        """Query local Ollama `/api/ps` and `/api/show` for active/model context ceiling."""
        try:
            ps_resp = self._transport(f"{self.base_url}/api/ps", "GET", None)
            for m in ps_resp.get("models", []):
                name = str(m.get("name", ""))
                if name == self.model_name or name.startswith(f"{self.model_name}:"):
                    ctx = m.get("context_length")
                    if isinstance(ctx, int) and ctx > 0:
                        return ctx
        except Exception:
            pass

        try:
            show_resp = self._transport(f"{self.base_url}/api/show", "POST", {"model": self.model_name})
            model_info = show_resp.get("model_info", {})
            for key, val in model_info.items():
                if key.endswith("context_length") and isinstance(val, int) and val > 0:
                    return val
        except Exception:
            pass
        return None

    def generate(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        images: list[str] | None = None,
        json_mode: bool = False,
    ) -> LLMResponse:
        """Call Ollama `/api/chat` with dynamic `num_ctx` and return real token telemetry."""
        chat_messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        for idx, msg in enumerate(messages):
            entry: dict[str, Any] = {"role": msg["role"], "content": msg["content"]}
            if images and idx == len(messages) - 1 and msg["role"] == "user":
                entry["images"] = list(images)
            chat_messages.append(entry)

        payload: dict[str, Any] = {
            "model": self.model_name,
            "messages": chat_messages,
            "stream": False,
            "options": {
                "num_ctx": self.context_limit,
                "temperature": self.temperature,
            },
        }
        if json_mode:
            payload["format"] = "json"

        resp = self._transport(f"{self.base_url}/api/chat", "POST", payload)
        content = str((resp.get("message") or {}).get("content", ""))
        prompt_tokens = int(resp.get("prompt_eval_count") or max(1, len(system_prompt) // 4))
        completion_tokens = int(resp.get("eval_count") or max(1, len(content) // 4))
        return LLMResponse(
            text=content,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            model=str(resp.get("model", self.model_name)),
            raw=resp,
        )


def encode_file_uri_as_base64(uri: str) -> str | None:
    """Resolve a local `file://` URI and return base64 bytes for multimodal Ollama calls."""
    parsed = urlparse(uri)
    if parsed.scheme != "file":
        return None
    path = Path(parsed.path)
    if not path.exists() or not path.is_file():
        return None
    return base64.b64encode(path.read_bytes()).decode("ascii")
