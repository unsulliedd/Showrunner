"""Work again from scratch through the window: the question in each of its states, the notice, and the views after."""

from __future__ import annotations

import threading
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QModelIndex, QObject, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from showrunner.app.jobs import fresh as core
from showrunner.app.jobs.fresh import Forgotten
from showrunner.app.jobs.results import ResultStore
from showrunner.app.jobs.stages import Stage, SubtitlesStage, TracksStage
from showrunner.app.library.library import Library
from showrunner.app.storage.paths import results_dir
from showrunner.core.cue import read_cues, write_cues
from showrunner.core.language import Language
from showrunner.core.media import Episode, Extra, MediaItem, SubtitleFile
from showrunner.stages.subtitles import StepKind
from showrunner.stages.subtitles.work import StepWork
from showrunner.ui.i18n.catalog import tr
from showrunner.ui.quick import fresh as view_module
from showrunner.ui.quick.fresh import Fresh
from showrunner.ui.quick.window import WindowController

from .conftest import neutral_library, program_statuses
from .test_choices import settle
from .test_qml import _click, _item

STEPS = (StepKind.SYNC, StepKind.READ, StepKind.OCR, StepKind.CLEAN, StepKind.RESPLIT, StepKind.TIMING)


def moved(work: StepWork, cancel: threading.Event | None) -> None:
    """Stands in for every engine: each line a second later."""
    cues = read_cues(work.source) if work.source is not None else []
    write_cues(work.output, [replace(cue, start=cue.start + 1, end=cue.end + 1) for cue in cues])


def stages(_statuses: object) -> Sequence[Stage]:
    recycle = lambda paths: [path.unlink() for path in paths]  # noqa: E731  (a stand-in for the Recycle Bin)
    return (TracksStage(), SubtitlesStage(ResultStore(results_dir()), dict.fromkeys(STEPS, moved), recycle=recycle))


def on_disk(root: Path) -> Library:
    """The first season of the neutral library as files under `root`, each with a Turkish subtitle beside it."""
    items = []
    for number, item in enumerate(neutral_library().items):
        identity = item.identity
        if not isinstance(identity, Episode) or (identity.show, identity.season) != ("Show Name", 1):
            continue
        path = root / item.file.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"video %d" % number)
        beside = path.with_name(f"{path.stem}.tr.srt")
        beside.write_text(f"1\n00:00:01,000 --> 00:00:02,000\nline {number}\n", encoding="utf-8")
        status = path.stat()
        file = replace(item.file, path=path, size=status.st_size, modified_ns=status.st_mtime_ns)
        items.append(MediaItem(identity, file, (SubtitleFile(beside, Language("tur")),)))
    return Library(tuple(items))


@dataclass
class Season:
    controller: WindowController
    paths: list[Path]

    @property
    def fresh(self) -> Fresh:
        return self.controller.fresh

    def written(self) -> list[Path]:
        return sorted(self.paths[0].parent.glob("*_synced*.srt"))

    def open(self, episode: int | None = None) -> None:
        index = self.controller.tree.index_of(str(self.paths[episode or 0]))
        self.controller.select(index if episode is not None else index.parent())

    def ask(self, qtbot: QtBot) -> dict[str, Any]:
        self.controller.place_action("fresh")
        qtbot.waitUntil(lambda: "progress" not in self.fresh.question, timeout=10_000)
        return self.fresh.question

    def ended(self, qtbot: QtBot) -> None:
        qtbot.waitUntil(lambda: not self.controller.jobs.clearing, timeout=10_000)
        settle(self.controller, qtbot)


@pytest.fixture
def controller(qapp: QApplication) -> Iterator[WindowController]:
    controller = WindowController(statuses=program_statuses, make_pipeline=stages)
    yield controller
    controller.stop_jobs()
    controller.deleteLater()


def applied(controller: WindowController, qtbot: QtBot, tmp_path: Path) -> Season:
    """A season whose synced subtitles were written beside its videos by an Apply, scanned again."""
    library = on_disk(tmp_path / "media")
    controller.start()
    qtbot.waitUntil(lambda: controller.programs[0]["state"] != "checking" and controller.workspace.rules_known)
    controller.model.set_library(library)
    controller.run.read_file = lambda path: next(i.file for i in library.items if i.file.path == path)
    season = Season(controller, [item.file.path for item in library.items])
    season.open()
    controller.set_subtitle_choice("output", "new-file")
    controller.set_subtitle_choice("sync", "ffsubsync")
    settle(controller, qtbot)
    controller.workspace.set_options(
        "subtitles",
        replace(controller.batches.profile(controller.workspace.key).for_stage("subtitles"), new_file_text="_synced"),
    )
    settle(controller, qtbot)
    qtbot.waitUntil(lambda: controller.can_apply)
    controller.apply()
    qtbot.waitUntil(lambda: len(season.written()) == len(season.paths), timeout=10_000)
    qtbot.waitUntil(lambda: not controller.run.applying and not controller.locked, timeout=10_000)
    settle(controller, qtbot)
    assert controller.change_count == 0
    return season


@pytest.fixture
def season(controller: WindowController, qtbot: QtBot, tmp_path: Path) -> Season:
    return applied(controller, qtbot, tmp_path)


def test_yes_drops_the_results_and_the_next_apply_writes_every_subtitle_again(season: Season, qtbot: QtBot) -> None:
    question = season.ask(qtbot)
    count = len(season.paths)
    assert question["title"] == "Work again from scratch on Season 1 of Show Name (2020)?"
    assert question["ready"]
    assert f"what it made for {count} files (" in question["text"]
    assert f"The {count} subtitles it wrote" in question["text"]
    before = {path: path.read_bytes() for path in season.written()}
    season.fresh.answer(True)
    assert not season.controller.place_actions[4]["enabled"] or season.controller.jobs.clearing
    season.ended(qtbot)
    assert {path: path.read_bytes() for path in season.written()} == before
    assert list(results_dir().iterdir()) == []
    assert season.fresh.question == {}
    assert season.fresh.notice["tone"] == "add"
    assert season.fresh.notice["text"].startswith("Season 1 works again from scratch: ")
    assert f"its {count} subtitles are written again on the next Apply." in season.fresh.notice["text"]
    assert season.controller.change_count == count
    qtbot.waitUntil(lambda: season.controller.can_apply)
    season.controller.apply()
    qtbot.waitUntil(lambda: season.controller.jobs.running)
    assert season.fresh.notice == {}  # said until the next job
    qtbot.waitUntil(lambda: not season.controller.run.applying and not season.controller.locked, timeout=10_000)
    settle(season.controller, qtbot)
    assert season.controller.change_count == 0


def test_an_episode_alone_leaves_the_rest_of_its_season(season: Season, qtbot: QtBot) -> None:
    season.open(1)
    settle(season.controller, qtbot)
    question = season.ask(qtbot)
    assert " of Show Name (2020) " in question["title"]
    season.fresh.answer(True)
    season.ended(qtbot)
    assert season.controller.change_count == 1
    assert len(list(results_dir().iterdir())) == 2 * (len(season.paths) - 1)  # a reference and a sync each
    # A second time there is nothing left, until the next Apply made it again.
    question = season.ask(qtbot)
    assert question["title"].startswith("Nothing is kept for ")
    assert (question["yes"], question["no"], question["ready"]) == ("", "Close", False)
    season.fresh.answer(False)
    season.open()
    assert season.fresh.notice == {}
    settle(season.controller, qtbot)
    assert season.controller.change_count == 1


@pytest.mark.parametrize("found", [False, True])
def test_no_changes_nothing_while_it_looks_and_after(
    season: Season, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, found: bool
) -> None:
    release, stopped, done = threading.Event(), [], threading.Event()
    real = core.find

    def slow(items: Any, profiles: Any, stages: Any, others: Any, cancel: threading.Event, progress: Any) -> Any:
        try:
            assert found or release.wait(10)
            stopped.append(cancel.is_set())
            return real(items, profiles, stages, others, cancel, progress)
        finally:
            done.set()

    monkeypatch.setattr(view_module, "find", slow)
    before = sorted(results_dir().rglob("*"))
    if found:
        assert season.ask(qtbot)["ready"]
    else:
        season.controller.place_action("fresh")
        assert season.fresh.question["text"] == f"Finding what is kept for {len(season.paths)} files…"
        assert not season.fresh.question["ready"]
        season.fresh.answer(True)  # not to be answered yet: it is no yes
    season.fresh.answer(False)
    release.set()
    qtbot.waitUntil(done.is_set)
    assert stopped == [not found]
    assert season.fresh.question == {}
    assert sorted(results_dir().rglob("*")) == before
    assert not season.controller.jobs.clearing
    season.controller.workspace.replan()
    settle(season.controller, qtbot)
    assert season.controller.change_count == 0


def test_a_file_in_the_queue_holds_the_place_when_asked_and_when_answered(
    season: Season, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    queue = season.controller.queue
    held = season.paths[1]
    before = sorted(results_dir().rglob("*"))
    asked: list[bool] = []
    season.fresh.asked.connect(lambda: asked.append(True))
    assert season.ask(qtbot)["ready"]
    monkeypatch.setattr(queue, "holding", lambda paths: held if held in paths else None)
    season.fresh.answer(True)
    assert asked == [True, True]
    for question in (season.fresh.question, season.ask(qtbot)):
        assert (question["warn"], question["ready"]) == (True, False)
        assert question["text"].endswith("which is in the queue. Let it run, or remove it from the queue first.")
    season.fresh.answer(True)
    assert not season.controller.jobs.clearing
    assert sorted(results_dir().rglob("*")) == before
    season.open(0)
    assert season.ask(qtbot)["ready"]  # its own file is not held


def test_a_place_being_applied_waits(season: Season, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(season.controller.run, "locked_paths", lambda: {season.paths[0]})
    question = season.ask(qtbot)
    assert question["warn"]
    assert "being applied" in question["text"]


def test_no_job_starts_while_results_go_and_a_result_in_use_is_said(
    season: Season, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    def slow(*_: object) -> Forgotten:
        assert release.wait(10)
        return Forgotten(2048, 1, 2)

    monkeypatch.setattr(view_module, "forget", slow)
    season.ask(qtbot)
    season.fresh.answer(True)
    controller = season.controller
    assert controller.jobs.clearing
    assert not controller.can_apply
    assert not controller.run.can_queue
    assert not controller.can_work_again
    controller.place_action("fresh")
    assert season.fresh.question == {}
    storage = controller.settings.storage_view
    storage.clear("cache")  # refused, as it would let jobs start once it is done
    assert storage.notice == {}
    release.set()
    season.ended(qtbot)
    assert season.fresh.notice["tone"] == "change"
    assert "2.0 KB of kept results dropped" in season.fresh.notice["text"]
    assert "1 kept result is in use" in season.fresh.notice["text"]
    assert controller.can_work_again


def test_a_failure_is_said_and_lets_jobs_go_on(season: Season, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: object) -> None:
        raise OSError("disk gone")

    with monkeypatch.context() as patch:
        patch.setattr(view_module, "find", broken)
        question = season.ask(qtbot)
        assert (question["text"], question["ready"]) == (tr("fresh.failed_look", error="disk gone"), False)
    monkeypatch.setattr(view_module, "forget", broken)
    season.ask(qtbot)
    season.fresh.answer(True)
    season.ended(qtbot)
    assert season.fresh.notice == {"text": tr("fresh.failed", error="disk gone"), "tone": "drop"}


def test_every_place_of_the_library_offers_it(controller: WindowController, qtbot: QtBot) -> None:
    controller.start()
    qtbot.waitUntil(lambda: controller.programs[0]["state"] != "checking" and controller.workspace.rules_known)
    library = neutral_library()
    extra = MediaItem(Extra("Show Name", "Trailer", 2020), replace(library.items[0].file, path=Path("Trailer.mkv")))
    controller.model.set_library(replace(library, items=(*library.items, extra)))
    asked: set[str] = set()

    def walk(parent: QModelIndex) -> None:
        for row in range(controller.tree.rowCount(parent)):
            index = controller.tree.index(row, 0, parent)
            controller.select(index)
            if controller.batch_kind not in asked:
                asked.add(controller.batch_kind)
                settle(controller, qtbot)
                controller.place_action("fresh")
                qtbot.waitUntil(lambda: "progress" not in controller.fresh.question, timeout=10_000)
                assert controller.fresh.question["title"] == f"Nothing is kept for {controller.batch['title']}"
                controller.fresh.answer(False)
            walk(controller.tree.index_of(controller.selected))

    walk(QModelIndex())
    assert asked == {"show", "season", "episode", "movies", "movie", "extras", "extra"}


def test_the_palette_offers_it_with_the_place(season: Season, qtbot: QtBot) -> None:
    controller = season.controller
    controller.palette_query = "scratch"
    assert [(r["key"], r["label"], r["detail"]) for r in controller.palette] == [
        ("fresh", "Work again from scratch…", "Season 1")
    ]
    controller.palette_run("action", "fresh")
    assert season.fresh.question["title"] == "Work again from scratch on Season 1 of Show Name (2020)?"
    season.fresh.answer(False)


def test_the_window_asks_and_shows_the_notice(
    load: Any, controller: WindowController, qtbot: QtBot, tmp_path: Path, qt_warnings: Any
) -> None:
    load()
    season = applied(controller, qtbot, tmp_path)
    window = load.window
    window.setProperty("place", "preview")
    assert load() == []
    popup = window.findChild(QObject, "freshPopup")
    for press in ("escape", "yes"):
        _click(window, _item(window.contentItem(), "freshBatch"))
        qtbot.waitUntil(lambda: popup.property("opened") and season.fresh.question.get("ready") is True)
        assert load() == []
        if press == "escape":
            QTest.keyClick(window, Qt.Key.Key_Escape)
        else:
            _click(window, _item(window.contentItem(), "confirmYes"))
        qtbot.waitUntil(lambda: not popup.property("visible"))
        season.ended(qtbot)
        assert (season.fresh.notice != {}) == (press == "yes")
    assert load() == []
    assert _item(window.contentItem(), "freshNoticeText").property("text") == season.fresh.notice["text"]
    assert qt_warnings() == []
