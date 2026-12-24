"""A job that goes on once its kept results are gone, cleared or pruned: a file whose mux still needs one has its
subtitles made again first, never the lines of an approved file unseen, and a file that is done is left alone."""

from __future__ import annotations

import os
import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, ClassVar

import pytest

from showrunner.app.jobs.approval import approve, waiting
from showrunner.app.jobs.preview import preview
from showrunner.app.jobs.run import create_job, run_job
from showrunner.app.jobs.stages import (
    SOURCE_GONE,
    MuxStage,
    Recovery,
    Resumed,
    Stage,
    StagePlan,
    StepResult,
    SubtitlesStage,
    TracksStage,
)
from showrunner.app.jobs.store import JobStore, StepState
from showrunner.app.settings.app_settings import AppSettings
from showrunner.core.cue import read_cues
from showrunner.core.media import Episode, MediaItem, SubtitleFile
from showrunner.stages.mux import MuxPlan
from showrunner.stages.subtitles import Approval, StepKind
from showrunner.tools.probe import Programs
from showrunner.tools.process import ProcessCancelledError

from .test_approval import setup as approval_setup
from .test_approval import start
from .test_subtitles import CLEANUP, ENGINES, Engines, Killed, setup  # noqa: F401 (the fixture)

DONE, FAILED, HELD, PENDING = StepState.DONE, StepState.FAILED, StepState.HELD, StepState.PENDING
RUNNING, SKIPPED, STALE = StepState.RUNNING, StepState.SKIPPED, StepState.STALE


@dataclass
class Muxer:
    """Plans as Mux does and reads each finished subtitle, as mkvmerge would, instead of running it."""

    inner: MuxStage
    before: Callable[[MuxPlan], None] = lambda plan: None  # called as the mux starts
    recovery: Recovery = Recovery.REDO
    muxed: list[tuple[str, list[str]]] = field(default_factory=list)

    id: ClassVar[str] = "mux"
    remuxes: ClassVar[bool] = True

    def plan(self, item: MediaItem, profile: Any) -> StagePlan:
        return self.inner.plan(item, profile)

    def apply(self, plan: StagePlan, cancel: threading.Event | None, progress: Any = None) -> StepResult:
        assert isinstance(plan.plan, MuxPlan)
        self.before(plan.plan)
        lines = [cue.text for t in plan.plan.tracks if t.content is not None for cue in read_cues(t.content)]
        self.muxed.append((plan.plan.source.name, lines))
        return StepResult(True)

    def resume(self, plan: StagePlan, before: Any, cancel: threading.Event | None) -> Resumed:
        return Resumed(self.recovery, StepResult(True) if self.recovery is Recovery.SETTLED else None)


class Job:
    """A stored job over one or two episodes, each with a Turkish subtitle cleaned and synced for the new file."""

    def __init__(self, given: tuple[Any, ...], tmp_path: Path, files: int = 1) -> None:
        item, self.profile, self.engines, self.results = given
        self.items = [item]
        for number in range(2, files + 1):
            video = tmp_path / f"Show Name - S01E0{number}.mkv"
            paired = video.with_suffix(".tr.srt")
            video.write_bytes(b"matroska" * number)
            shutil.copyfile(item.subtitles[0].path, paired)
            self.items.append(
                MediaItem(
                    Episode("Show Name", 1, number),
                    replace(item.file, path=video),
                    (SubtitleFile(paired, item.subtitles[0].language),),
                )
            )
        subtitles = SubtitlesStage(self.results, dict.fromkeys(ENGINES, self.engines), CLEANUP)
        inner = MuxStage(
            Path("mkvmerge"), Programs(), results=self.results, available=subtitles.available, cleanup=CLEANUP
        )
        self.muxer = Muxer(inner)
        self.stages: tuple[Stage, ...] = (TracksStage(), subtitles, self.muxer)
        self.store = JobStore(tmp_path / "jobs.sqlite3")
        self.id = create_job(self.store, preview(self.items, self.profile, self.stages), self.profile, self.stages)

    def run(self, **given: Any) -> list[StepState]:
        steps = run_job(self.store, self.id, self.stages, read=lambda path: self.items[0].file, **given).steps
        return [step.state for step in steps]

    def states(self) -> list[StepState]:
        return [step.state for step in self.store.load(self.id).steps]

    def messages(self) -> list[str]:
        return [step.message for step in self.store.load(self.id).steps]

    def stop_before_mux(self) -> None:
        """The first file's subtitles made, and the run stopped before its mux."""
        pause = threading.Event()
        self.run(pause=pause, progress=lambda done, total: pause.set())
        assert self.states()[:2] == [DONE, PENDING]

    def forget(self) -> None:
        shutil.rmtree(self.results.root)


@pytest.fixture
def job(setup, tmp_path: Path) -> Job:  # noqa: F811 (the fixture)
    return Job(setup, tmp_path)


def test_a_resume_makes_the_subtitles_again_before_the_mux(job: Job) -> None:
    job.stop_before_mux()
    job.forget()
    assert job.run() == [DONE, DONE]
    assert job.muxer.muxed == [("Show Name - S01E01.mkv", ["MERHABA"])]


def test_a_mux_that_was_running_makes_them_again_too(job: Job) -> None:
    def die(plan: MuxPlan) -> None:
        raise Killed

    job.muxer.before = die
    with pytest.raises(Killed):
        job.run()
    assert job.states() == [DONE, RUNNING]
    job.forget()
    job.muxer.before = lambda plan: None
    assert job.run() == [DONE, DONE]
    assert len(job.muxer.muxed) == 1


def test_a_mux_the_resume_settles_makes_nothing_again(job: Job) -> None:
    """The new file was made and the original moved: only the name was left, which needs no result."""
    job.stop_before_mux()
    job.store.set_state(job.id, 1, RUNNING)
    job.forget()
    job.muxer.recovery = Recovery.SETTLED
    ran = job.engines.ran.copy()
    assert job.run() == [DONE, DONE]
    assert (job.engines.ran, job.muxer.muxed) == (ran, [])


def test_a_retry_of_a_failed_mux_makes_them_again(job: Job) -> None:
    def fail(plan: MuxPlan) -> None:
        raise OSError("disk full")

    job.muxer.before = fail
    assert job.run() == [DONE, FAILED]
    job.forget()
    job.store.retry(job.id)
    job.muxer.before = lambda plan: None
    assert job.run() == [DONE, DONE]
    assert len(job.muxer.muxed) == 1


def test_only_the_file_whose_mux_waits_is_made_again(setup, tmp_path: Path) -> None:  # noqa: F811
    job = Job(setup, tmp_path, files=2)

    def fail_second(plan: MuxPlan) -> None:
        if plan.source == job.items[1].file.path:
            raise OSError("disk full")

    job.muxer.before = fail_second
    assert job.run() == [DONE, DONE, DONE, FAILED]
    job.forget()
    job.store.retry(job.id)
    job.muxer.before = lambda plan: None
    job.engines.ran.clear()
    assert job.run() == [DONE] * 4
    assert job.engines.ran[StepKind.CLEAN] == 1
    assert [name for name, _ in job.muxer.muxed] == [item.file.path.name for item in job.items]


def test_kept_results_are_not_made_again(job: Job) -> None:
    job.stop_before_mux()
    ran = job.engines.ran.copy()
    assert job.run() == [DONE, DONE]
    assert job.engines.ran == ran


def test_a_video_changed_since_fails_the_file_and_makes_nothing(job: Job) -> None:
    job.stop_before_mux()
    job.forget()
    job.items[0].file.path.write_bytes(b"another film")
    ran = job.engines.ran.copy()
    assert job.run() == [STALE, SKIPPED]
    assert (job.engines.ran, job.muxer.muxed) == (ran, [])


def test_a_video_changed_while_they_were_made_again_fails_the_file(job: Job) -> None:
    job.stop_before_mux()
    job.forget()
    job.engines.kill = StepKind.SYNC
    with pytest.raises(Killed):
        job.run()
    assert job.states() == [RUNNING, PENDING]
    job.engines.kill = None
    job.items[0].file.path.write_bytes(b"another film")
    assert job.run() == [STALE, SKIPPED]
    assert job.muxer.muxed == []


def test_a_source_that_is_gone_fails_the_file_and_says_so(job: Job) -> None:
    job.stop_before_mux()
    job.forget()
    paired = job.items[0].subtitles[0].path
    paired.unlink()
    assert job.run() == [FAILED, SKIPPED]
    assert job.messages()[0] == f"{SOURCE_GONE}: {paired.name}"
    assert job.muxer.muxed == []


def test_a_cancel_while_they_are_made_again_goes_on_from_there(job: Job) -> None:
    job.stop_before_mux()
    job.forget()
    engine = Engines.__call__

    def cancelled(self: Engines, work: Any, cancel: Any) -> None:
        if work.step.kind is StepKind.SYNC:
            raise ProcessCancelledError("cancelled", ())
        engine(self, work, cancel)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Engines, "__call__", cancelled)
        assert job.run() == [RUNNING, PENDING]
    assert job.states() == [RUNNING, PENDING]
    assert job.run() == [DONE, DONE]
    assert len(job.muxer.muxed) == 1


def test_an_approved_file_waits_again_once_its_subtitles_are_made_again(tmp_path: Path, translator: Any) -> None:
    given = approval_setup(tmp_path)
    job = start(given, translator())
    given.run(job, translator())
    (file,) = waiting(given.store())
    assert approve(given.store(), given.results, file, given.edits_of())
    # Approved, and stopped after its subtitle step ended.
    given.store().set_state(job, 0, DONE)
    shutil.rmtree(given.results.root)
    assert given.run(job, translator()) == [HELD, HELD]
    assert given.muxer.made == []
    (file,) = waiting(given.store())
    assert not file.busy
    assert approve(given.store(), given.results, file, given.edits_of())
    assert given.run(job, translator()) == [DONE, DONE]
    (muxed,) = given.muxer.made
    assert all(track.content is None or track.content.is_file() for track in muxed.tracks)


@pytest.mark.parametrize("gone", ["all", "reference"])
def test_an_approved_file_waits_again_where_its_results_go_before_it_runs(
    tmp_path: Path, translator: Any, gone: str
) -> None:
    given = approval_setup(tmp_path)
    job = start(given, translator())
    given.run(job, translator())
    (file,) = waiting(given.store())
    assert approve(given.store(), given.results, file, given.edits_of())
    if gone == "all":
        shutil.rmtree(given.results.root)
    else:  # everything made from the reference is made again with it
        given.results.starts(file.plan).unlink(missing_ok=True)
        given.results.reference(file.plan).unlink()
    assert given.run(job, translator()) == [HELD, HELD]
    assert given.muxer.made == []


def test_a_run_prunes_no_result_a_file_of_its_job_still_needs(setup, tmp_path: Path) -> None:  # noqa: F811
    job = Job(setup, tmp_path, files=2)

    def fail_first(plan: MuxPlan) -> None:
        if plan.source == job.items[0].file.path:
            raise OSError("disk full")

    job.muxer.before = fail_first
    pause = threading.Event()
    job.run(pause=pause, progress=lambda done, total: pause.set() if done == 2 else None)
    assert job.states() == [DONE, FAILED, PENDING, PENDING]
    other = job.results.root / "unused"
    other.mkdir()
    for folder in job.results.root.iterdir():
        then = folder.stat().st_mtime - (AppSettings.keep_days + 1) * 86400
        os.utime(folder, (then, then))
    assert job.run() == [DONE, FAILED, DONE, DONE]
    assert not other.exists()
    ran = job.engines.ran.copy()
    job.store.retry(job.id)
    job.muxer.before = lambda plan: None
    assert job.run() == [DONE] * 4
    assert job.engines.ran == ran


def test_every_kind_of_approval_is_asked_again(setup, tmp_path: Path) -> None:  # noqa: F811
    item, profile, engines, results = setup
    options = replace(profile.for_stage("subtitles"), approval=Approval.EVERY)
    job = Job((item, profile.with_options("subtitles", options), engines, results), tmp_path)
    assert job.run() == [HELD, HELD]
    (file,) = waiting(job.store)
    assert approve(job.store, results, file, lambda video, finished: ((), frozenset(), ()))
    job.store.set_state(job.id, 0, DONE)
    job.forget()
    assert job.run() == [HELD, HELD]
    assert job.muxer.muxed == []
