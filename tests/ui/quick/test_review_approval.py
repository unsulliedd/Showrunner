"""Approval on the Review screen: the files a job holds count on the tab and in the place list, a waiting file's
header offers Approve and mux and ⋯, a translated line is marked and sent back, and approving moves to the next file
that waits or says none is left."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from showrunner.app.jobs.hashing import FileStamp
from showrunner.app.jobs.results import ResultStore
from showrunner.app.jobs.run import JobResult, StepRecord
from showrunner.app.jobs.stages import PlanState, StagePlan
from showrunner.app.jobs.store import StepState
from showrunner.app.library.library import Library
from showrunner.app.profiles import registered  # noqa: F401
from showrunner.app.profiles.profile import Profile
from showrunner.core.cue import Cue, write_cues
from showrunner.stages.subtitles import Step, StepKind, SubtitlePlan
from showrunner.ui.i18n.catalog import tr
from showrunner.ui.quick.library import WAITING
from showrunner.ui.quick.preview import subtitle_work
from showrunner.ui.quick.window import WindowController

from .conftest import program_statuses, with_engines
from .test_choices import open_season, settle
from .test_discard import _all, _click, _named

CUES = [Cue(1.0, 2.0, "Bir."), Cue(2.1, 3.4, "İki."), Cue(4.0, 6.0, "Üç.")]


@pytest.fixture
def controller(qapp: QApplication) -> Iterator[WindowController]:
    controller = WindowController(statuses=program_statuses, make_pipeline=with_engines)
    yield controller
    controller.deleteLater()


def hold(
    controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path, files: int = 2, queued: bool = True
) -> list[Path]:
    """A season whose first `files` files a job holds for approval, each with a translation made; the job is a queue
    item where `queued`, as the queue keeps every job that ends with a file waiting."""
    open_season(controller, library, qtbot)
    controller.set_subtitle_choice("output", "new-file")
    controller.set_subtitle_choice("sync", "ffsubsync")
    settle(controller, qtbot)
    results = ResultStore(tmp_path / "results")
    controller.review_screen._results = lambda: results
    jobs = controller.run.jobs.store
    steps = []
    for file in controller.workspace.current_files()[:files]:
        work = subtitle_work(file)
        assert work is not None
        made = tuple(
            replace(f, steps=(Step(StepKind.TRANSLATE, model="m"), *f.steps), waits=True) for f in work.finished
        )
        work = replace(work, finished=made)
        result = results.final(work, work.finished[0])
        result.parent.mkdir(parents=True, exist_ok=True)
        write_cues(result, CUES)
        plan = StagePlan("subtitles", PlanState.CHANGES, work, writes=True)
        steps.append((file.item, FileStamp(0, 0, ""), plan, "key"))
    job = jobs.create("key", {"key": Profile.defaults("Test")}, steps)
    for position in range(len(steps)):
        jobs.set_state(job, position, StepState.HELD)
    paths = [item.file.path for item, *_ in steps]
    controller.held_job = job  # type: ignore[attr-defined]
    if queued:
        jobs.enqueue(job, "Season 1", paths)
    queue = controller.run.queue
    queue._items = jobs.queued()
    queue._reload_waiting()
    return paths


@pytest.fixture
def started(controller: WindowController, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The jobs approval starts; none runs, these tests stop before the mux."""
    found: list[int] = []
    monkeypatch.setattr(controller.run.jobs, "start", lambda job, name, queued=False: found.append(job))
    return found


def test_waiting_files_are_counted_marked_and_offer_approve_and_mux(
    controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path
) -> None:
    first, _second = hold(controller, library, qtbot, tmp_path)
    review = controller.review_screen
    assert review.waiting_count == 2
    # The library marks the file and the season above it.
    tree = controller.tree
    row = tree.index_of(str(first))
    assert tree.data(row, WAITING) == str(first)
    assert tree.data(row.parent(), WAITING) == str(first)
    review.open_waiting()
    view = review.view
    assert view["head"]["waits"]
    assert view["head"]["ready"]
    assert view["head"]["approve_place"].endswith("(2)")
    assert view["head"]["send_back"] == tr("review.send_back.every")
    assert [p["waits"] for p in view["places"]][:3] == [2, 1, 1]
    assert [f["key"] for f in view["filters"]] == ["all", "look", "steps", "edited", "marked"]
    # Every line of a translation is a change of the steps.
    assert {f["key"]: f["label"] for f in view["filters"]}["steps"] == "Changed by steps 3"
    assert all(row["translated"] for row in view["rows"])


def test_a_marked_line_is_sent_back_and_the_file_keeps_waiting(
    controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path, started: list[int]
) -> None:
    first, _ = hold(controller, library, qtbot, tmp_path)
    review = controller.review_screen
    review.open(str(first), -1)
    review.mark(1, True)
    view = review.view
    assert [row["marked"] for row in view["rows"]] == [False, True, False]
    assert view["head"]["marked"] == "1 marked to translate again"
    assert view["head"]["send_back"] == "Send back the marked line"
    review.filter = "marked"
    assert [row["text"] for row in review.view["rows"]] == ["İki."]
    review.accept_translation(0)
    review.filter = "all"
    assert review.view["rows"][0]["accepted"]
    review.send_back()
    (sent, other) = controller.run.queue.waiting
    assert (sent.path, sent.sending, other.sending) == (first, 1, 0)
    assert sent.plan.finished[0].steps[-1].kind is StepKind.AGAIN
    assert started
    # Until the lines are back the screen says so and Approve and mux is greyed.
    view = review.view
    assert view["sending"] == "Translating 1 line again… The file keeps waiting; your edits stay."
    assert not view["head"]["ready"]
    # The lines stay in view as they were, read only, until the new ones are back.
    assert [(r["text"], r["readonly"]) for r in view["rows"]] == [(c.text, True) for c in CUES]
    review.edit(0, "Değişti.")
    assert review.view["rows"][0]["text"] == CUES[0].text
    (held,) = controller.workspace.batches.edits.files.values()
    assert (held.marks, len(held.rounds)) == (frozenset(), 1)


def test_approve_moves_to_the_next_waiting_file_and_then_says_none_is_left(
    controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path, started: list[int]
) -> None:
    first, second = hold(controller, library, qtbot, tmp_path)
    review = controller.review_screen
    review.open(str(first), -1)
    review.edit(0, "Bir!")
    review.approve(False)
    assert [w.path for w in controller.run.queue.waiting] == [second]
    assert len(started) == 1
    job = controller.run.jobs.store.load(started[0])
    work = job.steps[0].plan.plan
    assert isinstance(work, SubtitlePlan)
    assert (job.steps[0].state, work.waits, len(work.finished[0].edits)) == (StepState.PENDING, False, 1)
    view = review.view
    assert view["head"]["title"] != ""
    assert view["head"]["waits"]
    review.approve(True)
    assert controller.run.queue.waiting == []
    assert review.view["note"] == tr("review.approved_all")
    assert review.waiting_count == 0


def test_mux_without_it_takes_the_subtitle_out_of_the_job(
    controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path, started: list[int]
) -> None:
    (first,) = hold(controller, library, qtbot, tmp_path, files=1)
    review = controller.review_screen
    review.open(str(first), -1)
    assert review.view["head"]["without_ask"].startswith("Mux without the ")
    review.mux_without()
    work = controller.run.jobs.store.load(started[0]).steps[0].plan.plan
    assert isinstance(work, SubtitlePlan)
    assert work.finished == ()
    assert review.view["note"] == tr("review.approved_all")


def test_the_waiting_header_draws_and_a_file_not_waiting_keeps_save(
    load: Any,
    controller: WindowController,
    library: Library,
    qtbot: QtBot,
    tmp_path: Path,
    qt_warnings: Any,
    started: list[int],
) -> None:
    load()
    (first,) = hold(controller, library, qtbot, tmp_path, files=1)
    controller.review_screen.open(str(first), -1)
    qtbot.waitUntil(lambda: load.window.property("reviewShown") is True)
    assert load() == []
    window = load.window
    assert _named(window, "approveButton").isVisible()
    assert _named(window, "moreButton").isVisible()
    assert not _named(window, "writeButton").isVisible()
    assert _named(window, "reviewTab").property("badge") == "⏸ 1"
    # The click approves this file.
    _click(window, _named(window, "approveButton"))
    qtbot.waitUntil(lambda: started != [])
    assert load() == []
    assert not _named(window, "approveButton").isVisible()
    assert _named(window, "writeButton").isVisible()
    assert _named(window, "reviewTab").property("badge") == ""
    assert _named(window, "approvalText").property("text") == tr("review.approved_all")
    assert qt_warnings() == []


def test_an_apply_job_that_ends_with_a_file_waiting_stays_in_the_queue(
    controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (first,) = hold(controller, library, qtbot, tmp_path, files=1, queued=False)
    job = controller.held_job  # type: ignore[attr-defined]
    monkeypatch.setattr(type(controller.run.jobs), "last", property(lambda self: (job, "Season 1", [first])))
    controller.run.queue._on_ended(JobResult((StepRecord(0, first, "subtitles", StepState.HELD),)))
    (row,) = controller.run.queue.rows
    assert (row["state"], row["state_text"]) == ("held", "Waits for approval")
    assert row["detail"].startswith("1 file waits for approval.")
    # Not offered again at the next start: the queue lists it.
    controller.run.jobs.check_unfinished()
    assert controller.run.jobs.offer == {}


def test_the_tab_the_library_mark_and_the_row_buttons_act_on_click(
    load: Any, controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path, qt_warnings: Any
) -> None:
    load()
    first, _ = hold(controller, library, qtbot, tmp_path)
    window = load.window
    root = window.contentItem()
    # The library's mark on the season opens the screen on its first waiting file.
    qtbot.waitUntil(lambda: any(i.isVisible() for i in _all(root) if i.objectName() == "waitingMark"))
    load()
    _click(window, _visible_first(root, "waitingMark"))
    qtbot.waitUntil(lambda: window.property("reviewShown") is True)
    assert controller.review_screen.view["head"]["waits"]
    load()
    # ✕ marks, ↶ unmarks, ✓ accepts: the buttons of a translated line.
    _click(window, _visible_first(root, "markLine"))
    qtbot.waitUntil(lambda: controller.review_screen.view["rows"][0]["marked"])
    load()
    _click(window, _visible_first(root, "unmarkLine"))
    qtbot.waitUntil(lambda: not controller.review_screen.view["rows"][0]["marked"])
    load()
    _click(window, _visible_first(root, "acceptTranslation"))
    qtbot.waitUntil(lambda: controller.review_screen.view["rows"][0]["accepted"])
    # The row menu marks too.
    menu = _named(window, "lineMenu")
    menu.picked.emit("mark")
    assert controller.review_screen.view["rows"][0]["marked"]
    # The tab, with files waiting, opens the first that waits.
    window.setProperty("reviewShown", False)
    load()
    controller.review_screen.pick_place("")
    _click(window, _named(window, "reviewTab"))
    qtbot.waitUntil(lambda: window.property("reviewShown") is True)
    assert controller.review_screen.view["head"]["waits"]
    assert [p["id"] for p in controller.review_screen.view["places"] if p["selected"]] == [str(first)]
    assert load() == []
    assert qt_warnings() == []


def _visible_first(root: Any, name: str) -> Any:
    return next(item for item in _all(root) if item.objectName() == name and item.isVisible())


def test_the_tab_stays_in_the_open_place_where_no_file_waits(
    controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path
) -> None:
    hold(controller, library, qtbot, tmp_path)
    # Season 2 of the same show waits for nothing: the tab opens the screen there and says so.
    season = next(i for i in library.items if i.identity.season == 2 and i.identity.show == "Show Name")
    controller.select(controller.tree.index_of(str(season.file.path)).parent())
    settle(controller, qtbot)
    opened: list[bool] = []
    review = controller.review_screen
    review.opened.connect(lambda: opened.append(True))
    review.open_waiting()
    assert opened == [True]
    assert controller.workspace.selected.endswith("Season 2")
    assert review.view["note"] == tr("review.none_waiting")
    # Season 2 has no finished subtitle: the one message says so, without a second line under it.
    assert review.view["empty"] == ""
    assert review.waiting_count == 2


def test_a_file_made_again_first_keeps_its_earlier_lines_in_view_read_only(
    controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path, started: list[int]
) -> None:
    (first,) = hold(controller, library, qtbot, tmp_path, files=1)
    review = controller.review_screen
    review.open(str(first), -1)
    assert [r["text"] for r in review.view["rows"]] == [c.text for c in CUES]
    # Its result is gone, so Approve makes the subtitles again first and the file waits once more.
    (held,) = controller.run.queue.waiting
    controller.review_screen._results().final(held.plan, held.plan.finished[0]).unlink()
    review.approve(False)
    view = review.view
    assert view["note"] == tr("review.made_again")
    assert view["sending"] == tr("review.making_again")
    assert [(r["text"], r["readonly"]) for r in view["rows"]] == [(c.text, True) for c in CUES]
    assert not view["head"]["ready"]
