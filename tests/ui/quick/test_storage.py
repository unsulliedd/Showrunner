"""Settings, Storage: sizes and Clear through the window, what holds a button back, and the views after their files
went."""

from __future__ import annotations

import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QObject, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from showrunner.app.ai import ServerState, ServerStatus
from showrunner.app.jobs.results import ResultStore
from showrunner.app.library.library import Library
from showrunner.app.settings.app_settings import load_settings
from showrunner.app.storage import usage
from showrunner.app.storage.paths import data_dir, read_cache_path, results_dir
from showrunner.tools.ai.models import APP_MODELS
from showrunner.ui.i18n.catalog import tr
from showrunner.ui.quick.storage import Storage
from showrunner.ui.quick.window import WindowController

from .test_apply import Setup, make_setup
from .test_qml import _click, _item
from .test_queue import add, states, wait_idle
from .test_review_screen import controller, made, texts  # noqa: F401  (the controller with every engine)

RUNNING = ServerStatus(ServerState.RUNNING, 8080, "sample-7b-q4")
MODEL = APP_MODELS[0]


@pytest.fixture(autouse=True)
def own_temp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Leftovers are looked for in a temp folder of the test's own, never the machine's."""
    (tmp_path / "temp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temp"))


def measured(storage: Storage, qtbot: QtBot) -> None:
    qtbot.waitUntil(lambda: not storage.measuring, timeout=10_000)


def cleared(storage: Storage, qtbot: QtBot) -> None:
    qtbot.waitUntil(lambda: not storage.clearing and not storage.measuring, timeout=10_000)


def row(storage: Storage, key: str) -> dict[str, Any]:
    return next(r for r in storage.rows if r["key"] == key)


def kept(name: str = "kept.srt") -> Path:
    file = results_dir() / "a1" / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"x" * 2048)
    return file


def cached() -> Path:
    file = read_cache_path()
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"{}")
    return file


def model_file() -> Path:
    file = data_dir() / "models" / MODEL.file.name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"m" * 4096)
    return file


@pytest.fixture
def storage(controller: WindowController, qtbot: QtBot) -> Iterator[Storage]:  # noqa: F811
    view = controller.settings.storage_view
    yield view
    qtbot.waitUntil(lambda: not view.clearing, timeout=10_000)


def test_the_kept_results_ask_first_and_the_others_clear_at_once(storage: Storage, qtbot: QtBot) -> None:
    result, cache = kept(), cached()
    storage.open()
    measured(storage, qtbot)
    assert row(storage, "results")["size"] == "2.0 KB"
    storage.clear("results")
    assert storage.question["title"] == tr("prefs.storage.ask.results.title", size="2.0 KB")
    assert result.exists()
    storage.answer(False)
    assert result.exists()
    assert storage.question == {}
    storage.clear("cache")
    assert storage.question == {}
    cleared(storage, qtbot)
    assert not cache.exists()
    assert result.exists()
    assert storage.notice["tone"] == "add"
    storage.clear("results")
    storage.answer(True)
    cleared(storage, qtbot)
    assert not result.exists()
    assert row(storage, "results")["size"] == tr("prefs.storage.none")
    assert not row(storage, "results")["offered"]


def test_nothing_goes_while_a_job_runs(
    storage: Storage,
    controller: WindowController,  # noqa: F811
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, cache, model = kept(), cached(), model_file()
    storage.open()
    measured(storage, qtbot)
    # A question already up when the job starts: the answer checks again.
    storage.clear("results")
    with monkeypatch.context() as patch:
        patch.setattr(controller.jobs, "_runner", object())
        storage.answer(True)
        assert storage.notice == {"text": tr("prefs.storage.wait.job"), "tone": "drop"}
        storage.clear("cache")
        storage.remove(MODEL.id)
        assert storage.question == {}
        assert not storage.clearing
        assert not row(storage, "cache")["enabled"]
        assert not row(storage, "models")["models"][0]["enabled"]
    storage.remove(MODEL.id)
    with monkeypatch.context() as patch:
        patch.setattr(controller.jobs, "_runner", object())
        storage.answer(True)
    assert result.exists()
    assert cache.exists()
    assert model.exists()


def test_a_model_stays_while_the_server_runs_or_a_model_downloads(
    storage: Storage,
    controller: WindowController,  # noqa: F811
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = model_file()
    server = controller.settings.server_view
    storage.open()
    measured(storage, qtbot)
    for attribute, value, reason in (
        ("status", lambda: RUNNING, "prefs.storage.wait.server"),
        ("status", lambda: ServerStatus(ServerState.STARTING, 8080, "m"), "prefs.storage.wait.server"),
        ("downloading_model", lambda: MODEL, "prefs.storage.wait.download"),
    ):
        storage.remove(MODEL.id)
        assert storage.question
        with monkeypatch.context() as patch:
            patch.setattr(server, attribute, value)
            storage.answer(True)
            assert storage.notice == {"text": tr(reason), "tone": "drop"}
            (line,) = row(storage, "models")["models"]
            assert (line["enabled"], line["refusal"]) == (False, tr(reason))
            storage.remove(MODEL.id)
            assert storage.question == {}
        assert model.exists()


def test_a_removed_model_reads_as_not_downloaded(
    storage: Storage,
    controller: WindowController,  # noqa: F811
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = model_file()
    ai = controller.settings.server_view
    storage.open()
    measured(storage, qtbot)
    changes: list[bool] = []
    ai.changed.connect(lambda: changes.append(True))
    storage.remove(MODEL.id)
    assert model.exists()
    storage.answer(True)
    assert not model.exists()
    assert changes
    assert storage.notice["tone"] == "add"
    cleared(storage, qtbot)
    assert row(storage, "models")["models"] == []


def test_a_clear_that_fails_says_so_and_lets_jobs_go_on(
    storage: Storage,
    controller: WindowController,  # noqa: F811
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(kind: usage.Kind, store: object) -> usage.Cleared:
        raise OSError("disk gone")

    cached()
    storage.open()
    measured(storage, qtbot)
    monkeypatch.setattr(usage, "clear", broken)
    storage.clear("cache")
    cleared(storage, qtbot)
    assert storage.notice == {"text": tr("prefs.storage.failed", error="disk gone"), "tone": "drop"}
    assert not controller.jobs.busy


def test_a_file_in_use_is_said(storage: Storage, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    cached()
    storage.open()
    measured(storage, qtbot)
    monkeypatch.setattr(usage, "clear", lambda kind, store: usage.Cleared(1000, 1))
    storage.clear("cache")
    cleared(storage, qtbot)
    assert storage.notice["tone"] == "change"
    assert "1.0 KB" in storage.notice["text"]


def test_the_keep_time_is_saved_and_other_text_leaves_it(storage: Storage) -> None:
    assert storage.keep_days == "14"
    storage.set_keep_days(" 30 ")
    for text in ("", "-1", "1.5", "ten"):
        storage.set_keep_days(text)
    assert load_settings().value.keep_days == 30
    storage.set_keep_days("0")
    assert (storage.keep_days, load_settings().value.keep_days) == ("0", 0)


def test_no_job_starts_while_files_are_cleared(
    qapp: QApplication, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup: Setup = make_setup(qtbot, tmp_path)
    window = setup.controller
    release = threading.Event()
    real = usage.clear

    def slow(kind: usage.Kind, store: Any) -> usage.Cleared:
        assert release.wait(10)
        return real(kind, store)

    try:
        add(window, qtbot)
        monkeypatch.setattr(usage, "clear", slow)
        storage = window.settings.storage_view
        cached()
        storage.open()
        measured(storage, qtbot)
        storage.clear("cache")
        assert storage.clearing
        assert not window.can_apply
        window.queue.start()
        assert states(window) == ["waiting"]
        with pytest.raises(RuntimeError):
            window.jobs.start(1, "name")
        release.set()
        wait_idle(window, qtbot)
        cleared(storage, qtbot)
        assert states(window) == ["done"]
        # The queue on screen follows the cleared records.
        storage.clear("jobs")
        cleared(storage, qtbot)
        assert states(window) == []
    finally:
        release.set()
        setup.hold.set()
        window.stop_jobs()
        window.deleteLater()


def test_the_views_survive_their_results_being_cleared(
    load: Any,
    controller: WindowController,  # noqa: F811
    library: Library,
    qtbot: QtBot,
    tmp_path: Path,
    qt_warnings: Any,
) -> None:
    load()
    path = made(controller, library, qtbot, tmp_path)
    (tmp_path / "results").rename(results_dir())  # where the app keeps them, which is what Clear empties
    review = controller.review_screen
    review._results = lambda: ResultStore(results_dir())
    review.open(str(path), 1)
    qtbot.waitUntil(lambda: load.window.property("reviewShown") is True)
    assert texts(controller)
    written = data_dir() / "written.json"
    written.write_text("{}", encoding="utf-8")
    storage = controller.settings.storage_view
    storage.open()
    measured(storage, qtbot)
    storage.clear("results")
    storage.answer(True)
    cleared(storage, qtbot)
    qtbot.waitUntil(lambda: not controller.planning)
    assert not list(results_dir().rglob("*.srt"))
    assert written.read_text(encoding="utf-8") == "{}"
    assert load() == []
    assert texts(controller) == []
    review.open(str(path), 1)
    assert load() == []
    load.window.setProperty("reviewShown", False)
    for place in ("preview", "tracks", "overview"):
        load.window.setProperty("place", place)
        assert load() == [], place
    assert qt_warnings() == []


def test_the_section_draws_and_its_buttons_reach_the_view(
    load: Any,
    controller: WindowController,  # noqa: F811
    qtbot: QtBot,
    qt_warnings: Any,
) -> None:
    load()
    result = kept()
    model_file()
    load.run('settings.show("storage")')
    storage = controller.settings.storage_view
    measured(storage, qtbot)
    assert load() == []
    window = load.window
    assert _item(window.contentItem(), "storageRow_results")
    assert _item(window.contentItem(), f"storageRemove_{MODEL.id}")
    question = window.findChild(QObject, "storageQuestion")
    for button in ("no", "yes"):
        _click(window, _item(window.contentItem(), "storageClear_results"))
        qtbot.waitUntil(lambda: question.property("opened"))
        assert load() == []
        if button == "no":
            QTest.keyClick(window, Qt.Key.Key_Escape)
        else:
            _click(window, _item(window.contentItem(), "confirmYes"))
        qtbot.waitUntil(lambda: not question.property("visible"))
        cleared(storage, qtbot)
        assert result.exists() == (button == "no")
    assert qt_warnings() == []
