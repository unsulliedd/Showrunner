"""What the HTTP backends share: short timeouts for the server's small answers, and a streamed chat that sees a cancel
or the overall timeout between the words of the answer."""

from __future__ import annotations

import http.client
import json
import select
import threading
import time
from collections.abc import Callable, Sequence
from typing import Any
from urllib.parse import urlsplit

from showrunner.tools.ai.base import AiError, ChatAnswer, ChatRequest, ErrorKind
from showrunner.tools.process import ProcessCancelledError

# A server on this machine answers a connection at once; a stopped one may take a second to refuse on Windows, which
# shows as a connect timeout rather than a refusal.
CONNECT_SECONDS = 1.0
LIST_SECONDS = 5.0  # a small answer such as the model list, once connected
_CANCEL_POLL_SECONDS = 0.1
_ERROR_LIMIT = 500  # characters of a server's error kept in the message

type Address = tuple[str, int]
# One line of a streamed answer read: the words it adds, and whether the answer is complete.
type LineReader = Callable[[bytes], tuple[str, bool]]


class HttpServer:
    """A local server at one of `urls`, asked in order. The one that last answered is asked first and is the one
    chats go to."""

    def __init__(self, urls: Sequence[str]) -> None:
        self._addresses: list[Address] = []
        for url in urls:
            parts = urlsplit(url)
            self._addresses.append((parts.hostname or "127.0.0.1", parts.port or 80))
        self._address = self._addresses[0]

    @property
    def port(self) -> int:
        """The port of the address that last answered, or of the first before any has."""
        return self._address[1]

    def _ask[T](self, path: str, read: Callable[[Any], T]) -> T:
        """`read` applied to a small JSON document from the server. An address whose answer `read` cannot take is
        passed over like one that does not answer: another program may listen there."""
        error: AiError | None = None
        for address in sorted(self._addresses, key=lambda a: a != self._address):
            try:
                found = read(self._get(address, path))
            except AiError as failed:
                error = failed
                continue
            except (KeyError, TypeError, IndexError, AttributeError) as failed:
                error = AiError(ErrorKind.BAD_ANSWER, f"{path}: {failed!r}")
                continue
            self._address = address
            return found
        assert error is not None
        raise error

    def _get(self, address: Address, path: str) -> Any:
        connection = _connect(address, LIST_SECONDS)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            data = json_of(response.read())
            if response.status != 200:
                raise AiError(ErrorKind.BAD_ANSWER, _error_text(data, response.status))
            return data
        except TimeoutError as error:
            raise AiError(ErrorKind.TIMEOUT, path) from error
        except (OSError, http.client.HTTPException) as error:
            raise AiError(ErrorKind.UNREACHABLE, str(error)) from error
        finally:
            connection.close()

    def _stream(
        self,
        path: str,
        body: dict[str, Any],
        request: ChatRequest,
        cancel: threading.Event | None,
        read_line: LineReader,
    ) -> ChatAnswer:
        """Streamed, so a cancel or the overall timeout is seen between the words of the answer, and while the server
        is silent before its first word (loading the model, reading the prompt)."""
        started = time.monotonic()
        connection = _connect(self._address, request.timeout)
        parts: list[str] = []
        try:
            connection.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
            _wait_for_answer(connection, cancel, started + request.timeout, path)
            response = connection.getresponse()
            if response.status != 200:
                text = _error_text(json_of(response.read()), response.status)
                kind = ErrorKind.MODEL_MISSING if response.status == 404 else ErrorKind.BAD_ANSWER
                raise AiError(kind, text)
            for line in response:
                _check_cancel(cancel, path)
                if time.monotonic() - started > request.timeout:
                    raise AiError(ErrorKind.TIMEOUT, f"{request.timeout:g} s")
                if not line.strip():
                    continue
                words, done = read_line(line)
                parts.append(words)
                if done:
                    return ChatAnswer("".join(parts), time.monotonic() - started)
            raise AiError(ErrorKind.BAD_ANSWER, "the answer ended early")
        except (AttributeError, TypeError, KeyError, IndexError) as error:
            raise AiError(ErrorKind.BAD_ANSWER, repr(error)) from error
        except TimeoutError as error:
            raise AiError(ErrorKind.TIMEOUT, f"{request.timeout:g} s") from error
        except (OSError, http.client.HTTPException) as error:
            raise AiError(ErrorKind.UNREACHABLE, str(error)) from error
        finally:
            connection.close()


def _connect(address: Address, read_seconds: float) -> http.client.HTTPConnection:
    """A connection opened with the short connect timeout, then given `read_seconds` for each read."""
    connection = http.client.HTTPConnection(*address, timeout=CONNECT_SECONDS)
    try:
        connection.connect()
    except OSError as error:
        connection.close()
        raise AiError(ErrorKind.UNREACHABLE, str(error)) from error
    assert connection.sock is not None
    connection.sock.settimeout(read_seconds)
    return connection


def _wait_for_answer(
    connection: http.client.HTTPConnection, cancel: threading.Event | None, deadline: float, path: str
) -> None:
    """Until the server starts to answer, looking at `cancel` meanwhile: a read blocked on the socket would not see it,
    and a cold model takes tens of seconds to load."""
    while not select.select([connection.sock], [], [], _CANCEL_POLL_SECONDS)[0]:
        _check_cancel(cancel, path)
        if time.monotonic() > deadline:
            raise TimeoutError


def _check_cancel(cancel: threading.Event | None, path: str) -> None:
    if cancel is not None and cancel.is_set():
        raise ProcessCancelledError("cancelled", ("POST", path))


def json_of(data: bytes) -> Any:
    try:
        return json.loads(data)
    except ValueError as error:
        raise AiError(ErrorKind.BAD_ANSWER, f"not JSON: {data[:_ERROR_LIMIT]!r}") from error


def error_text(error: Any) -> str:
    """A server's error as text: Ollama sends a string, an OpenAI-style server an object with a message."""
    if isinstance(error, dict):
        error = error.get("message", error)
    return str(error)[:_ERROR_LIMIT]


def _error_text(data: Any, status: int) -> str:
    message = data.get("error") if isinstance(data, dict) else None
    return f"{status}: {error_text(message or data)}"
