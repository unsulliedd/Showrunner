"""The llama.cpp server the app starts on a click, and only that one.

A server is the app's own only while the app holds its process (`Spawned`), never by its port or the name of its
program: a server someone else started, on either port, is used while it answers and never stopped. The app's own
server is stopped by `stop`, which the window calls as it closes; on Windows the process also sits in a job object that
ends it when the app's process ends, so a crash leaves no server holding the video memory.
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from showrunner.app.storage.paths import llama_log_path
from showrunner.tools.ai.llamacpp import PORTS, answers, failure_line, ready, server_command
from showrunner.tools.process import ProcessError, Spawned, spawn

# How long a stopped server is given to end before it is ended.
STOP_SECONDS = 3.0
# How often a loading server is asked whether its model is loaded.
_WAIT_SECONDS = 0.25

type Spawn = Callable[[Sequence[str | Path], Path], Spawned]


class ServerState(StrEnum):
    STOPPED = "stopped"
    STARTING = "starting"  # looking for a free port, or loading the model
    RUNNING = "running"
    FAILED = "failed"  # ended before it answered, could not be started, or found both ports taken


@dataclass(frozen=True, slots=True)
class ServerStatus:
    state: ServerState
    port: int = 0  # while it loads or runs
    model: str = ""  # the model file's path, while it loads or runs
    detail: str = ""  # where it failed: the line it printed that says why, or why it could not be started
    ports_taken: bool = False  # where it failed: every port already answered, so nothing was started


class LlamaServer:
    """At most one server the app started. `start` blocks until the server answers, ends or is stopped, so it runs
    off the window's thread; `status` and `stop` may be called from any thread meanwhile. `on_end` is called, on a
    thread of its own, when the server ends by itself (it failed to load, or died while running), so a window can
    look again at once instead of asking on a timer."""

    def __init__(
        self,
        log: Callable[[], Path] = llama_log_path,
        spawn: Spawn = spawn,
        answers: Callable[[int], bool] = answers,
        ready: Callable[[int], bool] = ready,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._log = log
        self._spawn = spawn
        self._answers = answers
        self._ready = ready
        self._sleep = sleep
        self._lock = threading.Lock()
        self._process: Spawned | None = None
        self._probing = False  # a start looks for a free port; no process yet
        self._loaded = False
        self._port = 0
        self._model = ""
        self._failed = False
        self._detail = ""
        self._ports_taken = False
        self._closed = False  # the window closed: no start may begin any more
        self.on_end: Callable[[], None] = lambda: None

    def status(self) -> ServerStatus:
        with self._lock:
            process = self._process
            if process is not None and not process.running():
                # Ended by itself: before it answered, it did not start; after, it simply stopped.
                self._process = None
                process.stop(0)
                if not self._loaded:
                    self._failed, self._detail = True, failure_line(self._log())
                self._loaded = False
            return self._status_unlocked()

    def start(self, executable: Path, model: Path) -> ServerStatus:
        """Serve `model` on the first port where nothing answers, and wait until it has loaded, has ended, or was
        stopped. Does nothing while a server of the app's starts or runs."""
        with self._lock:
            if self._closed or self._process is not None or self._probing:
                return self._status_unlocked()
            self._probing, self._loaded = True, False
            self._failed, self._detail, self._ports_taken = False, "", False
            self._model = str(model)
        port = next((port for port in PORTS if not self._answers(port)), 0)
        with self._lock:
            if not self._probing:
                return self._status_unlocked()  # stopped meanwhile
            self._probing = False
            if not port:
                self._failed, self._ports_taken = True, True
                return self._status_unlocked()
            log = self._log()
            try:
                log.parent.mkdir(parents=True, exist_ok=True)
                process = self._spawn(server_command(executable, model, port), log)
            except (ProcessError, OSError) as error:
                self._failed, self._detail = True, str(error)
                return self._status_unlocked()
            self._process, self._port = process, port
        threading.Thread(target=self._watch, args=(process,), daemon=True).start()
        while True:
            with self._lock:
                if self._process is not process:
                    break  # stopped
            if not process.running():
                break  # `status` tells why
            if self._ready(port):
                with self._lock:
                    if self._process is process:
                        self._loaded = True
                break
            self._sleep(_WAIT_SECONDS)
        return self.status()

    def stop(self) -> None:
        """Stop the app's own server, loading or running; a server someone else started is not the app's to stop."""
        with self._lock:
            process, self._process = self._process, None
            self._probing = self._loaded = self._failed = False
        if process is not None:
            process.stop(STOP_SECONDS)

    def close(self) -> None:
        """Stop the app's own server for good, as the window closes: a start still finding the program afterwards
        starts nothing."""
        with self._lock:
            self._closed = True
        self.stop()

    def _watch(self, process: Spawned) -> None:
        """Waits for the process to end; tells `on_end` where it ended by itself, not by `stop`."""
        process.wait()
        with self._lock:
            ended_by_itself = self._process is process
        if ended_by_itself:
            with contextlib.suppress(RuntimeError):  # the window that listened has closed
                self.on_end()

    def _status_unlocked(self) -> ServerStatus:
        """The state as last seen, for a caller that holds the lock."""
        if self._process is not None:
            state = ServerState.RUNNING if self._loaded else ServerState.STARTING
            return ServerStatus(state, self._port, self._model)
        if self._probing:
            return ServerStatus(ServerState.STARTING, 0, self._model)
        if self._failed:
            return ServerStatus(ServerState.FAILED, detail=self._detail, ports_taken=self._ports_taken)
        return ServerStatus(ServerState.STOPPED)
