"""A sync that needs review, from its plan through a run to what each view says: the file list, Preview and its Accept
and Open, the library's Needs a look mark and the Jobs drawer; and a changed threshold judging the kept result again
without the engine."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar

import pytest
from pytestqt.qtbot import QtBot

from showrunner.app.jobs.hashing import FileStamp
from showrunner.app.jobs.results import ResultStore
from showrunner.app.jobs.run import JobResult, StepRecord
from showrunner.app.jobs.stages import PlanState, StagePlan
from showrunner.app.jobs.store import StepState, StoredJob, StoredStep
from showrunner.app.library.library import Library
from showrunner.app.profiles.profile import Profile
from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.stages.subtitles import StepKind, SubtitlePlan
from showrunner.stages.subtitles.sync import SyncReport, sync_runner
from showrunner.stages.subtitles.work import StepWork
from showrunner.tools.sync import IN_SYNC_BELOW, UNSURE_BELOW, Setting, SyncOutcome, SyncRequest
from showrunner.ui.quick import preview, subtitles
from showrunner.ui.quick.jobs import JobProgress
from showrunner.ui.quick.preview import subtitle_work
from showrunner.ui.quick.window import WindowController

from .test_choices import open_season, settle
from .test_name_rows import _click, _visible


class Engine:
    """Stands in for ffsubsync: moves every line 2 s later and is barely sure of it."""

    name: ClassVar[str] = "ffsubsync"
    settings: ClassVar[tuple[Setting, ...]] = ()
    defaults: ClassVar[dict[str, str]] = {IN_SYNC_BELOW: "0.3", UNSURE_BELOW: "0.1"}
    audio = True

    def __init__(self) -> None:
        self.calls = 0

    def sync(self, request: SyncRequest) -> SyncOutcome:
        self.calls += 1
        write_cues(request.output, [Cue(c.start + 2.0, c.end + 2.0, c.text) for c in read_cues(request.subtitle)])
        return SyncOutcome(2.0, score=0.05, length=100.0)


@pytest.fixture
def results(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(preview, "results_dir", lambda: tmp_path / "results")
    return tmp_path / "results"


def first_file(controller: WindowController) -> tuple[Any, SubtitlePlan]:
    file = controller.workspace.current_files()[0]
    work = subtitle_work(file)
    assert work is not None
    return file, work


def run_sync(results: Path, work: SubtitlePlan, engine: Engine, tmp_path: Path) -> None:
    """The sync step of the plan's first finished subtitle, run as a job runs it, into the kept results."""
    (finished,) = work.finished
    index = next(n for n, step in enumerate(finished.steps) if step.kind is StepKind.SYNC)
    output = ResultStore(results).output(work, finished, index)
    output.parent.mkdir(parents=True, exist_ok=True)
    source = tmp_path / "paired.srt"
    write_cues(source, [Cue(10.0, 12.0, "merhaba")])
    given = StepWork(finished.steps[index], work.video, source, None, finished.language, None, output)
    sync_runner({"ffsubsync": engine})(given, None)


def subtitle_job(file: Any, work: SubtitlePlan) -> JobProgress:
    """A job of the file's subtitle work whose one step is done and the job still running."""
    path = file.item.file.path
    plan = StagePlan("subtitles", PlanState.CHANGES, work, writes=True)
    stored = StoredStep(0, file.item, FileStamp(1, 1, "x"), plan, StepState.PENDING)
    job = JobProgress(
        StoredJob(1, 0.0, "key", Profile.defaults("Test"), (stored,)),
        "Season 1",
        datetime.now(),
        lambda p: ("", p.stem),
    )
    job.step_changed(StepRecord(0, path, "subtitles", StepState.RUNNING, "", None), 0.0)
    job.step_changed(StepRecord(0, path, "subtitles", StepState.DONE, "", None), 1.0)
    return job


def plan_line(controller: WindowController) -> dict[str, Any]:
    (line,) = controller.subtitles["files"][0]["plan"]
    return line


def review_card(controller: WindowController, path: Path) -> dict[str, Any]:
    return next(row for row in controller.preview["rows"] if row.get("path") == str(path))


def sync_line(card: dict[str, Any]) -> dict[str, Any]:
    return next(line for line in card["detail"] if line["label"] == "Sync")


def test_a_sync_that_needs_review_is_marked_until_it_is_accepted_and_a_threshold_judges_it_again(
    engines: WindowController, library: Library, qtbot: QtBot, results: Path, tmp_path: Path
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    controller.set_subtitle_choice("output", "new-file")
    controller.set_subtitle_choice("sync", "ffsubsync")
    settle(controller, qtbot)
    file, work = first_file(controller)
    path = file.item.file.path
    # Planned, not run: nothing found, nothing to look at.
    assert (plan_line(controller)["found"], plan_line(controller)["review"]) == ("", False)
    assert sync_line(review_card(controller, path))["accept"] == -1
    assert controller.model.dot(path) != "needs_look"

    engine = Engine()
    run_sync(results, work, engine, tmp_path)
    controller.workspace.mark_files()
    found = "moved +2.00 s · needs review: score 0.05"
    assert (plan_line(controller)["found"], plan_line(controller)["review"]) == (found, True)
    card = review_card(controller, path)
    assert card["state"] == "look"
    assert sync_line(card)["text"] == f"Turkish is synced with ffsubsync · {found}"
    assert sync_line(card)["accept"] == 0
    assert controller.model.dot(path) == "needs_look"

    # A looser threshold judges the kept result again: the engine does not run.
    controller.set_setting("ffsubsync.unsure_below", "0.01")
    settle(controller, qtbot)
    assert (plan_line(controller)["found"], plan_line(controller)["review"]) == ("moved +2.00 s", False)
    assert sync_line(review_card(controller, path))["accept"] == -1
    assert controller.model.dot(path) != "needs_look"
    controller.set_setting("ffsubsync.unsure_below", "")
    settle(controller, qtbot)
    assert plan_line(controller)["review"] is True
    assert engine.calls == 1

    # Open asks for the synced subtitle; Accept takes it as it is and clears the mark.
    opened: list[str] = []
    controller.places.open_file = opened.append  # type: ignore[method-assign]
    controller.open_sync(str(path), 0)
    assert len(opened) == 1
    assert [cue.start for cue in read_cues(Path(opened[0]))] == [12.0]
    controller.accept_sync(str(path), 0)
    assert (plan_line(controller)["found"], plan_line(controller)["review"]) == (f"{found} · accepted", False)
    card = review_card(controller, path)
    assert (card["state"], sync_line(card)["accept"]) != ("look", 0)
    assert controller.model.dot(path) != "needs_look"
    # Accepted with the result: a threshold change keeps it.
    controller.set_setting("ffsubsync.unsure_below", "0.2")
    settle(controller, qtbot)
    assert plan_line(controller)["review"] is False


def test_the_jobs_drawer_says_what_the_sync_found_and_offers_accept_and_open(
    engines: WindowController, library: Library, qtbot: QtBot, results: Path, tmp_path: Path
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    controller.set_subtitle_choice("output", "new-file")
    controller.set_subtitle_choice("sync", "ffsubsync")
    settle(controller, qtbot)
    file, work = first_file(controller)
    path = file.item.file.path
    run_sync(results, work, Engine(), tmp_path)
    job = subtitle_job(file, work)
    # While the job runs nothing is offered.
    assert job.view(1.0)["rows"][0]["looks"] == []
    assert job.looks() == set()
    job.finish(JobResult(()), 2.0)
    row = job.view(2.0)["rows"][0]
    assert "Turkish subtitle: moved +2.00 s · needs review: score 0.05" in row["result"]
    assert row["review"] == ["Turkish subtitle: moved +2.00 s · needs review: score 0.05"]
    assert row["looks"] == [{"position": 0, "number": 0, "language": "Turkish"}]
    assert job.looks() == {path}
    # The drawer's job keeps the file under Needs a look, whatever its next plan holds.
    controller.model.set_job_looks(job.looks())
    assert controller.model.dot(path) == "needs_look"
    assert preview.accept_sync(job.subtitle_work(0), 0)  # type: ignore[arg-type]
    assert job.view(3.0)["rows"][0]["looks"] == []
    assert job.looks() == set()


def test_a_click_on_a_greyed_engine_asks_for_its_program(
    load: Any, controller: WindowController, library: Library, opened: list[str], qt_warnings: Any, qtbot: QtBot
) -> None:
    load()
    open_season(controller, library, qtbot)
    controller.set_subtitle_choice("output", "new-file")
    settle(controller, qtbot)
    load.window.setProperty("place", "subtitles")
    assert load() == []
    root = load.window.contentItem()
    _click(load.window, _visible(root, "segment_alass")[0])
    assert opened == ["alass"]
    assert controller.subtitles["rows"]  # the click picked nothing: the place is as it was
    assert next(r for r in controller.subtitles["rows"] if r["key"] == "sync")["value"] != "alass"
    # An engine that can run is picked, not asked for.
    _click(load.window, _visible(root, "segment_ffsubsync")[0])
    assert opened == ["alass"]
    assert qt_warnings() == []


def test_accept_in_the_jobs_drawer_and_on_a_review_card_clears_the_mark(
    load: Any,
    controller: WindowController,
    library: Library,
    qt_warnings: Any,
    qtbot: QtBot,
    results: Path,
    tmp_path: Path,
) -> None:
    load()
    open_season(controller, library, qtbot)
    controller.set_subtitle_choice("output", "new-file")
    controller.set_subtitle_choice("sync", "ffsubsync")
    settle(controller, qtbot)
    file, work = first_file(controller)
    path = file.item.file.path
    run_sync(results, work, Engine(), tmp_path)
    job = subtitle_job(file, work)
    job.finish(JobResult(()), 2.0)
    controller.jobs._progress = job  # the job the drawer shows once it ended
    controller.jobs.sync_accepted()
    assert controller.model.dot(path) == "needs_look"
    load.window.setProperty("drawerOpen", True)
    assert load() == []
    root = load.window.contentItem()
    assert len(_visible(root, "openJobSync")) == 1
    _click(load.window, _visible(root, "acceptJobSync")[0])
    assert load() == []
    assert controller.jobs.looks() == set()
    assert controller.model.dot(path) != "needs_look"
    assert _visible(root, "acceptJobSync") == []

    # The engine runs again: a new result, which needs a look again, here on Preview's card.
    run_sync(results, work, Engine(), tmp_path)
    controller.workspace.mark_files()
    assert controller.model.dot(path) == "needs_look"
    load.window.setProperty("drawerOpen", False)
    load.window.setProperty("place", "preview")
    assert load() == []
    _click(load.window, _visible(root, "expand")[0])
    assert load() == []
    assert len(_visible(root, "openSync")) == 1
    _click(load.window, _visible(root, "acceptSync")[0])
    assert load() == []
    assert controller.model.dot(path) != "needs_look"
    assert _visible(root, "acceptSync") == []
    assert qt_warnings() == []


def test_a_doubt_the_meaning_pairs_set_aside_is_a_note_on_previews_card_and_not_in_the_file_list(
    engines: WindowController, library: Library, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = engines
    report = SyncReport("ffsubsync", 2.0, 1.0, 0.05, 2.0, in_sync=False, needs_review=False, doubt_set_aside=True)
    for module in (preview, subtitles):
        monkeypatch.setattr(module, "kept_sync", lambda work, finished, store=None: report)
    open_season(controller, library, qtbot)
    controller.set_subtitle_choice("output", "new-file")
    controller.set_subtitle_choice("sync", "ffsubsync")
    settle(controller, qtbot)
    file, _ = first_file(controller)
    line = sync_line(review_card(controller, file.item.file.path))
    assert line["doubt"] == "ffsubsync doubted it (score 0.05); the meaning pairs agree"
    assert line["accept"] == -1
    assert plan_line(controller)["found"] == "moved +2.00 s"
