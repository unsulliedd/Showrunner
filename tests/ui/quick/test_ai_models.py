"""The model choice: Settings' AI models section, the Subtitles tab's Translate with row, and the words Preview and the
row use when AI work cannot run."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from showrunner.app.ai import AI, AiStatus, default_model
from showrunner.app.dependencies.service import mkvpropedit_from, programs_from
from showrunner.app.jobs.stages import Stage, pipeline
from showrunner.stages.subtitles import AiModels, StepKind, SubtitlePlan, Wanted
from showrunner.tools.ai import AiError, ChatAnswer, ChatRequest, ErrorKind
from showrunner.ui.quick.preview import ai_model, unavailable_text
from showrunner.ui.quick.subtitles import unavailable
from showrunner.ui.quick.window import WindowController
from showrunner.ui.quick.workspace import Statuses

from .conftest import ENGINES, never, program_statuses
from .test_choices import open_season, settle

RUNNING = AiStatus("ollama", True, ("other:3b", "sample:9b"))


class Server:
    """Answers every check, the window's own background ones included, as `status` says."""

    name = "ollama"
    port = 9931

    def __init__(self, status: AiStatus) -> None:
        self.status = status

    def models(self) -> tuple[str, ...]:
        if not self.status.running:
            raise AiError(ErrorKind.UNREACHABLE, "refused")
        return self.status.models

    def version(self) -> str:
        self.models()
        return "0.40.17"

    def chat(self, request: ChatRequest, cancel: object = None) -> ChatAnswer:
        raise NotImplementedError


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Callable[[AiStatus], None]:
    """Makes the AI server answer as given, and checks it once, as the window's background check would."""

    def answer(status: AiStatus) -> None:
        monkeypatch.setattr(AI, "backends", (Server(status),))
        AI.check()

    return answer


def model_row(controller: WindowController) -> dict[str, Any]:
    return next(r for r in controller.subtitles["rows"] if r["key"] == "model")


def test_the_words_name_the_server_and_the_model() -> None:
    assert unavailable("ai") == "Ollama is not running"
    assert unavailable("model", "gone:7b") == "The model gone:7b is not installed"
    assert unavailable("no_model") == "No AI model is chosen in Settings"
    assert unavailable_text("ai", 3).startswith("Ollama is not running, so 3 subtitles are left out.")
    assert unavailable_text("model", 1, "gone:7b").startswith("The model gone:7b is not installed, so 1 subtitle")


def test_the_settings_section_lists_the_installed_models_and_keeps_the_choice(
    controller: WindowController, server: Callable[[AiStatus], None]
) -> None:
    settings = controller.settings
    assert settings.ai["state"] == "Asking Ollama…"
    server(AiStatus("ollama", False))
    assert settings.ai["state"].startswith("Ollama is not running.")
    server(RUNNING)
    shown = settings.ai
    assert (shown["state"], shown["model"]) == ("Ollama is running, with 2 models installed", "No model chosen")
    assert [m["key"] for m in shown["models"]] == ["other:3b", "sample:9b"]
    settings.set_ai_model("sample:9b")
    assert settings.ai["model"] == "sample:9b"
    server(AiStatus("ollama", True, ("other:3b",)))
    assert settings.ai["model"] == "sample:9b · not installed"


def test_the_row_follows_settings_until_the_place_picks_an_installed_model(
    controller: WindowController, library: Any, qtbot: QtBot, server: Callable[[AiStatus], None]
) -> None:
    server(RUNNING)
    open_season(controller, library, qtbot)
    row = model_row(controller)
    assert row["text"] == "From Settings, where no model is chosen yet"
    assert [(p["key"], p["text"]) for p in row["pick"]] == [
        ("", "The model chosen in Settings"),
        ("other:3b", "other:3b"),
        ("sample:9b", "sample:9b"),
    ]
    controller.settings.set_ai_model("sample:9b")
    settle(controller, qtbot)
    assert model_row(controller)["text"] == "From Settings: sample:9b (Ollama)"

    controller.pick_model("other:3b")
    settle(controller, qtbot)
    row = model_row(controller)
    assert (row["text"], row["own"]) == ("other:3b", True)
    server(AiStatus("ollama", True, ("sample:9b",)))
    controller.subtitle_settings.refresh()
    assert model_row(controller)["text"] == "other:3b · not installed"
    controller.pick_model("")
    settle(controller, qtbot)
    assert model_row(controller)["text"] == "From Settings: sample:9b (Ollama)"


def with_ai(ai: AiModels | None) -> Callable[[Statuses], Sequence[Stage]]:
    """Every engine, the server answering only where `ai` is given, as the real pipeline has it."""
    kinds = [kind for kind in ENGINES if ai is not None or kind is not StepKind.AI]
    return lambda statuses: pipeline(
        programs_from(statuses), mkvpropedit_from(statuses), runners=dict.fromkeys(kinds, never), ai=ai
    )


@pytest.fixture
def make_window(qapp: QApplication) -> Iterator[Callable[[AiModels | None], WindowController]]:
    made: list[WindowController] = []

    def make(ai: AiModels | None) -> WindowController:
        made.append(WindowController(statuses=program_statuses, make_pipeline=with_ai(ai)))
        return made[-1]

    yield make
    for controller in made:
        controller.deleteLater()


@pytest.mark.parametrize(
    ("ai", "said"),
    [
        (None, "Ollama is not running, so 10 subtitles are left out."),
        (AiModels("gone:7b", ("sample:9b",)), "The model gone:7b is not installed, so 10 subtitles are left out."),
        (AiModels("", ("sample:9b",)), "No AI model is chosen in Settings, so 10 subtitles are left out."),
    ],
    ids=["no-server", "not-installed", "none-chosen"],
)
def test_review_and_the_row_say_why_a_translation_is_left_out(
    make_window: Callable[[AiModels | None], WindowController],
    library: Any,
    qtbot: QtBot,
    ai: AiModels | None,
    said: str,
) -> None:
    controller = make_window(ai)
    open_season(controller, library, qtbot)
    workspace = controller.workspace
    assert workspace.key is not None
    options = workspace.batches.profile(workspace.key).for_stage("subtitles")
    workspace.set_options("subtitles", replace(options, languages={"de": Wanted.WANTED}))
    settle(controller, qtbot)
    problems = [line for group in controller.preview["groups"] for line in group["problems"]]
    assert any(line.startswith(said) for line in problems), problems
    assert model_row(controller)["note"] == said.split(",")[0]
    # Only where no server runs do the row and Preview's Subtitles card offer the llama.cpp server's Start.
    no_server = ai is None
    assert model_row(controller)["server"] is no_server
    subtitles = next(group for group in controller.preview["groups"] if group["key"] == "subtitles")
    assert subtitles["server"] is no_server


def test_the_plans_follow_the_server_and_the_settings_model(
    controller: WindowController,
    library: Any,
    qtbot: QtBot,
    server: Callable[[AiStatus], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through the window's own pipeline: a new answer from the server or a new Settings model plans the place again."""

    def missing() -> set[tuple[tuple[StepKind, ...], str]]:
        found = set()
        for file in controller.workspace.current_files():
            stage = file.plan_for("subtitles")
            assert stage is not None
            assert isinstance(stage.plan, SubtitlePlan)
            found |= {(f.missing, ai_model(f)) for f in stage.plan.left_out}
        return found

    server(AiStatus("ollama", False))
    open_season(controller, library, qtbot)
    workspace = controller.workspace
    assert workspace.key is not None
    options = workspace.batches.profile(workspace.key).for_stage("subtitles")
    workspace.set_options("subtitles", replace(options, languages={"de": Wanted.WANTED}))
    settle(controller, qtbot)
    assert missing() == {((StepKind.AI,), "")}
    # The server starts: the window's background check sees it and plans again.
    monkeypatch.setattr(AI, "backends", (Server(RUNNING),))
    controller.found.check_ai(now=True)
    qtbot.waitUntil(lambda: missing() == {((StepKind.MODEL,), "")})
    controller.settings.set_ai_model("sample:9b")
    settle(controller, qtbot)
    # Nothing is missing once the model is chosen: the translation is planned.
    assert missing() == set()


class LlamaServer(Server):
    name = "llama_cpp"


def test_with_both_servers_answering_the_backend_is_picked_and_each_keeps_its_own_model(
    controller: WindowController, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = controller.settings
    monkeypatch.setattr(AI, "backends", (Server(RUNNING), LlamaServer(AiStatus("llama_cpp", True, ("model.gguf",)))))
    AI.check()
    assert settings.ai["backend"] == "Ollama"
    assert [b["key"] for b in settings.ai["backends"]] == ["ollama", "llama_cpp"]
    settings.set_ai_model("sample:9b")
    settings.set_ai_backend("llama_cpp")
    shown = settings.ai
    # llama.cpp serves the one model it was started with: that one is used, with nothing to choose.
    assert (shown["backend"], shown["model"], shown["models"]) == ("llama.cpp server", "model.gguf", [])
    settings.set_ai_backend("ollama")
    assert settings.ai["model"] == "sample:9b"
    # Ollama picked but not running: llama.cpp is used meanwhile, and the page says which is which.
    monkeypatch.setattr(AI, "backends", (Server(AiStatus("ollama", False)), AI.backends[1]))
    AI.check()
    shown = settings.ai
    assert (shown["backend"], shown["state"]) == (
        "Ollama",
        "Ollama is not running, so llama.cpp server translates and re-splits meanwhile.",
    )
    assert [b["key"] for b in shown["backends"]] == ["ollama", "llama_cpp"]


def test_the_picker_lists_every_backend_even_while_none_answers(controller: WindowController) -> None:
    """Without this, a stopped llama.cpp could never be picked, since only servers that answer were listed."""
    assert [b["key"] for b in controller.settings.ai["backends"]] == ["ollama"]  # the tests' one stand-in backend


def test_the_llama_cpp_model_is_the_one_its_server_serves_named_by_its_file(
    controller: WindowController, monkeypatch: pytest.MonkeyPatch
) -> None:
    served = "D:/Models/sample-4b-q8_0.gguf"
    monkeypatch.setattr(
        AI, "backends", (Server(AiStatus("ollama", False)), LlamaServer(AiStatus("llama_cpp", True, (served,))))
    )
    AI.check()
    assert default_model() == served  # what the plans ask for, with nothing picked by hand
    assert controller.settings.ai["model"] == "sample-4b-q8_0.gguf"
    row = next(r for r in controller.status_programs if r["id"] == "llama_cpp")
    assert row["status"] == "llama.cpp server · sample-4b-q8_0.gguf"
    # Another model file served next time: no choice from before is left to read as not installed.
    controller.settings.set_ai_model(served)
    monkeypatch.setattr(
        AI, "backends", (AI.backends[0], LlamaServer(AiStatus("llama_cpp", True, ("D:/Models/other.gguf",))))
    )
    AI.check()
    assert default_model() == "D:/Models/other.gguf"
    assert controller.settings.ai["model"] == "other.gguf"
