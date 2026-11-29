"""The llama.cpp adapter against a stand-in server that answers as llama-server's OpenAI-style API does."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import socket
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from showrunner.tools.ai import AiError, ChatRequest, ErrorKind, LlamaCppBackend, Message, Role

type Answer = Callable[[BaseHTTPRequestHandler], None]

REQUEST = ChatRequest("model.gguf", "Translate to Turkish.", (Message(Role.USER, "Good night."),), timeout=5.0)


def events(handler: BaseHTTPRequestHandler, chunks: list[dict[str, Any] | str]) -> None:
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.end_headers()
    for chunk in chunks:
        data = chunk if isinstance(chunk, str) else json.dumps(chunk)
        handler.wfile.write(f"data: {data}\n\n".encode())
        handler.wfile.flush()
    handler.close_connection = True


def words(*parts: str, reason: str = "stop") -> list[dict[str, Any] | str]:
    found: list[dict[str, Any] | str] = [
        {"choices": [{"index": 0, "delta": {"content": p}, "finish_reason": None}]} for p in parts
    ]
    return [*found, {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]}, "[DONE]"]


def reply(handler: BaseHTTPRequestHandler, status: int, data: Any) -> None:
    body = json.dumps(data).encode()
    handler.send_response(status)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


class Server:
    """Answers `/v1/models`, `/props` and `/v1/chat/completions`, keeping every chat request it was sent."""

    def __init__(self) -> None:
        self.models: list[str] = ["model.gguf"]
        self.props: dict[str, Any] = {"build_info": "b6123-abc1234", "default_generation_settings": {}}
        self.answer: Answer = lambda handler: events(handler, words("İyi ", "geceler."))
        self.sent: list[dict[str, Any]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                found = {
                    "/v1/models": {"object": "list", "data": [{"id": m, "object": "model"} for m in outer.models]},
                    "/props": outer.props,
                }
                reply(self, 200, found[self.path])

            def do_POST(self) -> None:
                outer.sent.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                with contextlib.suppress(OSError):
                    outer.answer(self)

            def log_message(self, *args: object) -> None:
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()


@pytest.fixture
def server() -> Iterator[Server]:
    found = Server()
    yield found
    found.http.shutdown()
    found.http.server_close()


def free_url() -> str:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{sock.getsockname()[1]}"


class OtherProgram:
    """Another program on a port the server might use: it answers, but not as llama-server."""

    def __init__(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                reply(self, 200, {"hello": "world"})

            def log_message(self, *args: object) -> None:
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()


def test_the_loaded_models_are_listed_sorted(server: Server) -> None:
    server.models = ["b.gguf", "a.gguf"]
    assert LlamaCppBackend((server.url,)).models() == ["a.gguf", "b.gguf"]


def test_the_next_address_is_asked_when_the_first_does_not_answer_and_chats_go_there(server: Server) -> None:
    backend = LlamaCppBackend((free_url(), server.url))
    assert backend.models() == ["model.gguf"]
    assert backend.chat(REQUEST).text == "İyi geceler."


def test_another_program_on_the_first_port_is_passed_over(server: Server) -> None:
    other = OtherProgram()
    try:
        backend = LlamaCppBackend((other.url, server.url))
        assert backend.models() == ["model.gguf"]
        assert backend.version() == "6123"
        with pytest.raises(AiError) as raised:
            LlamaCppBackend((other.url,)).models()
        assert raised.value.kind is ErrorKind.BAD_ANSWER
    finally:
        other.http.shutdown()
        other.http.server_close()


def test_no_server_at_any_address_is_unreachable() -> None:
    with pytest.raises(AiError) as raised:
        LlamaCppBackend((free_url(), free_url())).models()
    assert raised.value.kind is ErrorKind.UNREACHABLE


def test_the_version_is_the_build_number_or_empty_where_the_server_does_not_say(server: Server) -> None:
    assert LlamaCppBackend((server.url,)).version() == "6123"
    server.props = {"default_generation_settings": {}}
    assert LlamaCppBackend((server.url,)).version() == ""


def test_a_chat_sends_the_prompt_with_thinking_off_and_joins_the_streamed_words(server: Server) -> None:
    answer = LlamaCppBackend((server.url,)).chat(REQUEST)
    assert answer.text == "İyi geceler."
    sent = server.sent[0]
    assert sent["model"] == "model.gguf"
    assert sent["messages"] == [
        {"role": "system", "content": "Translate to Turkish."},
        {"role": "user", "content": "Good night."},
    ]
    assert sent["stream"] is True
    assert sent["chat_template_kwargs"] == {"enable_thinking": False}
    assert "temperature" not in sent


def test_a_temperature_asked_for_is_sent_at_the_top(server: Server) -> None:
    LlamaCppBackend((server.url,)).chat(dataclasses.replace(REQUEST, temperature=0.0))
    assert server.sent[0]["temperature"] == 0.0


def test_reasoning_written_apart_from_the_answer_is_not_read(server: Server) -> None:
    thought = {"choices": [{"index": 0, "delta": {"reasoning_content": "Hmm."}, "finish_reason": None}]}
    server.answer = lambda h: events(h, [thought, *words("İyi geceler.")])
    assert LlamaCppBackend((server.url,)).chat(REQUEST).text == "İyi geceler."


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        (lambda h: reply(h, 404, {"error": {"code": 404, "message": "model not found"}}), ErrorKind.MODEL_MISSING),
        (lambda h: reply(h, 503, {"error": {"code": 503, "message": "Loading model"}}), ErrorKind.BAD_ANSWER),
        (lambda h: events(h, [{"error": {"message": "the slot failed"}}]), ErrorKind.BAD_ANSWER),
        # Cut off at the model's limit: the end of the answer is missing.
        (lambda h: events(h, words("İyi", reason="length")), ErrorKind.BAD_ANSWER),
        (lambda h: events(h, [*words("İyi")[:1], "[DONE]"]), ErrorKind.BAD_ANSWER),
    ],
    ids=["model-missing", "loading", "error-event", "cut-off", "done-without-stop"],
)
def test_a_failed_answer_says_why(server: Server, answer: Answer, kind: ErrorKind) -> None:
    server.answer = answer
    with pytest.raises(AiError) as raised:
        LlamaCppBackend((server.url,)).chat(REQUEST)
    assert raised.value.kind is kind
    if kind is ErrorKind.MODEL_MISSING:
        assert raised.value.detail == "404: model not found"
