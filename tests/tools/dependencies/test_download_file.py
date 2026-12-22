"""One file downloaded on its own, going on from a kept part: a broken connection keeps it, Cancel deletes it, a server
that ignores the range starts it over, and the file takes its name only once its size and SHA-256 match. A dropped
connection is tried again from the part a few times, with growing waits that new bytes start over."""

from __future__ import annotations

import contextlib
import hashlib
import io
import threading
import time
import urllib.error
from collections.abc import Iterator
from pathlib import Path

import pytest

from showrunner.tools.dependencies import install
from showrunner.tools.dependencies.install import (
    PART_SUFFIX,
    RETRY_WAITS,
    Asset,
    ConnectionDroppedError,
    DigestMismatchError,
    InstallCancelledError,
    InstallError,
    download_file,
    part_size,
)

URL = "https://huggingface.co/owner/model/resolve/0123/sample.gguf"
DATA = bytes(range(256)) * 40  # 10 240 bytes
ASSET = Asset(URL, "sample.gguf", len(DATA), hashlib.sha256(DATA).hexdigest())


class Response:
    def __init__(self, data: bytes, status: int, fail_after: int | None, on_read: object) -> None:
        self.url = URL
        self.status = status
        self.length: int | None = len(data)
        self._data = io.BytesIO(data)
        self._fail_after = fail_after
        self._on_read = on_read

    def read(self, size: int = -1, /) -> bytes:
        if self._fail_after is not None and self._data.tell() >= self._fail_after:
            raise ConnectionResetError("connection reset")
        if callable(self._on_read):
            self._on_read()
        return self._data.read(1024)


class Server:
    """Serves `data` from the asked byte on, or whole where it ignores ranges; can break off after some bytes."""

    def __init__(self, data: bytes = DATA, ranges: bool = True) -> None:
        self.data = data
        self.ranges = ranges
        self.fail_after: int | None = None
        self.on_read: object = None
        self.asked: list[int] = []
        # What each next request meets, in turn: an error on connecting, or the bytes it gets before breaking off.
        self.plan: list[Exception | int] = []

    def fetch(self, url: str, limit: int) -> bytes:
        raise NotImplementedError

    @contextlib.contextmanager
    def stream(self, url: str, start: int = 0) -> Iterator[Response]:
        self.asked.append(start)
        meets = self.plan.pop(0) if self.plan else self.fail_after
        if isinstance(meets, Exception):
            raise meets
        if start and self.ranges:
            yield Response(self.data[start:], 206, meets, self.on_read)
        else:
            yield Response(self.data, 200, meets, self.on_read)


def fetch(
    server: Server,
    target: Path,
    cancel: threading.Event | None = None,
    pause: threading.Event | None = None,
    waits: tuple[float, ...] = RETRY_WAITS,
) -> list[int]:
    seen: list[int] = []
    download_file(
        ASSET,
        target,
        server,
        lambda done, total: seen.append(done),
        cancel or threading.Event(),
        pause or threading.Event(),
        waits,
    )
    return seen


def test_a_broken_connection_keeps_the_part_and_the_next_download_goes_on_from_it(tmp_path: Path) -> None:
    target = tmp_path / "models" / "sample.gguf"
    server = Server()
    server.fail_after = 4096
    with pytest.raises(InstallError, match="connection reset"):
        fetch(server, target, waits=())  # not tried again by itself
    assert not target.exists()
    assert part_size(target) == 4096
    server.fail_after = None
    seen = fetch(server, target)
    assert server.asked == [0, 4096]  # the second asked only for the rest
    assert seen[0] == 4096
    assert seen[-1] == len(DATA)
    assert target.read_bytes() == DATA
    assert part_size(target) == 0  # the part took the file's name


def test_a_server_that_ignores_the_range_starts_the_file_over(tmp_path: Path) -> None:
    target = tmp_path / "sample.gguf"
    target.with_name(target.name + PART_SUFFIX).write_bytes(DATA[:3000])
    server = Server(ranges=False)
    seen = fetch(server, target)
    assert server.asked == [3000]
    assert 0 in seen  # the amount went back to nothing
    assert target.read_bytes() == DATA


def test_a_wrong_part_fails_its_checksum_and_is_deleted(tmp_path: Path) -> None:
    """The kept bytes are hashed with the rest, so a part that is not this file's beginning is caught at the end."""
    target = tmp_path / "sample.gguf"
    part = target.with_name(target.name + PART_SUFFIX)
    part.write_bytes(b"\0" * 3000)
    with pytest.raises(DigestMismatchError):
        fetch(Server(), target)
    assert not part.exists()
    assert not target.exists()


def test_a_wrong_file_fails_its_checksum_and_keeps_no_part(tmp_path: Path) -> None:
    target = tmp_path / "sample.gguf"
    with pytest.raises(DigestMismatchError):
        fetch(Server(data=bytes(reversed(DATA))), target)
    assert part_size(target) == 0
    assert not target.exists()


def test_cancel_deletes_the_part_and_pause_keeps_it(tmp_path: Path) -> None:
    target = tmp_path / "sample.gguf"
    cancel, pause = threading.Event(), threading.Event()
    server = Server()
    reads = 0

    def stop_after_three() -> None:
        nonlocal reads
        reads += 1
        if reads == 3:
            pause.set()

    server.on_read = stop_after_three
    with pytest.raises(InstallCancelledError):
        fetch(server, target, cancel, pause)
    assert part_size(target) == 2048  # the window closed: the part stays for the next time
    reads = 0
    pause.clear()
    server.on_read = lambda: cancel.set()
    with pytest.raises(InstallCancelledError):
        fetch(server, target, cancel, pause)
    assert part_size(target) == 0
    assert not target.exists()


def test_a_part_that_is_already_whole_is_only_checked(tmp_path: Path) -> None:
    target = tmp_path / "sample.gguf"
    target.with_name(target.name + PART_SUFFIX).write_bytes(DATA)
    server = Server()
    fetch(server, target)
    assert server.asked == []
    assert target.read_bytes() == DATA


def test_a_download_that_is_not_https_is_refused(tmp_path: Path) -> None:
    with pytest.raises(InstallError, match="not HTTPS"):
        download_file(
            Asset("http://example.org/sample.gguf", "sample.gguf", 1, None),
            tmp_path / "sample.gguf",
            Server(),
            lambda done, total: None,
            threading.Event(),
            threading.Event(),
        )


def refused() -> OSError:
    return ConnectionRefusedError("connection refused")


def status(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(URL, code, "answer", None, None)  # type: ignore[arg-type]


@pytest.fixture
def waited(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The waits between tries, recorded instead of slept."""
    seen: list[float] = []

    def wait(self: object, seconds: float) -> bool:
        seen.append(seconds)
        return False

    monkeypatch.setattr(install._Either, "wait", wait)
    return seen


def test_a_dropped_connection_goes_on_from_the_part_by_itself(tmp_path: Path, waited: list[float]) -> None:
    target = tmp_path / "sample.gguf"
    server = Server()
    server.plan = [2048, refused(), 1024, status(503), None]
    fetch(server, target)
    assert server.asked == [0, 2048, 2048, 3072, 3072]
    assert target.read_bytes() == DATA
    # Growing waits, started over by each try that brought new bytes.
    assert waited == [RETRY_WAITS[0], RETRY_WAITS[1], RETRY_WAITS[0], RETRY_WAITS[1]]


def test_it_gives_up_after_tries_that_bring_nothing_and_keeps_the_part(tmp_path: Path, waited: list[float]) -> None:
    target = tmp_path / "sample.gguf"
    server = Server()
    server.plan = [1024] + [refused() for _ in RETRY_WAITS] + [None]
    with pytest.raises(ConnectionDroppedError, match="connection refused"):
        fetch(server, target)
    assert len(server.asked) == len(RETRY_WAITS) + 1
    assert waited == list(RETRY_WAITS)
    assert part_size(target) == 1024  # the next download goes on from it


def test_new_bytes_start_the_count_over(tmp_path: Path, waited: list[float]) -> None:
    """Drops without progress around tries that brought bytes, more in all than the limit: still finished. The try
    that brought bytes and then broke off counts as the first of the drops after it."""
    target = tmp_path / "sample.gguf"
    server = Server()
    without = [refused() for _ in RETRY_WAITS[1:]]
    server.plan = [*without, 1024, *without, 1024, *without, None]
    fetch(server, target)
    assert target.read_bytes() == DATA


@pytest.mark.parametrize("code", [408, 429, 500, 503])
def test_a_busy_server_is_tried_again(tmp_path: Path, waited: list[float], code: int) -> None:
    server = Server()
    server.plan = [status(code), None]
    fetch(server, tmp_path / "sample.gguf")
    assert server.asked == [0, 0]


@pytest.mark.parametrize("code", [403, 404, 416])
def test_another_answer_of_the_server_is_not_tried_again(tmp_path: Path, waited: list[float], code: int) -> None:
    server = Server()
    server.plan = [status(code)]
    with pytest.raises(InstallError, match=str(code)) as raised:
        fetch(server, tmp_path / "sample.gguf")
    assert not isinstance(raised.value, ConnectionDroppedError)
    assert server.asked == [0]
    assert waited == []


def test_a_wrong_checksum_or_too_many_bytes_is_not_tried_again(tmp_path: Path, waited: list[float]) -> None:
    wrong = Server(data=bytes(reversed(DATA)))
    with pytest.raises(DigestMismatchError):
        fetch(wrong, tmp_path / "sample.gguf")
    larger = Server(data=DATA + b"more")
    with pytest.raises(InstallError, match="larger than the announced") as raised:
        fetch(larger, tmp_path / "sample.gguf")
    assert not isinstance(raised.value, ConnectionDroppedError)
    assert (wrong.asked, larger.asked, waited) == ([0], [0], [])


def test_a_disk_error_is_not_tried_again(tmp_path: Path, waited: list[float]) -> None:
    """A full drive or a part that cannot be written: another try would meet it again."""
    target = tmp_path / "sample.gguf"
    target.with_name(target.name + PART_SUFFIX).mkdir()  # in the way of the part, as a full drive would be
    server = Server()
    with pytest.raises(InstallError, match="could not write") as raised:
        fetch(server, target)
    assert not isinstance(raised.value, ConnectionDroppedError)
    assert server.asked == [0]
    assert waited == []


@pytest.mark.parametrize("stopped", ["cancel", "pause"])
def test_cancel_and_closing_end_the_wait_at_once(tmp_path: Path, stopped: str) -> None:
    """Cancel deletes the part; closing the window keeps it. The wait is real here, and long."""
    target = tmp_path / "sample.gguf"
    cancel, pause = threading.Event(), threading.Event()
    server = Server()
    server.plan = [1024, refused()]
    timer = threading.Timer(0.05, (cancel if stopped == "cancel" else pause).set)
    began = time.monotonic()
    timer.start()
    with pytest.raises(InstallCancelledError):
        download_file(ASSET, target, server, lambda done, total: None, cancel, pause, waits=(600.0,))
    assert time.monotonic() - began < 5
    assert server.asked == [0]
    assert part_size(target) == (0 if stopped == "cancel" else 1024)
