"""Shifted stretches of a sync through the subtitle step of a job and the Review screen's reading of them: the shift is
laid before the steps after the sync, the engine does not run again, and the checks are made on the shifted lines."""

from __future__ import annotations

import json
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, ClassVar

import pytest

from showrunner.app.batches.edits import EditLayer
from showrunner.app.jobs.approval import approve, waiting
from showrunner.app.jobs.preview import preview
from showrunner.app.jobs.results import ResultStore, subtitle_key
from showrunner.app.jobs.run import create_job, run_job
from showrunner.app.jobs.stages import CleanupSets, SubtitlesStage
from showrunner.app.jobs.store import JobStore, StepState
from showrunner.app.profiles import registered  # noqa: F401
from showrunner.app.profiles.profile import Profile
from showrunner.app.review.actions import LineActions
from showrunner.app.review.syncs import SyncState, run_shifts, shift_all, sync_state, voiced, with_file_shifts
from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.core.language import Language
from showrunner.core.media import Episode, MediaFile, MediaItem, SubtitleFile
from showrunner.core.track import AudioProperties, SubtitleProperties, Track, TrackKind, VideoProperties
from showrunner.stages.subtitles import (
    FinishedSubtitle,
    Lines,
    Output,
    StepKind,
    SubtitlePlan,
    SubtitlesOptions,
    SyncEngine,
)
from showrunner.stages.subtitles.options import Approval
from showrunner.stages.subtitles.plan import with_shifts
from showrunner.stages.subtitles.starts import FRAME
from showrunner.stages.subtitles.sync import SEARCH, Stretches, shift_runner, sync_runner
from showrunner.stages.subtitles.work import StepWork
from showrunner.tools.sync import IN_SYNC_BELOW, UNSURE_BELOW, Setting, SyncOutcome, SyncRequest

TRACKS = (
    Track(0, TrackKind.VIDEO, "V_MPEGH/ISO/HEVC", video=VideoProperties(1920, 1080)),
    Track(1, TrackKind.AUDIO, "A_EAC3", Language("eng"), audio=AudioProperties(6)),
    Track(2, TrackKind.SUBTITLE, "S_TEXT/UTF8", Language("eng"), subtitle=SubtitleProperties()),
)
SAID = [Cue(at, at + 2.0, f"Line {n}") for n in range(70) if (at := 5.0 + 10.0 * n + 0.6 * ((n * 7) % 5))]


def off(stretches: Stretches) -> list[Cue]:
    """What is said, with the lines that start in each stretch off by its shift, so that shift lays them right."""
    by = [next((-s for start, end, s in stretches if start <= cue.start < end), 0.0) for cue in SAID]
    return [Cue(cue.start + b, cue.end + b, cue.text) for cue, b in zip(SAID, by, strict=True)]


class Engine:
    """Stands in for an engine: moves every line later by `offset`."""

    name: ClassVar[str] = "ffsubsync"
    settings: ClassVar[tuple[Setting, ...]] = ()
    defaults: ClassVar[dict[str, str]] = {IN_SYNC_BELOW: "0.3", UNSURE_BELOW: "0.1"}
    audio = True

    def __init__(self, offset: float) -> None:
        self.calls, self.offset, self.score = 0, offset, 0.5

    def sync(self, request: SyncRequest) -> SyncOutcome:
        self.calls += 1
        moved = [Cue(c.start + self.offset, c.end + self.offset, c.text) for c in read_cues(request.subtitle)]
        write_cues(request.output, moved)
        return SyncOutcome(self.offset, score=self.score, length=700.0)


def reading(work: StepWork, cancel: threading.Event | None) -> None:
    write_cues(work.output, SAID)


def starting(work: StepWork, cancel: threading.Event | None) -> None:
    """Stands in for the starts step: the reference as it is, and the map of what is said."""
    assert work.source is not None
    assert work.reference is not None
    heard = bytearray(round(720 / FRAME))
    for cue in SAID:
        heard[round(cue.start / FRAME) : round(cue.end / FRAME)] = b"\x01" * round(2.0 / FRAME)
    work.reference.parent.mkdir(parents=True, exist_ok=True)
    work.reference.write_bytes(bytes(heard))
    write_cues(work.output, read_cues(work.source))


@dataclass
class Setup:
    item: MediaItem
    profile: Profile
    engine: Engine
    results: ResultStore
    layer: EditLayer = field(default_factory=EditLayer)
    resplit: list[list[Cue]] = field(default_factory=list)  # what the re-split was given, each time it ran

    def _resplit(self, work: StepWork, cancel: threading.Event | None) -> None:
        assert work.source is not None
        self.resplit.append(read_cues(work.source))
        write_cues(work.output, self.resplit[-1])

    def _edits(self, video: Path, finished: FinishedSubtitle) -> Any:
        held = self.layer.of(subtitle_key(video, finished))
        return held.edits, held.declines, held.rounds, held.shifts

    @property
    def stage(self) -> SubtitlesStage:
        runners = {
            StepKind.READ: reading,
            StepKind.STARTS: starting,
            StepKind.SYNC: sync_runner({"ffsubsync": self.engine}),
            StepKind.SHIFT: shift_runner,
            StepKind.RESPLIT: self._resplit,
        }
        return SubtitlesStage(self.results, runners, CleanupSets(), edits=self._edits)

    def apply(self) -> SubtitlePlan:
        for written in self.item.file.path.parent.glob("*_cleaned*.srt"):
            written.unlink()
        plan = self.stage.plan(self.item, self.profile)
        assert self.stage.apply(plan, None).ok
        assert isinstance(plan.plan, SubtitlePlan)
        return plan.plan

    def state(self, plan: SubtitlePlan) -> SyncState:
        finished = self.finished(plan)
        run_shifts(self.results, plan, finished)
        state = sync_state(self.results, plan, finished, self.held(plan).shifts)
        assert state is not None
        return state

    def held(self, plan: SubtitlePlan) -> Any:
        return self.layer.of(subtitle_key(plan.video, plan.finished[0]))

    def finished(self, plan: SubtitlePlan) -> FinishedSubtitle:
        return with_shifts(plan.finished[0], self.held(plan).shifts)

    def shift(self, plan: SubtitlePlan, shifts: Sequence[Any]) -> SyncState:
        state = self.state(plan)
        after = with_file_shifts(self.held(plan), state, shifts, plan.finished[0])
        self.layer.set(subtitle_key(plan.video, plan.finished[0]), after)
        return self.state(plan)


def setup(tmp_path: Path, stretches: Stretches, moved: float = 2.0, **options: Any) -> Setup:
    video = tmp_path / "Show Name - S01E01.mkv"
    video.write_bytes(b"matroska")
    paired = tmp_path / "Show Name - S01E01.tr.srt"
    write_cues(paired, [Cue(c.start - moved, c.end - moved, c.text) for c in off(stretches)])
    item = MediaItem(
        Episode("Show Name", 1, 1),
        MediaFile(video, "matroska", tracks=TRACKS),
        (SubtitleFile(paired, Language("tur")),),
    )
    given = SubtitlesOptions(sync=SyncEngine.FFSUBSYNC, output=Output.NEW_FILE, **options)
    profile = Profile.defaults("Test").with_options("subtitles", given)
    return Setup(item, profile, Engine(moved), ResultStore(tmp_path / "results"))


TWO = ((120.0, 240.0, 1.2), (480.0, 600.0, -2.1))


def test_a_shift_is_laid_before_the_re_split_and_the_engine_does_not_run_again(tmp_path: Path) -> None:
    given = setup(tmp_path, TWO, lines=Lines.BY_TIMING)
    plan = given.apply()
    before = given.results.output(plan, plan.finished[0], 0).read_bytes()
    state = given.state(plan)
    assert [(s.start, s.end, s.by, len(s.lines)) for s in state.stretches] == [
        (120.0, 240.0, 1.2, 12),
        (480.0, 600.0, -2.1, 12),
    ]
    first = given.shift(plan, shift_all(state, state.stretches[0]))
    # One of the two left: it was marked with the other and stays so.
    assert [s.start for s in first.stretches] == [480.0]
    assert first.report.needs_look
    assert (first.shifts[0].lines, first.shifts[0].now) == (12, 0.0)
    done = given.shift(plan, shift_all(first))
    assert (done.report.needs_review, done.stretches, done.report.shifted) == (False, (), 2)
    assert (done.to_review, done.listed) == (False, True)
    # Nothing but the shift step ran so far; Apply runs the re-split, on the shifted lines.
    assert (given.engine.calls, len(given.resplit)) == (1, 1)
    plan = given.apply()
    assert (given.engine.calls, len(given.resplit)) == (1, 2)
    assert [round(c.start, 2) for c in given.resplit[1]] == [round(c.start, 2) for c in SAID]
    assert given.results.output(plan, plan.finished[0], 0).read_bytes() == before
    # Undone, the results made before are the file's again.
    given.layer.undo(subtitle_key(plan.video, plan.finished[0]))
    given.layer.undo(subtitle_key(plan.video, plan.finished[0]))
    plan = given.apply()
    assert (given.engine.calls, len(given.resplit)) == (1, 2)
    assert given.state(plan).report.needs_look


def test_a_subtitle_found_in_sync_and_kept_as_it_was_is_shifted_and_checked_as_such(tmp_path: Path) -> None:
    given = setup(tmp_path, TWO, moved=0.1)
    plan = given.apply()
    state = given.state(plan)
    assert (state.report.in_sync, len(state.stretches)) == (True, 2)
    done = given.shift(plan, shift_all(state))
    assert (done.report.in_sync, done.report.needs_review, done.report.shifted) == (True, False, 2)


def test_a_file_with_no_shift_keeps_the_steps_it_had(tmp_path: Path) -> None:
    given = setup(tmp_path, TWO)
    plan = given.apply()
    assert with_shifts(plan.finished[0], ()) is plan.finished[0]
    assert [step.kind for step in plan.finished[0].steps] == [StepKind.SYNC]


def test_a_stretch_at_the_edge_of_the_search_is_no_measurement(tmp_path: Path) -> None:
    given = setup(tmp_path, ((120.0, 240.0, 1.2), (480.0, 600.0, 1.2)))
    plan = given.apply()
    output = given.results.output(plan, plan.finished[0], 0)
    path = output.with_name(output.name + ".sync.json")
    found = json.loads(path.read_text(encoding="utf-8"))
    found["moved"] = [[start, end, SEARCH if start == 480.0 else by] for start, end, by in found["moved"]]
    path.write_text(json.dumps(found), encoding="utf-8")
    state = given.state(plan)
    assert [(s.measured, s.can_shift) for s in state.stretches] == [(True, True), (False, False)]
    assert [s.start for s in shift_all(state)] == [120.0]


def test_a_stretch_whose_lines_moved_with_another_is_not_shifted_again(tmp_path: Path) -> None:
    given = setup(tmp_path, TWO)
    plan = given.apply()
    state = given.state(plan)
    speech = state.stretches[0]
    pairs = replace(speech, start=130.0, end=230.0, by=1.3, pairs=True)
    made = shift_all(replace(state, stretches=(speech, pairs)))
    assert [(s.pairs, s.by) for s in made] == [(True, 1.3)]


def test_edits_follow_a_shift_and_come_back_with_it(tmp_path: Path) -> None:
    given = setup(tmp_path, TWO)
    plan = given.apply()
    key = subtitle_key(plan.video, plan.finished[0])
    actions = LineActions(given.layer)
    base = read_cues(given.results.final(plan, plan.finished[0]))
    assert actions.edit(key, base, 13, "Mine")
    state = given.state(plan)
    given.shift(plan, shift_all(state))
    shifted = read_cues(given.results.final(plan, given.finished(plan)))
    laid = actions.laid(key, shifted)
    assert laid.unmatched == ()
    assert (laid.cues[13].text, laid.cues[13].start) == ("Mine", shifted[13].start)
    assert shifted[13].start == pytest.approx(base[13].start + 1.2)
    # One undo takes back the shift and the move of the edit.
    assert actions.undo(key)
    assert actions.laid(key, base).cues[13].text == "Mine"
    assert given.held(plan).shifts == ()


def test_an_old_shift_is_not_laid_on_another_result(tmp_path: Path) -> None:
    given = setup(tmp_path, TWO)
    plan = given.apply()
    given.shift(plan, shift_all(given.state(plan)))
    given.engine.offset = 2.5
    given.results = ResultStore(tmp_path / "again")  # worked again from scratch
    plan = given.apply()
    assert given.engine.calls == 2
    state = given.state(plan)
    assert [held.laid for held in state.shifts] == [False, False]
    assert (state.unlaid, state.to_review, state.report.shifted) == (True, True, 0)
    assert not any(state.shifted.moves)
    synced = [cue.start for cue in read_cues(given.results.output(plan, plan.finished[0], 0))]
    assert [cue.start for cue in read_cues(given.results.final(plan, plan.finished[0]))] == synced


def test_accept_takes_the_shifted_sync(tmp_path: Path) -> None:
    given = setup(tmp_path, TWO)
    plan = given.apply()
    state = given.state(plan)
    given.shift(plan, shift_all(state, state.stretches[0]))
    assert given.results.accept_sync(plan, given.finished(plan))
    assert not given.state(plan).to_review
    # The shift undone, the sync alone was never accepted.
    given.shift(plan, [])
    assert given.state(plan).to_review


def test_a_file_that_waits_is_made_again_with_its_shifts_and_waits_once_more(tmp_path: Path) -> None:
    given = setup(tmp_path, TWO, approval=Approval.EVERY)
    store = JobStore(tmp_path / "jobs.sqlite3")
    job = create_job(store, preview([given.item], given.profile, (given.stage,)), given.profile, (given.stage,))

    def run() -> list[StepState]:
        return [r.state for r in run_job(store, job, (given.stage,), read=lambda path: given.item.file).steps]

    assert run() == [StepState.HELD]
    (file,) = waiting(store)
    given.shift(file.plan, shift_all(given.state(file.plan)))
    assert not approve(store, given.results, file, given._edits)
    assert run() == [StepState.HELD]
    assert given.engine.calls == 1
    (file,) = waiting(store)
    assert [step.kind for step in file.plan.finished[0].steps] == [StepKind.SYNC, StepKind.SHIFT]
    assert approve(store, given.results, file, given._edits)
    assert run() == [StepState.DONE]
    written = next(p for p in tmp_path.glob("*.srt") if p != given.item.subtitles[0].path)
    assert [round(c.start, 2) for c in read_cues(written)] == [round(c.start, 2) for c in SAID]


def test_the_voice_runs_between_two_times() -> None:
    assert voiced(bytes([0, 1, 1, 0, 1]), 0.0, 1.0) == [(0.01, 0.03), (0.04, 0.05)]
    assert voiced(b"", 0.0, 1.0) == []
