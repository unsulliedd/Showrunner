"""Ollama, through its server's HTTP API. The `ollama` command is never run: on Windows it starts the desktop app."""

from __future__ import annotations

import threading
from typing import Any, ClassVar

from showrunner.tools.ai.base import AiError, ChatAnswer, ChatRequest, ErrorKind
from showrunner.tools.ai.server import HttpServer, error_text, json_of

DEFAULT_URL = "http://127.0.0.1:11434"


class OllamaBackend(HttpServer):
    name: ClassVar[str] = "ollama"

    def __init__(self, url: str = DEFAULT_URL) -> None:
        super().__init__((url,))

    def models(self) -> list[str]:
        return self._ask("/api/tags", lambda data: sorted(str(model["name"]) for model in data["models"]))

    def version(self) -> str:
        return self._ask("/api/version", lambda data: str(data["version"]))

    def chat(self, request: ChatRequest, cancel: threading.Event | None = None) -> ChatAnswer:
        body: dict[str, Any] = {
            "model": request.model,
            "messages": [
                {"role": "system", "content": request.system},
                *({"role": m.role.value, "content": m.content} for m in request.messages),
            ],
            "stream": True,
            # A thinking model would otherwise write thousands of words of reasoning before each short answer.
            "think": False,
        }
        if request.temperature is not None:
            body["options"] = {"temperature": request.temperature}
        return self._stream("/api/chat", body, request, cancel, _read_line)


def _read_line(line: bytes) -> tuple[str, bool]:
    chunk = json_of(line)
    if "error" in chunk:
        raise AiError(ErrorKind.BAD_ANSWER, error_text(chunk["error"]))
    if chunk.get("done") and chunk.get("done_reason", "stop") != "stop":
        # Cut off at the model's context or answer length: the end of the answer is missing.
        raise AiError(ErrorKind.BAD_ANSWER, f"stopped: {chunk.get('done_reason')}")
    return str(chunk.get("message", {}).get("content", "")), bool(chunk.get("done"))
