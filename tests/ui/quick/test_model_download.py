"""The model Showrunner brings for llama.cpp, as the window shows it: the Model file menu, Download and start with its
question, the download on the Server line and in every place that says "not running", Cancel, a bad file, too little
space, the tick in llama.cpp's own download question, and the app model's name where the server serves it. Nothing is
downloaded: a stand-in takes the download's place."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pytestqt.qtbot import QtBot

from showrunner.app.ai import AI, ServerState, ServerStatus
from showrunner.app.ai import models as app_models
from showrunner.app.storage.paths import models_dir
from showrunner.tools.ai.models import QWEN_4B, QWEN_9B, AppModel
from showrunner.tools.dependencies.install import Asset, DigestMismatchError, DownloadPlan, InstallCancelledError
from showrunner.tools.dependencies.specs import SPEC_BY_ID
from showrunner.ui.quick.preview import model_name
from showrunner.ui.quick.server import LlamaServerView
from showrunner.ui.quick.window import WindowController

from .test_server_view import FakeServer, stand_in_servers

GB = 1_000_000_000


class Download:
    """Takes the download's place: holds until the test lets it end, with a file or an error."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.result: object = None
        self.pause: threading.Event | None = None
        self.models: list[AppModel] = []

    def __call__(self, model: AppModel, progress: Any, cancel: threading.Event, pause: threading.Event) -> Path:
        self.models.append(model)
        self.pause = pause
        path = app_models.model_path(model)  # now, as the real one: later the data folder may be another test's
        self.started.set()
        while not self.release.wait(0.02):
            if cancel.is_set() or pause.is_set():
                raise InstallCancelledError("cancelled")
        if isinstance(self.result, Exception):
            raise self.result
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"GGUF")
        return path


@pytest.fixture
def servers(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    return stand_in_servers(monkeypatch)


@pytest.fixture
def view(
    controller: WindowController, servers: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> LlamaServerView:
    servers(preferred="llama_cpp")
    monkeypatch.setattr(app_models, "free_space", lambda: 100 * GB)  # whatever this machine has
    shown = controller.settings.server_view
    shown.server = FakeServer()  # type: ignore[assignment]
    shown._find = lambda: Path("llama") / "llama-server.exe"
    shown.take_status(True)
    return shown


@pytest.fixture
def download(view: LlamaServerView) -> Download:
    stand_in = Download()
    view._fetch = stand_in
    return stand_in


def test_an_empty_setting_means_the_9b_and_the_menu_lists_both_models_then_another_file(view: LlamaServerView) -> None:
    shown = view.state["model"]
    assert (shown["text"], shown["note"], shown["own"]) == ("Qwen3.5 9B", "Not downloaded yet, 6.2 GB", False)
    assert [(r["name"], r["size"], r["line"], r["checked"]) for r in shown["models"]] == [
        ("Qwen3.5 9B", "6.2 GB", "Recommended with 8 GB of video memory", True),
        ("Qwen3.5 4B", "3.0 GB", "Smaller and faster, for less video memory", False),
    ]
    line = view.state
    assert (line["key"], line["start"], line["start_text"], line["note"]) == ("stopped", True, "Download and start", "")


def test_a_file_of_ones_own_stays_chosen_and_says_its_folder(view: LlamaServerView, tmp_path: Path) -> None:
    own = tmp_path / "elsewhere" / "sample-7b-q4_k_m.gguf"
    view.set_model_file(str(own))
    shown = view.state["model"]
    assert (shown["text"], shown["note"], shown["note_mono"], shown["own"]) == (own.name, str(own.parent), True, True)
    assert not any(row["checked"] for row in shown["models"])
    assert view.state["start_text"] == "Start"  # never downloaded: it fails at Start if it is not there
    view.pick_model(QWEN_4B.id)
    assert view.state["model"]["text"] == "Qwen3.5 4B"
    assert app_models.chosen_path(controller_setting()) == models_dir() / QWEN_4B.file.name


def controller_setting() -> str:
    from showrunner.app.settings.app_settings import load_settings

    return load_settings().value.llama_model_file


def test_start_with_the_model_missing_asks_once_then_downloads_and_starts(
    view: LlamaServerView, download: Download, controller: WindowController, qtbot: QtBot
) -> None:
    view.start()
    question = view.question
    assert (question["title"], question["yes"]) == ("Download Qwen3.5 9B?", "Download")
    assert question["text"] == (
        "6.2 GB from huggingface.co into Showrunner's models folder. The server starts when it is done."
    )
    assert download.models == []  # nothing before the yes
    view.answer(True)
    assert download.started.wait(5)
    view._on_progress(2_100_000_000)
    # Every place says the same at this moment.
    line = view.state
    assert (line["key"], line["state"], line["note"], line["cancel"], line["start"]) == (
        "downloading",
        "Downloading",
        "2.1 of 6.2 GB",
        True,
        False,
    )
    assert line["progress"] == pytest.approx(2.1 / 6.169341984)
    said = "Qwen3.5 9B is downloading, 2.1 of 6.2 GB"
    assert view.downloading == said  # the Subtitles note and Preview's notice say this in place of a Start
    assert view.offer == ""
    assert controller.settings.ai["state"] == (
        "Qwen3.5 9B is downloading for llama.cpp server. Translating and re-splitting wait until it has started."
    )
    bar = next(r for r in controller.status_programs if r["id"] == "llama_cpp")
    assert bar["status"] == said
    download.release.set()
    qtbot.waitUntil(lambda: len(view.server.started) == 1)  # type: ignore[attr-defined]
    assert view.server.started[0][1] == models_dir() / QWEN_9B.file.name  # type: ignore[attr-defined]
    assert view.state["model"]["note"] == ""


def test_while_ollama_answers_the_download_says_ollama_is_used_meanwhile(
    view: LlamaServerView,
    download: Download,
    controller: WindowController,
    servers: Callable[..., None],
) -> None:
    servers(preferred="llama_cpp", ollama=True)
    view.download(QWEN_9B, then_start=True)
    assert download.started.wait(5)
    assert controller.settings.ai["state"] == (
        "Qwen3.5 9B is downloading for llama.cpp server, so Ollama translates and re-splits meanwhile."
    )
    assert [r["status"] for r in controller.status_programs][-1].startswith("Ollama")
    assert view.state["key"] == "downloading"
    view.cancel_download()


def test_cancel_goes_back_to_download_and_start(view: LlamaServerView, download: Download, qtbot: QtBot) -> None:
    view.download(QWEN_9B, then_start=True)
    assert download.started.wait(5)
    view.cancel_download()
    qtbot.waitUntil(lambda: view.state["key"] != "downloading")
    line = view.state
    assert (line["key"], line["note"], line["start_text"]) == ("stopped", "", "Download and start")
    assert view.server.started == []  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (
            DigestMismatchError("no match"),
            "The downloaded file did not match its published SHA-256 and was deleted.",
        ),
        (
            ConnectionResetError("connection reset"),
            "The download broke off (connection reset). What came is kept; Download and start goes on from it.",
        ),
    ],
    ids=["wrong-file", "broken-off"],
)
def test_a_download_that_did_not_end_well_says_why_and_starts_nothing(
    view: LlamaServerView, download: Download, qtbot: QtBot, error: Exception, said: str
) -> None:
    download.result = error
    download.release.set()
    view.download(QWEN_9B, then_start=True)
    qtbot.waitUntil(lambda: view.state["key"] != "downloading")
    line = view.state
    assert (line["key"], line["state"], line["note"], line["tone"]) == (
        "download_failed",
        "Did not download",
        said,
        "drop",
    )
    assert view.server.started == []  # type: ignore[attr-defined]


@pytest.mark.parametrize("meanwhile", ["nothing", "another app model", "a file of ones own"])
def test_the_server_starts_after_the_download_only_where_its_model_is_still_chosen(
    view: LlamaServerView, download: Download, qtbot: QtBot, tmp_path: Path, meanwhile: str
) -> None:
    """Another model chosen while the 9B downloads: the 9B stays in the models folder; nothing is asked or started."""
    view.download(QWEN_9B, then_start=True)
    assert download.started.wait(5)
    if meanwhile == "another app model":
        view.pick_model(QWEN_4B.id)
    elif meanwhile == "a file of ones own":
        own = tmp_path / "own.gguf"
        own.write_bytes(b"GGUF")
        view.set_model_file(str(own))
    download.release.set()
    qtbot.waitUntil(lambda: view.state["key"] != "downloading")
    assert app_models.model_path(QWEN_9B).is_file()
    if meanwhile == "nothing":
        qtbot.waitUntil(lambda: len(view.server.started) == 1)  # type: ignore[attr-defined]
        return
    assert view.question == {}  # the 4B is not asked about
    assert not view._asked
    assert view.server.started == []  # type: ignore[attr-defined]


def test_the_server_line_names_the_model_it_loads(view: LlamaServerView, tmp_path: Path) -> None:
    """An app model by its own name, a file of one's own by the file's name; from the click on."""
    view._asked = True
    assert view.state["note"] == "loading Qwen3.5 9B…"
    view._asked = False
    view.server.now = ServerStatus(ServerState.STARTING, 9931, str(app_models.model_path(QWEN_4B)))  # type: ignore[attr-defined]
    assert view.state["note"] == "loading Qwen3.5 4B…"
    view.server.now = ServerStatus(ServerState.STARTING, 9931, str(tmp_path / "sample-7b-q4.gguf"))  # type: ignore[attr-defined]
    assert view.state["note"] == "loading sample-7b-q4…"


def test_too_little_space_is_said_before_the_question(
    view: LlamaServerView, download: Download, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_models, "free_space", lambda: 1_300_000_000)
    view.start()
    question = view.question
    said = "Not enough free space for Qwen3.5 9B: 6.2 GB needed, 1.3 GB free."
    assert (question["title"], question["text"], question["yes"]) == ("Not enough free space", said, "")
    assert view.state["note"] == said
    view.answer(True)
    assert download.models == []


def test_closing_the_window_pauses_the_download(view: LlamaServerView, download: Download) -> None:
    view.download(QWEN_9B, then_start=True)
    assert download.started.wait(5)
    view.close()
    assert download.pause is not None
    assert download.pause.is_set()  # it stops at the next block and keeps its part


def question_for_llama(controller: WindowController) -> dict[str, Any]:
    spec = SPEC_BY_ID["llama_cpp"]
    asset = Asset(
        "https://github.com/ggml-org/llama.cpp/releases/download/b7412/llama.zip", "llama.zip", 30_000_000, None
    )
    plan = DownloadPlan(spec.id, spec.source.variants[0], "7412", (asset,))
    controller.settings.programs_view._confirm_download(spec, plan)
    return controller.settings.programs_view.question


def test_llama_cpps_question_ticks_the_model_only_where_the_chosen_app_model_is_missing(
    view: LlamaServerView, controller: WindowController, tmp_path: Path
) -> None:
    question = question_for_llama(controller)
    assert (question["tick"], question["ticked"]) == ("With Qwen3.5 9B (6.2 GB)", True)
    # A file of one's own is chosen: nothing to bring.
    view.set_model_file(str(tmp_path / "own.gguf"))
    assert "tick" not in question_for_llama(controller)
    # The chosen app model is there already.
    path = app_models.model_path(QWEN_4B)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"GGUF")
    view.pick_model(QWEN_4B.id)
    assert "tick" not in question_for_llama(controller)


def test_the_ticked_model_follows_the_program_and_an_unticked_one_does_not(
    view: LlamaServerView, controller: WindowController
) -> None:
    from showrunner.tools.dependencies.detect import DependencyStatus, State

    programs = controller.settings.programs_view
    asked: list[AppModel] = []
    programs.model_asked.connect(asked.append)
    spec = SPEC_BY_ID["llama_cpp"]
    installed = DependencyStatus("llama_cpp", State.FOUND, Path("llama") / "llama-server.exe", version="7412")
    question_for_llama(controller)
    programs.set_tick(False)
    programs._answer = lambda: None
    programs.answer(True)
    programs._on_installed(spec, installed)
    assert asked == []
    question_for_llama(controller)
    programs._answer = lambda: None
    programs.answer(True)
    programs._on_installed(spec, installed)
    assert asked == [QWEN_9B]


def test_an_app_models_file_is_shown_by_its_name_and_planned_by_its_path() -> None:
    path = str(models_dir() / QWEN_9B.file.name)
    assert model_name(path) == "Qwen3.5 9B"
    assert model_name(str(Path("D:/Models") / "sample-7b.gguf")) == "sample-7b.gguf"


def test_the_running_server_on_an_app_model_is_named_by_the_model(
    controller: WindowController,
    servers: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    served = str(models_dir() / QWEN_9B.file.name)
    servers(preferred="llama_cpp", llama=True)
    monkeypatch.setattr(AI.backends[1], "models", lambda: [served])
    AI.check()
    assert controller.settings.ai["model"] == "Qwen3.5 9B"
    bar = next(r for r in controller.status_programs if r["id"] == "llama_cpp")
    assert bar["status"] == "llama.cpp server · Qwen3.5 9B"
    assert ServerStatus(ServerState.STOPPED).state is ServerState.STOPPED
