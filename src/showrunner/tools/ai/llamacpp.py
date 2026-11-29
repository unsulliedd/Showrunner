"""A llama.cpp server (`llama-server`, also the one Subtitle Edit starts), through its OpenAI-style HTTP API."""

from __future__ import annotations

import re
import threading
from collections.abc import Sequence
from typing import Any, ClassVar

from showrunner.tools.ai.base import AiError, ChatAnswer, ChatRequest, ErrorKind
from showrunner.tools.ai.server import HttpServer, error_text, json_of

# The current default port first, then the one older builds and most guides use.
DEFAULT_URLS = ("http://127.0.0.1:9931", "http://127.0.0.1:8080")
_DATA = b"data:"


class LlamaCppBackend(HttpServer):
    name: ClassVar[str] = "llama_cpp"

    def __init__(self, urls: Sequence[str] = DEFAULT_URLS) -> None:
        super().__init__(urls)

    def models(self) -> list[str]:
        """The model the server was started with, by its alias or file path; a server in router mode lists every
        model it can load."""
        return self._ask("/v1/models", _model_ids)

    def version(self) -> str:
        """The build number, as `llama-server --version` gives it; empty where the server does not say."""
        return self._ask("/props", _build)

    def chat(self, request: ChatRequest, cancel: threading.Event | None = None) -> ChatAnswer:
        body: dict[str, Any] = {
            "model": request.model,
            "messages": [
                {"role": "system", "content": request.system},
                *({"role": m.role.value, "content": m.content} for m in request.messages),
            ],
            "stream": True,
            # Thinking off where the model's chat template knows the switch; any reasoning a template still writes
            # arrives apart from the answer's content and is not read.
            "chat_template_kwargs": {"enable_thinking": False},
        }
        if request.temperature is not None:
            body["temperature"] = request.temperature
        return self._stream("/v1/chat/completions", body, request, cancel, _read_line)


def _model_ids(data: Any) -> list[str]:
    if data["object"] != "list":
        raise TypeError("not a model list")
    return sorted(str(model["id"]) for model in data["data"])


def _build(data: Any) -> str:
    if not isinstance(data, dict) or not {"build_info", "default_generation_settings"} & data.keys():
        raise TypeError("not a llama.cpp properties document")
    found = re.match(r"b(\d+)", str(data.get("build_info", "")))
    return found.group(1) if found else ""


def _read_line(line: bytes) -> tuple[str, bool]:
    """One line of the server-sent events: `data: {...}` with the next words, ending in `data: [DONE]`."""
    line = line.strip()
    if not line.startswith(_DATA):
        return "", False  # an event comment or field the answer does not need
    payload = line[len(_DATA) :].strip()
    if payload == b"[DONE]":
        raise AiError(ErrorKind.BAD_ANSWER, "the answer ended without finishing")
    chunk = json_of(payload)
    if "error" in chunk:
        raise AiError(ErrorKind.BAD_ANSWER, error_text(chunk["error"]))
    if not chunk.get("choices"):
        return "", False  # a usage or timings event
    choice = chunk["choices"][0]
    words = str((choice.get("delta") or {}).get("content") or "")
    reason = choice.get("finish_reason")
    if reason not in (None, "stop"):
        # Cut off at the model's context or answer length: the end of the answer is missing.
        raise AiError(ErrorKind.BAD_ANSWER, f"stopped: {reason}")
    return words, reason == "stop"
