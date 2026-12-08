"""Approval through the real run: Apply holds a file whose place asks for approval once its subtitles are made, the
queue keeps the job and the Review tab counts the file, and Approve and mux on the Review screen runs the rest of the
job. The season and the stand-in mux stage are those of the Apply tests; the sync is a stand-in that copies."""

from __future__ import annotations

import shutil
import threading
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from showrunner.app.jobs.results import ResultStore
from showrunner.app.jobs.stages import CleanupSets, SubtitlesStage, TracksStage
from showrunner.app.jobs.store import JobStore
from showrunner.core.media import MediaFile
from showrunner.stages.subtitles import StepKind
from showrunner.stages.subtitles.work import StepWork
from showrunner.tools.probe import Programs
from showrunner.ui.quick.window import WindowController

from .conftest import program_statuses
from .test_apply import StandInMux, rooted_library

SRT = "1\n00:00:01,000 --> 00:00:02,000\nmerhaba\n"


def copy(work: StepWork, cancel: threading.Event | None) -> None:
    """Reads the reference out of the video as one line; syncs by copying."""
    if work.source is None:
        work.output.write_text(SRT.replace("merhaba", "hello"), encoding="utf-8")
    else:
        shutil.copyfile(work.source, work.output)


@pytest.fixture
def controller(qapp: QApplication, qtbot: QtBot, tmp_path: Path) -> Iterator[WindowController]:
    """One episode of the rooted season open as its own place, its paired Turkish file on disk, synced and written
    beside the video as a new file, and every file waiting for approval first."""
    root = tmp_path / "media"
    library = rooted_library(root)
    items = []
    for item in library.items:
        paired = tuple(replace(s, path=root / s.path) for s in item.subtitles)
        if item.file.path.exists():
            for subtitle in paired:
                subtitle.path.write_text(SRT, encoding="utf-8")
        items.append(replace(item, subtitles=paired))
    library = replace(library, items=tuple(items))
    results = ResultStore(tmp_path / "results")
    subtitles = SubtitlesStage(results, {StepKind.READ: copy, StepKind.SYNC: copy}, CleanupSets())
    mux = StandInMux(
        Path("mkvmerge"),
        Programs(mkvmerge=Path("mkvmerge")),
        bin=tmp_path / "bin",
        results=results,
        available=subtitles.available,
    )

    def read(path: Path) -> MediaFile:
        return next(i.file for i in library.items if i.file.path == path)

    controller = WindowController(
        statuses=program_statuses,
        get_program=lambda _id: None,
        jobs=JobStore(tmp_path / "jobs.sqlite3"),
        make_pipeline=lambda _statuses: (TracksStage(), subtitles, mux),
        read=read,
    )
    controller.model.set_library(library)
    controller.start()
    qtbot.waitUntil(lambda: controller.programs[0]["state"] != "checking")
    first = next(i.file.path for i in library.items if i.file.path.exists())
    controller.select(controller.tree.index_of(str(first)))
    qtbot.waitUntil(lambda: not controller.planning)
    for key, value in (("output", "new-file"), ("sync", "ffsubsync"), ("approval", "every")):
        controller.set_subtitle_choice(key, value)
    qtbot.waitUntil(lambda: not controller.planning and controller.change_count > 0)
    controller.review_screen._results = lambda: results
    controller.first = first  # type: ignore[attr-defined]
    yield controller
    controller.stop_jobs()
    controller.deleteLater()


def test_apply_holds_the_file_and_approve_and_mux_runs_the_rest(controller: WindowController, qtbot: QtBot) -> None:
    first: Path = controller.first  # type: ignore[attr-defined]
    with qtbot.waitSignal(controller.jobs.ended, timeout=10_000):
        controller.apply()
    (row,) = controller.jobs.view["rows"]
    assert (row["state"], row["time"]) == ("held", "waits for approval")
    # Apply's job stays a queue item, and the tab counts the file.
    (item,) = controller.queue.rows
    assert item["state"] == "held"
    review = controller.review_screen
    qtbot.waitUntil(lambda: review.waiting_count == 1)
    # No second job takes the file while it waits: its changes are out of the counts, Preview and Apply.
    qtbot.waitUntil(lambda: controller.change_count == 0)
    (shown,) = [r for r in controller.preview["rows"] if r["path"] == str(first)]
    assert (shown["state"], shown["count"]) == ("waiting", 0)
    assert not controller.can_apply
    with qtbot.waitSignal(controller.queue.noted, timeout=10_000):
        controller.place_action("queue")
    assert len(controller.queue.rows) == 1
    review.open_waiting()
    assert review.view["head"]["waits"]
    assert [r["text"] for r in review.view["rows"]] == ["merhaba"]
    review.edit(0, "Merhaba!")
    with qtbot.waitSignal(controller.jobs.ended, timeout=10_000):
        review.approve(False)
    rows = controller.jobs.view["rows"]
    assert [r["state"] for r in rows] == ["done"]
    assert review.waiting_count == 0
    written = [p for p in first.parent.iterdir() if p.suffix == ".srt" and "_cleaned" in p.name]
    assert len(written) == 1
    assert "Merhaba!" in written[0].read_text(encoding="utf-8")
    (item,) = controller.queue.rows
    assert item["state"] == "done"


def test_the_review_tab_counts_a_held_file_while_the_job_still_runs(
    qapp: QApplication, qtbot: QtBot, tmp_path: Path
) -> None:
    """A season's job holds its first file for approval and goes on with the next: the tab counts the first file
    before the job ends."""
    root = tmp_path / "media"
    library = rooted_library(root)
    items = []
    for item in library.items:
        paired = tuple(replace(s, path=root / s.path) for s in item.subtitles)
        if item.file.path.exists():
            for subtitle in paired:
                subtitle.path.write_text(SRT, encoding="utf-8")
        items.append(replace(item, subtitles=paired))
    library = replace(library, items=tuple(items))
    season = sorted(i.file.path for i in library.items if i.file.path.exists())
    gate = threading.Event()

    read: list[StepWork] = []

    def slow_after_the_first(work: StepWork, cancel: threading.Event | None) -> None:
        read.append(work)
        if len(read) > 1:
            gate.wait(30)  # a long step of a later file
        copy(work, cancel)

    results = ResultStore(tmp_path / "results")
    subtitles = SubtitlesStage(results, {StepKind.READ: slow_after_the_first, StepKind.SYNC: copy}, CleanupSets())
    mux = StandInMux(Path("mkvmerge"), Programs(mkvmerge=Path("mkvmerge")), bin=tmp_path / "bin", results=results)
    controller = WindowController(
        statuses=program_statuses,
        get_program=lambda _id: None,
        jobs=JobStore(tmp_path / "jobs.sqlite3"),
        make_pipeline=lambda _statuses: (TracksStage(), subtitles, mux),
        read=lambda path: next(i.file for i in library.items if i.file.path == path),
    )
    try:
        controller.model.set_library(library)
        controller.start()
        qtbot.waitUntil(lambda: controller.programs[0]["state"] != "checking")
        controller.select(controller.tree.index_of(str(season[0])).parent())
        qtbot.waitUntil(lambda: not controller.planning)
        for key, value in (("output", "new-file"), ("sync", "ffsubsync"), ("approval", "every")):
            controller.set_subtitle_choice(key, value)
        qtbot.waitUntil(lambda: controller.can_apply)
        controller.review_screen._results = lambda: results
        review = controller.review_screen
        assert review.waiting_count == 0
        controller.apply()
        qtbot.waitUntil(lambda: review.waiting_count == 1, timeout=10_000)
        assert controller.jobs.running
        gate.set()
        qtbot.waitUntil(lambda: not controller.jobs.running, timeout=20_000)
        assert review.waiting_count == len(season)
    finally:
        gate.set()
        controller.stop_jobs()
        controller.deleteLater()
