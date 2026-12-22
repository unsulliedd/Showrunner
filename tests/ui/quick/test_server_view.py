"""The llama.cpp server as the window shows it: when it speaks of llama.cpp, the Server line state by state, Start and
Start elsewhere, and Start and Stop through the view with a stand-in server."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from showrunner.app.ai import AI, AiStatus, ServerState, ServerStatus, default_model
from showrunner.app.settings.app_settings import load_settings, save_settings
from showrunner.tools.ai import AiError, ChatAnswer, ChatRequest, ErrorKind
from showrunner.ui.quick.server import LlamaServerView, chosen, offer, server_line
from showrunner.ui.quick.window import WindowController

STOPPED = ServerStatus(ServerState.STOPPED)
MODEL_FILE = str(Path("models") / "sample-7b-q4.gguf")


class Backend:
    """An AI server that answers or not, on a given port."""

    def __init__(self, name: str, running: bool = False, port: int = 9931) -> None:
        self.name = name
        self.running = running
        self.port = port

    def models(self) -> list[str]:
        if not self.running:
            raise AiError(ErrorKind.UNREACHABLE, "refused")
        return ["model.gguf"]

    def version(self) -> str:
        return ""

    def chat(self, request: ChatRequest, cancel: object = None) -> ChatAnswer:
        raise NotImplementedError


@pytest.fixture
def servers(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    return stand_in_servers(monkeypatch)


def stand_in_servers(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Ollama and llama.cpp as given, the one preferred in Settings, then a check as the window's would make."""

    def set_up(preferred: str = "", ollama: bool = False, llama: bool = False, port: int = 9931) -> None:
        if load_settings().value.ai_backend != preferred:  # fewer writes beside the window's own reads
            save_settings(replace(load_settings().value, ai_backend=preferred))
        monkeypatch.setattr(AI, "backends", (Backend("ollama", ollama), Backend("llama_cpp", llama, port)))
        AI.check()

    return set_up


def test_with_nothing_preferred_llama_cpp_is_spoken_of_only_where_its_program_is_found(
    servers: Callable[..., None],
) -> None:
    servers()
    assert chosen(STOPPED, True)
    assert offer(STOPPED, True) == "Start"
    # Not found here: the window says what it said before, with no Start.
    assert not chosen(STOPPED, False)
    assert offer(STOPPED, False) == ""


def test_an_explicit_ollama_preference_never_speaks_of_llama_cpp(servers: Callable[..., None]) -> None:
    servers(preferred="ollama")
    assert not chosen(STOPPED, True)
    assert offer(STOPPED, True) == ""


def test_llama_cpp_preferred_shows_the_block_even_without_its_program(servers: Callable[..., None]) -> None:
    servers(preferred="llama_cpp")
    assert chosen(STOPPED, False)
    line = server_line(STOPPED, False, MODEL_FILE)
    assert (line["key"], line["state"], line["note"], line["get"]) == (
        "missing",
        "Not found",
        "llama.cpp server is not installed.",
        True,
    )
    # And with no program there is nothing to start.
    assert offer(STOPPED, False) == ""


def test_while_ollama_answers_the_block_follows_the_backend_in_use(servers: Callable[..., None]) -> None:
    servers(ollama=True)
    assert not chosen(STOPPED, True)
    # The app's own server shows while it starts or runs, whatever is in use.
    assert chosen(ServerStatus(ServerState.STARTING, 9931, "sample-7b-q4"), True)


def test_llama_cpp_picked_shows_its_block_while_ollama_answers_and_is_used_meanwhile(
    servers: Callable[..., None],
) -> None:
    servers(preferred="llama_cpp", ollama=True)
    assert AI.backend.name == "ollama"  # AI work goes on with Ollama until llama.cpp answers
    assert chosen(STOPPED, True)
    line = server_line(STOPPED, True, MODEL_FILE)
    assert (line["key"], line["start"]) == ("stopped", True)
    # Nothing says "not running" while Ollama answers, so nothing elsewhere offers a Start.
    assert offer(STOPPED, True) == ""


def test_the_server_line_state_by_state(servers: Callable[..., None]) -> None:
    servers(preferred="llama_cpp")
    stopped = server_line(STOPPED, True, MODEL_FILE)
    assert (stopped["state"], stopped["note"], stopped["start"], stopped["stop"]) == (
        "Not running",
        "on port 9931, or 8080 when 9931 is taken",
        True,
        False,
    )
    starting = server_line(ServerStatus(ServerState.STARTING, 9931, "sample-7b-q4"), True, MODEL_FILE)
    assert (starting["state"], starting["note"], starting["tone"], starting["stop"]) == (
        "Starting",
        "loading sample-7b-q4…",
        "change",
        True,
    )
    running = server_line(ServerStatus(ServerState.RUNNING, 8080, "sample-7b-q4"), True, MODEL_FILE)
    assert (running["state"], running["note"], running["tone"], running["stop"], running["start"]) == (
        "Running",
        "started by Showrunner on port 8080; stopped when Showrunner closes",
        "add",
        True,
        False,
    )
    failed = server_line(ServerStatus(ServerState.FAILED, detail="failed to load model"), True, MODEL_FILE)
    assert (failed["state"], failed["detail"], failed["tone"], failed["start"]) == (
        "Did not start",
        "failed to load model",
        "drop",
        True,
    )
    taken = server_line(ServerStatus(ServerState.FAILED, ports_taken=True), True, MODEL_FILE)
    assert (taken["note"], taken["detail"]) == ("Ports 9931 and 8080 are both taken by other programs.", "")


def test_a_server_someone_else_started_shows_as_running_with_no_stop(servers: Callable[..., None]) -> None:
    servers(llama=True, port=8080)
    line = server_line(STOPPED, True, MODEL_FILE)
    assert (line["key"], line["state"], line["note"], line["stop"], line["start"]) == (
        "outside",
        "Running",
        "on port 8080, started outside Showrunner; Showrunner leaves it running",
        False,
        False,
    )
    assert offer(STOPPED, True) == ""


class FakeServer:
    """The app's server, started at once; records starts, stops and closes."""

    def __init__(self, ends: ServerState = ServerState.RUNNING) -> None:
        self.ends = ends
        self.now = STOPPED
        self.started: list[tuple[Path, Path]] = []
        self.stops = 0
        self.closes = 0

    def status(self) -> ServerStatus:
        return self.now

    def start(self, executable: Path, model: Path) -> ServerStatus:
        self.started.append((executable, model))
        self.now = ServerStatus(self.ends, 9931, str(model))
        return self.now

    def stop(self) -> None:
        self.stops += 1
        self.now = STOPPED

    on_end: Callable[[], None] = staticmethod(lambda: None)  # type: ignore[assignment]

    def close(self) -> None:
        self.closes += 1
        self.stop()


def view(server: FakeServer, found: Path | None, pages: list[str], asked: list[int]) -> LlamaServerView:
    return LlamaServerView(
        lambda: pages.append("ai"),
        lambda: asked.append(1),
        lambda: AI.ended("llama_cpp"),
        server=server,  # type: ignore[arg-type]  # a stand-in with the same three methods
        find=lambda: found,
    )


def test_start_runs_the_program_found_with_the_chosen_model_and_asks_the_ai_servers_again(
    qapp: QApplication, qtbot: QtBot, servers: Callable[..., None]
) -> None:
    servers(preferred="llama_cpp")
    server, pages, asked = FakeServer(), [], []
    shown = view(server, Path("llama-server.exe"), pages, asked)
    shown.take_status(True)
    shown.set_model_file(MODEL_FILE)
    with qtbot.waitSignal(shown.changed):
        shown.start()
    assert shown.state["key"] == "starting" or server.started  # Starting at once, before the job reaches the server
    qtbot.waitUntil(lambda: bool(asked))
    assert server.started == [(Path("llama-server.exe"), Path(MODEL_FILE))]
    # Loaded, but until the AI watch hears it nothing uses it: still starting, for every view.
    assert shown.state["key"] == "starting"
    servers(preferred="llama_cpp", llama=True)
    assert shown.state["key"] == "running"
    assert shown.offer == ""
    shown.stop()
    assert server.stops == 1
    assert shown.state["key"] == "stopped"
    assert pages == []


def test_start_without_the_program_opens_the_ai_page_instead(
    qapp: QApplication, qtbot: QtBot, servers: Callable[..., None]
) -> None:
    servers(preferred="llama_cpp")
    server, pages, asked = FakeServer(), [], []
    shown = view(server, None, pages, asked)
    shown.take_status(False)
    shown.start()
    assert (pages, server.started) == (["ai"], [])
    # The program went missing since it was last found: nothing starts and the page says so.
    shown.take_status(True)
    shown.set_model_file(MODEL_FILE)
    shown.start()
    qtbot.waitUntil(lambda: len(pages) == 2)
    assert server.started == []
    assert shown.state["key"] == "missing"


def test_the_check_finds_the_program_in_the_background(
    qapp: QApplication, qtbot: QtBot, servers: Callable[..., None]
) -> None:
    servers(preferred="llama_cpp")
    shown = view(FakeServer(), Path("llama-server.exe"), [], [])
    assert shown.state["key"] == "checking"
    with qtbot.waitSignal(shown.changed):
        shown.check()
    assert shown.state["key"] == "stopped"


def test_after_stop_the_line_reads_stopped_until_a_new_answer_says_otherwise(
    qapp: QApplication, servers: Callable[..., None]
) -> None:
    """The last answer held the app's own server: it goes with the stop, so nothing reads it as someone else's."""
    servers(preferred="llama_cpp", llama=True)
    server, asked = FakeServer(), []
    shown = view(server, Path("llama-server.exe"), [], asked)
    shown.take_status(True)
    shown.set_model_file(MODEL_FILE)
    server.now = ServerStatus(ServerState.RUNNING, 9931, "sample-7b-q4")
    assert shown.state["key"] == "running"
    shown.stop()
    assert shown.state["key"] == "stopped"
    # A check asked after the stop that still finds a llama.cpp server: that one is someone else's.
    AI.check()
    assert shown.state["key"] == "outside"


def test_the_page_hears_at_once_when_the_apps_own_server_ends_by_itself(
    qapp: QApplication, qtbot: QtBot, servers: Callable[..., None]
) -> None:
    servers(preferred="llama_cpp", llama=True)
    server, asked = FakeServer(), []
    shown = view(server, Path("llama-server.exe"), [], asked)
    shown.take_status(True)
    shown.set_model_file(MODEL_FILE)
    server.now = ServerStatus(ServerState.RUNNING, 9931, "sample-7b-q4")
    assert shown.state["key"] == "running"
    server.now = STOPPED  # it died
    with qtbot.waitSignal(shown.changed):
        threading.Thread(target=server.on_end).start()  # as the server's own watch thread calls it
    assert asked == [1]
    assert shown.state["key"] == "stopped"  # not someone else's: the ended server's answer went with it


def test_stop_moves_the_status_bar_the_backend_line_the_card_and_the_plans_at_once(
    controller: WindowController, servers: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    from showrunner.tools.dependencies.detect import DependencyStatus, State

    servers(preferred="llama_cpp", llama=True)
    # The check the stop asks for has not landed yet: what the page shows comes from the stop alone.
    monkeypatch.setattr(controller.found, "check_ai", lambda now=False: None)
    settings = controller.settings
    settings.programs_view._show(
        {"llama_cpp": DependencyStatus("llama_cpp", State.FOUND, Path("llama") / "llama-server.exe")}
    )
    server = FakeServer()
    server.now = ServerStatus(ServerState.RUNNING, 9931, "sample-7b-q4")
    settings.server_view.server = server  # type: ignore[assignment]
    settings.server_view.stop()
    # No AI answer has landed since: every place follows the stop already.
    assert AI.status() == AiStatus("llama_cpp", False, detail="ended")
    assert default_model() == ""  # a plan made now does not use the stopped server
    assert settings.ai["state"].startswith("llama.cpp server is not running")
    row = next(r for r in controller.status_programs if r["id"] == "llama_cpp")
    assert row["status"] == "llama.cpp server is not running"
    assert settings.programs_view.statuses["llama_cpp"].state is State.STOPPED


def test_the_status_bar_says_the_apps_server_is_starting_while_nothing_else_answers(
    controller: WindowController, servers: Callable[..., None]
) -> None:
    servers(preferred="llama_cpp")
    server = FakeServer()
    server.now = ServerStatus(ServerState.STARTING, 9931, "sample-7b-q4")
    controller.settings.server_view.server = server  # type: ignore[assignment]
    row = next(r for r in controller.status_programs if r["id"] == "llama_cpp")
    assert row["status"] == "llama.cpp server is starting"
    # With Ollama answering it is the one in use, and the status bar keeps naming it.
    servers(preferred="llama_cpp", ollama=True)
    assert [r["status"] for r in controller.status_programs][-1].startswith("Ollama")


def test_starting_llama_cpp_while_ollama_answers_says_ollama_is_used_until_it_has_loaded(
    controller: WindowController, servers: Callable[..., None]
) -> None:
    servers(preferred="llama_cpp", ollama=True)
    server = FakeServer()
    server.now = ServerStatus(ServerState.STARTING, 9931, "sample-7b-q4")
    controller.settings.server_view.server = server  # type: ignore[assignment]
    assert controller.settings.ai["state"] == (
        "llama.cpp server is starting, so Ollama translates and re-splits until it has loaded its model."
    )


def test_the_model_row_says_whose_model_it_shows_while_another_is_used_meanwhile(
    controller: WindowController, servers: Callable[..., None]
) -> None:
    servers(preferred="llama_cpp", ollama=True)
    assert controller.settings.ai["model_of"] == "Ollama's, used until llama.cpp server runs"
    servers(preferred="ollama", ollama=True)
    assert controller.settings.ai["model_of"] == ""


def test_a_loading_server_heard_on_its_own_port_runs_and_one_heard_elsewhere_does_not(
    qapp: QApplication, servers: Callable[..., None]
) -> None:
    server = FakeServer()
    shown = view(server, Path("llama-server.exe"), [], [])
    shown.take_status(True)
    shown.set_model_file(MODEL_FILE)
    server.now = ServerStatus(ServerState.STARTING, 9931, "sample-7b-q4")
    servers(preferred="llama_cpp", llama=True, port=9931)  # its own port answers before its loading wait saw it
    assert shown.state["key"] == "running"
    servers(preferred="llama_cpp", llama=True, port=8080)  # someone else's server answers: this one still loads
    assert shown.state["key"] == "starting"


def test_the_backend_line_says_the_apps_server_is_starting(controller: WindowController) -> None:
    server = FakeServer()
    server.now = ServerStatus(ServerState.STARTING, 9931, "sample-7b-q4")
    controller.settings.server_view.server = server  # type: ignore[assignment]
    assert controller.settings.ai["state"].startswith("llama.cpp server is starting.")


def test_the_status_bar_names_the_servers_as_the_ai_page_does(
    controller: WindowController, servers: Callable[..., None]
) -> None:
    servers()
    row = next(r for r in controller.status_programs if r["id"] == "ollama")
    assert row["status"] == "Ollama or llama.cpp server is not running"


def test_the_server_cards_on_programs_follow_the_servers_answers(
    controller: WindowController, servers: Callable[..., None], qtbot: QtBot
) -> None:
    from showrunner.tools.dependencies.detect import DependencyStatus, State

    servers()
    programs = controller.settings.programs_view
    program = Path("llama") / "llama-server.exe"
    programs._show({"llama_cpp": DependencyStatus("llama_cpp", State.STOPPED, program, version="7412")})
    # An answer asked earlier may land first; the card follows whichever answer is the last.
    servers(llama=True)
    controller.found.check_ai(now=True)
    qtbot.waitUntil(lambda: programs.statuses["llama_cpp"].state is State.FOUND)
    servers()
    controller.found.check_ai(now=True)
    qtbot.waitUntil(lambda: programs.statuses["llama_cpp"].state is State.STOPPED)


def test_the_window_stops_only_its_own_server_as_it_closes(controller: WindowController) -> None:
    server = FakeServer()
    controller.settings.server_view.server = server  # type: ignore[assignment]
    controller.stop_server()
    assert (server.stops, server.closes) == (1, 1)


def test_programs_tell_the_view_whether_llama_cpp_is_found(
    controller: WindowController, servers: Callable[..., None]
) -> None:
    from showrunner.tools.dependencies.detect import DependencyStatus, State

    servers()
    settings = controller.settings
    programs = settings.programs_view
    programs._show({"llama_cpp": DependencyStatus("llama_cpp", State.STOPPED, Path("llama") / "llama-server.exe")})
    assert settings.server_view.state["shown"]
    programs._show({"llama_cpp": DependencyStatus("llama_cpp", State.MISSING)})
    assert not settings.server_view.state["shown"]


def test_status_is_unchanged_for_a_check_that_finds_the_server_answering(servers: Callable[..., None]) -> None:
    servers(preferred="llama_cpp", llama=True)
    assert AI.status() == AiStatus("llama_cpp", True, ("model.gguf",))
    assert chosen(STOPPED, False)
