"""A file that waits for approval: its subtitle step holds once the subtitles are made and its mux waits with it, also
after a restart; approving it muxes the subtitle as laid then, sending lines back translates them again as a step of
the same job while the file keeps waiting, and muxing without it leaves the subtitle out of the new file."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, ClassVar

from showrunner.app.batches.edits import EditLayer
from showrunner.app.jobs.approval import approve, send_back, waiting, without
from showrunner.app.jobs.preview import preview
from showrunner.app.jobs.queue import ItemState, item_state
from showrunner.app.jobs.results import ResultStore, subtitle_key
from showrunner.app.jobs.run import create_job, run_job
from showrunner.app.jobs.stages import (
    CleanupSets,
    MuxStage,
    Recovery,
    Resumed,
    Stage,
    StagePlan,
    StepResult,
    SubtitlesStage,
    TracksStage,
)
from showrunner.app.jobs.store import JobStore, QueuedJob, QueueMark, StepState
from showrunner.app.profiles import registered  # noqa: F401
from showrunner.app.profiles.profile import Profile
from showrunner.app.review.actions import LineActions
from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.core.language import Language
from showrunner.core.media import Episode, MediaFile, MediaItem
from showrunner.core.track import SubtitleProperties, Track, TrackKind, VideoProperties
from showrunner.stages.mux import MuxPlan
from showrunner.stages.subtitles import AiModels, Approval, StepKind, SubtitlesOptions, Wanted
from showrunner.stages.subtitles.plan import EditsOf
from showrunner.stages.subtitles.translate import again_runner, translate_runner
from showrunner.stages.subtitles.work import StepWork
from showrunner.tools.ai import ChatAnswer, ChatRequest
from showrunner.tools.cleanit import RuleBook
from showrunner.tools.probe import Programs

TRACKS = (
    Track(0, TrackKind.VIDEO, "V_MPEGH/ISO/HEVC", video=VideoProperties(1920, 1080)),
    Track(1, TrackKind.SUBTITLE, "S_TEXT/UTF8", Language("eng"), subtitle=SubtitleProperties()),
)
AI = AiModels("sample:9b", ("sample:9b",), window=2, context=1)
PROFILE = Profile.defaults("Test").with_options(
    "subtitles", SubtitlesOptions(languages={"de": Wanted.WANTED}, approval=Approval.TRANSLATIONS)
)


def reading(work: StepWork, cancel: threading.Event | None) -> None:
    write_cues(work.output, [Cue(float(n), n + 0.5, f"line {n}") for n in range(4)])


@dataclass
class Muxer:
    """Plans as Mux does and keeps the plan it is given instead of running mkvmerge."""

    inner: MuxStage
    made: list[MuxPlan] = field(default_factory=list)

    id: ClassVar[str] = "mux"
    remuxes: ClassVar[bool] = True

    def plan(self, item: MediaItem, profile: Profile) -> StagePlan:
        return self.inner.plan(item, profile)

    def apply(self, plan: StagePlan, cancel: threading.Event | None, progress: Any = None) -> StepResult:
        assert isinstance(plan.plan, MuxPlan)
        self.made.append(plan.plan)
        return StepResult(True)

    def resume(self, plan: StagePlan, before: Any, cancel: threading.Event | None) -> Resumed:
        return Resumed(Recovery.REDO)


@dataclass
class Setup:
    item: MediaItem
    results: ResultStore
    jobs: Path
    muxer: Muxer
    stages: Callable[[Any], tuple[Stage, ...]]
    layer: EditLayer = field(default_factory=EditLayer)

    def store(self) -> JobStore:
        """The job store opened again, as after a restart."""
        return JobStore(self.jobs)

    def run(self, job: int, backend: Any) -> list[StepState]:
        given = self.stages(backend)
        return [r.state for r in run_job(self.store(), job, given, read=lambda path: self.item.file).steps]

    def edits_of(self) -> EditsOf:
        def of(video: Path, finished: Any) -> Any:
            held = self.layer.of(subtitle_key(video, finished))
            return held.edits, held.declines, held.rounds

        return of


def setup(tmp_path: Path) -> Setup:
    video = tmp_path / "Show Name - S01E01.mkv"
    video.write_bytes(b"matroska")
    item = MediaItem(Episode("Show Name", 1, 1), MediaFile(video, "matroska", tracks=TRACKS))
    results = ResultStore(tmp_path / "results")

    def subtitles(backend: Any) -> SubtitlesStage:
        runners = {
            StepKind.READ: reading,
            StepKind.TRANSLATE: translate_runner(lambda: backend, RuleBook),
            StepKind.AGAIN: again_runner(lambda: backend, RuleBook),
        }
        return SubtitlesStage(results, runners, CleanupSets(), ai=AI)

    available = subtitles(None).available
    muxer = Muxer(MuxStage(Path("mkvmerge"), Programs(), results=results, available=available, ai=AI))
    return Setup(item, results, tmp_path / "jobs.sqlite3", muxer, lambda b: (TracksStage(), subtitles(b), muxer))


def start(given: Setup, backend: Any) -> int:
    stages = given.stages(backend)
    return create_job(given.store(), preview([given.item], PROFILE, stages), PROFILE, stages)


def test_the_file_waits_after_its_subtitles_and_is_muxed_as_laid_once_approved(tmp_path: Path, translator: Any) -> None:
    given = setup(tmp_path)
    job = start(given, translator())
    # The subtitle step holds and the mux waits with it: nothing is skipped, nothing is muxed.
    assert given.run(job, translator()) == [StepState.HELD, StepState.HELD]
    assert given.muxer.made == []
    # A held item waits for the user: the queue does not run it again by itself, yet it holds its file.
    states = tuple(step.state for step in given.store().load(job).steps)
    assert item_state(QueuedJob(job, "", (), QueueMark.QUEUED, "", states), False) is ItemState.HELD
    # Found again after a restart, with the plan the job holds.
    (file,) = waiting(given.store())
    assert (file.path, file.sending) == (given.item.file.path, 0)
    finished = file.plan.finished[0]
    key = subtitle_key(file.path, finished)
    base = read_cues(given.results.final(file.plan, finished))
    assert LineActions(given.layer).edit(key, base, 0, "Hallo.")
    approve(given.store(), given.results, file, given.edits_of())
    assert waiting(given.store()) == []
    assert given.run(job, translator()) == [StepState.DONE, StepState.DONE]
    (made,) = given.muxer.made
    content = made.tracks[-1].content
    assert content is not None
    assert [c.text for c in read_cues(content)] == ["Hallo.", "tr line 1", "tr line 2", "tr line 3"]


class Fresh:
    """Answers as the translator does, with "neu" for "tr", and keeps what it was asked."""

    def __init__(self, translator: Any) -> None:
        self._inner = translator()
        self.asked: list[ChatRequest] = self._inner.asked

    def chat(self, request: ChatRequest, cancel: threading.Event | None = None) -> ChatAnswer:
        answer = self._inner.chat(request, cancel)
        return replace(answer, text=answer.text.replace("tr ", "neu "))


def test_lines_sent_back_are_translated_again_as_a_step_of_the_same_job_and_the_file_keeps_waiting(
    tmp_path: Path, translator: Any
) -> None:
    given = setup(tmp_path)
    job = start(given, translator())
    given.run(job, translator())
    (file,) = waiting(given.store())
    finished = file.plan.finished[0]
    key = subtitle_key(file.path, finished)
    base = read_cues(given.results.final(file.plan, finished))
    actions = LineActions(given.layer)
    # An edit stays and is not sent; the marked line is.
    assert actions.edit(key, base, 0, "Hallo.")
    assert actions.mark(key, base, 2)
    lines = actions.send_back(key, base)
    send_back(given.store(), given.results, file, given.edits_of(), len(lines))
    (sent,) = waiting(given.store())
    assert sent.sending == 1
    assert sent.plan.finished[0].steps[-1].kind is StepKind.AGAIN
    backend = Fresh(translator)
    assert given.run(job, backend) == [StepState.HELD, StepState.HELD]
    # The earlier translation goes along, so the answer is a new one; the neighbouring lines go as context, as in a
    # translation's own windows, and only the sent line is asked for.
    (request,) = backend.asked
    assert "tr line 2" in request.messages[-1].content
    asked = request.messages[0].content
    assert asked.index("line 1") < asked.index("Translate these cues:") < asked.index("line 2") < asked.index("line 3")
    assert "[2]" not in asked
    (file,) = waiting(given.store())
    assert file.sending == 0
    again = file.plan.finished[0]
    laid = actions.laid(key, read_cues(given.results.final(file.plan, again))).cues
    assert [c.text for c in laid] == ["Hallo.", "tr line 1", "neu line 2", "tr line 3"]


def test_mux_without_it_leaves_the_subtitle_out_and_keeps_its_lines(tmp_path: Path, translator: Any) -> None:
    given = setup(tmp_path)
    job = start(given, translator())
    given.run(job, translator())
    (file,) = waiting(given.store())
    finished = file.plan.finished[0]
    key = subtitle_key(file.path, finished)
    base = read_cues(given.results.final(file.plan, finished))
    assert LineActions(given.layer).edit(key, base, 0, "Hallo.")
    without(given.store(), given.results, file, key, given.edits_of())
    assert given.run(job, translator()) == [StepState.DONE, StepState.DONE]
    (made,) = given.muxer.made
    assert all(track.content is None for track in made.tracks)
    assert len(made.tracks) == len(TRACKS)
    assert given.layer.of(key).edits


def test_approve_makes_the_subtitles_again_first_where_their_result_is_gone(tmp_path: Path, translator: Any) -> None:
    given = setup(tmp_path)
    job = start(given, translator())
    given.run(job, translator())
    (file,) = waiting(given.store())
    given.results.final(file.plan, file.plan.finished[0]).unlink()
    # The mux never takes lines the screen did not show: the file is made again and waits once more.
    assert not approve(given.store(), given.results, file, given.edits_of())
    (again,) = waiting(given.store())
    assert (again.busy, again.sending) == (True, 0)
    assert given.run(job, translator()) == [StepState.HELD, StepState.HELD]
    assert given.muxer.made == []
    (file,) = waiting(given.store())
    assert approve(given.store(), given.results, file, given.edits_of())
