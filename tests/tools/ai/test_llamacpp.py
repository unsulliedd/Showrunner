"""The llama.cpp adapter against a stand-in server that answers as llama-server's OpenAI-style API does."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import socket
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from showrunner.tools.ai import AiError, ChatRequest, ErrorKind, LlamaCppBackend, Message, Role
from showrunner.tools.ai.llamacpp import PORTS, answers, failure_line, ready, server_command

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


class Health:
    """Answers `/health` as llama-server does: 503 while the model loads, 200 once it has."""

    def __init__(self) -> None:
        self.loaded = False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                assert self.path == "/health"
                if outer.loaded:
                    reply(self, 200, {"status": "ok"})
                else:
                    reply(self, 503, {"error": {"code": 503, "message": "Loading model"}})

            def log_message(self, *args: object) -> None:
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.http.server_port
        threading.Thread(target=self.http.serve_forever, daemon=True).start()


def test_the_server_command_serves_one_model_on_this_machine_only() -> None:
    assert server_command(Path("llama-server"), Path("model.gguf"), 9931) == [
        Path("llama-server"),
        "-m",
        Path("model.gguf"),
        "--host",
        "127.0.0.1",
        "--port",
        "9931",
    ]
    assert PORTS == (9931, 8080)


def test_ready_waits_for_the_model_and_answers_tell_a_taken_port() -> None:
    health = Health()
    try:
        assert answers(health.port)
        assert not ready(health.port)
        health.loaded = True
        assert ready(health.port)
    finally:
        health.http.shutdown()
        health.http.server_close()
    free = int(free_url().rsplit(":", 1)[1])
    assert not answers(free)
    assert not ready(free)


# What llama-server printed when it could not load its model, cut to the lines that matter, with a made-up folder.
NO_MEMORY_CAUSE = (
    "ggml_backend_cuda_buffer_type_alloc_buffer: allocating 125000.00 MiB on device 0: cudaMalloc failed: out of memory"
)
MISSING = "\n".join(
    (
        "0.00.010.089 I srv  llama_server: initializing ...",
        "0.00.443.488 E gguf_init_from_file: failed to open GGUF file 'D:/m.gguf' (No such file or directory)",
        "0.00.446.197 W srv  server_setup: security: no API key is set and CORS allows all origins",
        "0.00.454.000 E llama_model_load: error loading model: llama_model_loader: failed to load model from D:/m.gguf",
        "0.00.454.266 I srv    operator(): operator(): cleaning up before exit...",
        "0.00.458.117 E srv  server_run_i: exiting due to model loading error",
    )
)
NOT_GGUF = "\n".join(
    (
        "0.00.009.526 I srv  llama_server: initializing ...",
        "0.00.479.221 E gguf_init_from_reader: invalid magic characters: 'not ', expected 'GGUF'",
        "0.00.505.888 E llama_model_load: error loading model: llama_model_loader: failed to load model from D:/m.gguf",
        "0.00.479.834 E srv  server_run_i: exiting due to model loading error",
    )
)
NO_MEMORY = "\n".join(
    (
        "0.01.812.498 W common_fit_params: failed to fit params to free device memory: n_gpu_layers already set",
        f"0.26.026.187 E {NO_MEMORY_CAUSE}",
        "0.26.026.318 E ggml_backend_buft_alloc_buffer_n_default: failed to allocate CUDA0 buffer of size 131072000000",
        "0.26.034.142 E llama_init_from_model: failed to initialize the context: failed to allocate kv cache",
        "0.26.037.008 E srv  server_run_i: exiting due to model loading error",
    )
)


@pytest.mark.parametrize(
    ("printed", "cause"),
    [
        (MISSING, "gguf_init_from_file: failed to open GGUF file 'D:/m.gguf' (No such file or directory)"),
        (NOT_GGUF, "gguf_init_from_reader: invalid magic characters: 'not ', expected 'GGUF'"),
        (NO_MEMORY, NO_MEMORY_CAUSE),
        ("0.00.001.000 I srv  llama_server: initializing ...\n0.00.002.000 I main: exiting\n", "main: exiting"),
        ("a build that prints no levels\nlast words\n", "last words"),
        ("", ""),
    ],
    ids=["missing-file", "not-a-gguf", "no-video-memory", "no-error-line", "no-levels", "nothing"],
)
def test_the_failure_line_is_the_first_error_without_its_time(tmp_path: Path, printed: str, cause: str) -> None:
    log = tmp_path / "llama-server.log"
    log.write_text(printed, encoding="utf-8")
    assert failure_line(log) == cause
    assert failure_line(tmp_path / "none.log") == ""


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
