"""The llama.cpp server the app starts: a free port, loading, its own versus one found answering, stop and stop on
close, with stand-ins for the program, its output and the ports."""

from __future__ import annotations

import threading
from collections.abc import Sequence
from pathlib import Path

from showrunner.app.ai.server import STOP_SECONDS, LlamaServer, ServerState, ServerStatus
from showrunner.tools.process import ProgramNotFoundError

PROGRAM = Path("llama") / "llama-server.exe"
MODEL = Path("models") / "sample-7b-q4.gguf"


class FakeProcess:
    """A started server: running until stopped or until the test ends it (`alive = False`)."""

    def __init__(self) -> None:
        self._ended = threading.Event()
        self.stops: list[float] = []

    @property
    def alive(self) -> bool:
        return not self._ended.is_set()

    @alive.setter
    def alive(self, alive: bool) -> None:
        if not alive:
            self._ended.set()

    def running(self) -> bool:
        return self.alive

    def wait(self) -> None:
        self._ended.wait()

    def stop(self, grace: float) -> None:
        self.stops.append(grace)
        self.alive = False


class Machine:
    """The ports, the server's loading and its output file, as a test sets them."""

    def __init__(self, log: Path, taken: Sequence[int] = ()) -> None:
        self.log = log
        self.taken = set(taken)
        self.loaded = False
        self.started: list[list[str]] = []
        self.processes: list[FakeProcess] = []
        self.on_wait = lambda: None  # what happens while the server loads, one wait at a time

    def spawn(self, args: Sequence[str | Path], output: Path) -> FakeProcess:
        assert output == self.log
        self.started.append([str(a) for a in args])
        process = FakeProcess()
        self.processes.append(process)
        return process

    def server(self) -> LlamaServer:
        return LlamaServer(
            log=lambda: self.log,
            spawn=self.spawn,  # type: ignore[arg-type]  # a stand-in with the same two methods
            answers=lambda port: port in self.taken,
            ready=lambda port: self.loaded,
            sleep=lambda seconds: self.on_wait(),
        )


def test_start_serves_the_model_on_the_first_free_port_and_waits_until_it_has_loaded(tmp_path: Path) -> None:
    machine = Machine(tmp_path / "llama-server.log")
    server = machine.server()
    waits: list[ServerStatus] = []

    def load() -> None:
        waits.append(server.status())
        machine.loaded = len(waits) == 2

    machine.on_wait = load
    status = server.start(PROGRAM, MODEL)
    assert machine.started == [[str(PROGRAM), "-m", str(MODEL), "--host", "127.0.0.1", "--port", "9931"]]
    assert [w.state for w in waits] == [ServerState.STARTING, ServerState.STARTING]
    assert waits[0].model == str(MODEL)
    assert status == ServerStatus(ServerState.RUNNING, 9931, str(MODEL))


def test_a_taken_port_moves_it_to_the_next_and_both_taken_starts_nothing(tmp_path: Path) -> None:
    machine = Machine(tmp_path / "llama-server.log", taken=(9931,))
    machine.loaded = True
    assert machine.server().start(PROGRAM, MODEL).port == 8080
    machine = Machine(tmp_path / "llama-server.log", taken=(9931, 8080))
    status = machine.server().start(PROGRAM, MODEL)
    assert (status.state, status.ports_taken) == (ServerState.FAILED, True)
    assert machine.started == []


def test_a_server_that_ends_while_loading_did_not_start_and_says_why(tmp_path: Path) -> None:
    machine = Machine(tmp_path / "llama-server.log")
    machine.log.write_text(
        "0.00.009.012 I srv  llama_server: initializing ...\n"
        "0.00.475.819 E gguf_init_from_reader: invalid magic characters: 'not ', expected 'GGUF'\n"
        "0.00.504.243 E llama_model_load: error loading model: failed to load model\n"
        "0.00.504.903 E srv  server_run_i: exiting due to model loading error\n",
        encoding="utf-8",
    )
    server = machine.server()
    ended: list[bool] = []
    server.on_end = lambda: ended.append(True)
    machine.on_wait = lambda: setattr(machine.processes[0], "alive", False)
    status = server.start(PROGRAM, MODEL)
    assert status == ServerStatus(
        ServerState.FAILED, detail="gguf_init_from_reader: invalid magic characters: 'not ', expected 'GGUF'"
    )
    # A second Start tries again.
    machine.loaded = True
    assert server.start(PROGRAM, MODEL).state is ServerState.RUNNING


def test_a_program_that_cannot_be_started_fails_with_the_reason(tmp_path: Path) -> None:
    machine = Machine(tmp_path / "llama-server.log")

    def refuse(args: Sequence[str | Path], output: Path) -> FakeProcess:
        raise ProgramNotFoundError("not a program", [str(a) for a in args])

    machine.spawn = refuse  # type: ignore[method-assign]
    status = machine.server().start(PROGRAM, MODEL)
    assert (status.state, status.detail) == (ServerState.FAILED, "not a program")


def test_a_running_server_that_ends_by_itself_is_stopped_not_failed_and_says_so_at_once(tmp_path: Path) -> None:
    machine = Machine(tmp_path / "llama-server.log")
    machine.loaded = True
    server = machine.server()
    ended = threading.Event()
    server.on_end = ended.set
    server.start(PROGRAM, MODEL)
    machine.processes[0].alive = False
    assert ended.wait(5)  # told as it ends, with no one asking on a timer
    assert server.status() == ServerStatus(ServerState.STOPPED)


def test_a_server_stopped_by_the_app_is_not_told_as_ending_by_itself(tmp_path: Path) -> None:
    machine = Machine(tmp_path / "llama-server.log")
    machine.loaded = True
    server = machine.server()
    ended: list[bool] = []
    server.on_end = lambda: ended.append(True)
    server.start(PROGRAM, MODEL)
    server.stop()
    threading.Event().wait(0.2)
    assert ended == []


def test_stop_ends_the_own_server_and_gives_it_the_grace_time(tmp_path: Path) -> None:
    machine = Machine(tmp_path / "llama-server.log")
    machine.loaded = True
    server = machine.server()
    server.start(PROGRAM, MODEL)
    server.stop()
    assert machine.processes[0].stops == [STOP_SECONDS]
    assert server.status() == ServerStatus(ServerState.STOPPED)
    # Nothing is held any more, so a second stop (the window's close) ends nothing.
    server.stop()
    assert machine.processes[0].stops == [STOP_SECONDS]


def test_stop_while_loading_ends_the_wait(tmp_path: Path) -> None:
    machine = Machine(tmp_path / "llama-server.log")
    server = machine.server()
    machine.on_wait = server.stop
    status = server.start(PROGRAM, MODEL)
    assert status == ServerStatus(ServerState.STOPPED)
    assert machine.processes[0].stops == [STOP_SECONDS]


def test_a_server_found_answering_is_never_the_apps_and_never_stopped(tmp_path: Path) -> None:
    """Someone else's server on 9931: the app's own goes to 8080, and Stop (or the close) ends only that one."""
    machine = Machine(tmp_path / "llama-server.log", taken=(9931,))
    server = machine.server()
    assert server.status().state is ServerState.STOPPED  # answering is not the app's: nothing to stop
    server.stop()
    assert machine.processes == []
    machine.loaded = True
    server.start(PROGRAM, MODEL)
    server.stop()
    assert [p.stops for p in machine.processes] == [[STOP_SECONDS]]


def test_after_close_a_start_still_on_its_way_starts_nothing(tmp_path: Path) -> None:
    """The window closed while a Start was still finding the program: the server it would start never runs."""
    machine = Machine(tmp_path / "llama-server.log")
    machine.loaded = True
    server = machine.server()
    server.start(PROGRAM, MODEL)
    server.close()
    assert machine.processes[0].stops == [STOP_SECONDS]
    assert server.start(PROGRAM, MODEL).state is ServerState.STOPPED
    assert len(machine.started) == 1


def test_a_second_start_while_one_runs_starts_nothing(tmp_path: Path) -> None:
    machine = Machine(tmp_path / "llama-server.log")
    machine.loaded = True
    server = machine.server()
    server.start(PROGRAM, MODEL)
    assert server.start(PROGRAM, MODEL).state is ServerState.RUNNING
    assert len(machine.started) == 1


def test_status_may_be_read_from_another_thread_while_it_loads(tmp_path: Path) -> None:
    machine = Machine(tmp_path / "llama-server.log")
    server = machine.server()
    loading, release = threading.Event(), threading.Event()

    def wait() -> None:
        loading.set()
        release.wait(5)
        machine.loaded = True

    machine.on_wait = wait
    thread = threading.Thread(target=server.start, args=(PROGRAM, MODEL))
    thread.start()
    assert loading.wait(5)
    assert server.status().state is ServerState.STARTING
    release.set()
    thread.join(5)
    assert server.status().state is ServerState.RUNNING
    server.stop()
