"""The words step of a job: where a re-split reads them, the whole track is heard once per video after the starts step,
as a phase of its own; a file with syncs alone hears only its reference's holes, and nothing where it has none. The
words are given to the syncs and re-splits, kept, and part of their key; a model that does not open is tried again
on the next run. Without the speech-to-text model nothing is heard and the rest goes on as before."""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from tests.app.jobs.test_starts_step import Engines, apply, setup  # noqa: F401

from showrunner.app.jobs import stages as stages_module
from showrunner.app.jobs.stages import CleanupSets, SubtitlesStage, subtitle_phases
from showrunner.core.language import Language
from showrunner.stages.subtitles import Lines, StepKind, SubtitlePlan
from showrunner.stages.subtitles.words import Heard, HeardWord, read_heard, write_heard

HOLE = ((5.0, 9.0),)


class Hearing:
    """Hears one word, or fails as a model that does not open, while `broken`."""

    def __init__(self) -> None:
        self.runs: list[tuple[int, int | None, str | None, tuple[tuple[float, float], ...], bool]] = []
        self.broken = False

    def __call__(
        self,
        video: Path,
        audio: int,
        channels: int | None,
        holes: Sequence[tuple[float, float]],
        language: Language | None,
        output: Path,
        cancel: threading.Event | None,
        progress: Callable[[float], None] | None,
        whole: bool = True,
    ) -> bool:
        self.runs.append((audio, channels, language.alpha3 if language else None, tuple(holes), whole))
        if self.broken:
            write_heard(output, Heard(failed="model.bin is missing"))
            return False
        write_heard(output, Heard((HeardWord("Hello", 1.4, 1.8),) if whole else ()))
        return True


class Given(Engines):
    """Notes the words each step was given."""

    def __init__(self) -> None:
        super().__init__()
        self.words: list[tuple[StepKind, Path | None]] = []

    def __call__(self, work, cancel) -> None:  # type: ignore[no-untyped-def]
        if work.step.kind is not StepKind.READ:
            self.words.append((work.step.kind, work.words))
        super().__call__(work, cancel)


def hearing_stage(stage: SubtitlesStage, engines: Engines, hearing: Hearing | None) -> SubtitlesStage:
    runners = {**stage.runners, StepKind.READ: engines, StepKind.SYNC: engines, StepKind.RESPLIT: engines}
    return SubtitlesStage(stage.results, runners, CleanupSets(), speech=hearing)


def resplit(profile):  # type: ignore[no-untyped-def]
    return profile.with_options("subtitles", replace(profile.for_stage("subtitles"), lines=Lines.BY_TIMING))


def test_a_resplit_hears_the_whole_track_once_after_the_starts(setup) -> None:  # noqa: F811
    item, profile, _, stage, _ = setup
    engines, hearing = Given(), Hearing()
    stage = hearing_stage(stage, engines, hearing)
    assert StepKind.WORDS in stage.available
    plan = apply(stage, item, resplit(profile))
    assert plan.reference is not None
    assert plan.reference.words
    assert subtitle_phases(plan) == ("reference", "starts", "words", "sync", "resplit")
    found = stage.results.words(plan, stage.results.speech(plan))
    assert engines.words == [(StepKind.SYNC, found), (StepKind.RESPLIT, found)]
    assert read_heard(found) == Heard((HeardWord("Hello", 1.4, 1.8),))
    assert hearing.runs == [(0, 6, "eng", (), True)]
    apply(stage, item, resplit(profile))
    assert len(hearing.runs) == 1  # kept, and the steps with it


def test_syncs_alone_hear_only_the_holes_in_the_phase_of_the_starts(setup, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    item, profile, _, stage, _ = setup
    monkeypatch.setattr(stages_module, "holes", lambda cues, speech: HOLE)
    engines, hearing = Given(), Hearing()
    stage = hearing_stage(stage, engines, hearing)
    plan = apply(stage, item, profile)
    assert subtitle_phases(plan) == ("reference", "starts", "sync")
    assert hearing.runs == [(0, 6, "eng", HOLE, False)]
    found = stage.results.words(plan, stage.results.speech(plan), whole=False)
    assert engines.words == [(StepKind.SYNC, found)]
    # Re-split later: the holes alone are not the whole track, which is heard then.
    plan = apply(stage, item, resplit(profile))
    assert hearing.runs[1] == (0, 6, "eng", HOLE, True)
    assert engines.words[-1] == (StepKind.RESPLIT, stage.results.words(plan, stage.results.speech(plan)))


def test_syncs_alone_with_no_holes_hear_nothing(setup) -> None:  # noqa: F811
    item, profile, _, stage, _ = setup
    engines, hearing = Given(), Hearing()
    stage = hearing_stage(stage, engines, hearing)
    plan = apply(stage, item, profile)
    assert subtitle_phases(plan) == ("reference", "starts", "sync")
    assert hearing.runs == []
    assert engines.words == [(StepKind.SYNC, None)]
    speech = stage.results.speech(plan)
    assert not stage.results.words(plan, speech, whole=False).exists()
    assert not stage.results.words(plan, speech).exists()


def test_a_model_that_does_not_open_is_tried_again_and_the_steps_read_why(setup) -> None:  # noqa: F811
    item, profile, _, stage, _ = setup
    engines, hearing = Given(), Hearing()
    hearing.broken = True
    stage = hearing_stage(stage, engines, hearing)
    plan = apply(stage, item, resplit(profile))
    assert read_heard(engines.words[0][1]) == Heard(failed="model.bin is missing")
    hearing.broken = False
    apply(stage, item, resplit(profile))
    assert len(hearing.runs) == 2
    assert engines.ran[StepKind.RESPLIT] == 2  # made again with the words heard
    assert read_heard(stage.results.words(plan, stage.results.speech(plan))) == Heard((HeardWord("Hello", 1.4, 1.8),))


def test_without_the_model_nothing_is_heard_and_the_key_is_as_before(setup) -> None:  # noqa: F811
    item, profile, _, stage, _ = setup
    engines = Given()
    plain = hearing_stage(stage, engines, None)
    plan = apply(plain, item, resplit(profile))
    assert plan.reference is not None
    assert not plan.reference.words
    assert subtitle_phases(plan) == ("reference", "starts", "sync", "resplit")
    assert engines.words == [(StepKind.SYNC, None), (StepKind.RESPLIT, None)]
    heard = hearing_stage(stage, Given(), Hearing()).plan(item, resplit(profile)).plan
    assert isinstance(heard, SubtitlePlan)
    # The words are in the key of the steps that read them: their results are made again when the model comes.
    finished = plan.finished[0]
    assert plain.results.output(plan, finished, 0) != plain.results.output(heard, heard.finished[0], 0)
    assert plain.results.output(replace(heard, reference=plan.reference), finished, 0) == plain.results.output(
        plan, finished, 0
    )


def heard_off(profile):  # type: ignore[no-untyped-def]
    subtitles = resplit(profile).for_stage("subtitles")
    return profile.with_options("subtitles", replace(subtitles, lines_settings={"timing.heard": "off"}))


def test_don_t_use_hears_no_track_and_still_hears_the_holes(setup, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    item, profile, _, stage, _ = setup
    monkeypatch.setattr(stages_module, "holes", lambda cues, speech: HOLE)
    engines, hearing = Given(), Hearing()
    stage = hearing_stage(stage, engines, hearing)
    plan = apply(stage, item, heard_off(profile))
    assert subtitle_phases(plan) == ("reference", "starts", "sync", "resplit")
    assert hearing.runs == [(0, 6, "eng", HOLE, False)]
    holes_only = stage.results.words(plan, stage.results.speech(plan), whole=False)
    assert engines.words == [(StepKind.SYNC, holes_only), (StepKind.RESPLIT, None)]


def test_don_t_use_with_no_holes_hears_nothing(setup) -> None:  # noqa: F811
    item, profile, _, stage, _ = setup
    engines, hearing = Given(), Hearing()
    stage = hearing_stage(stage, engines, hearing)
    apply(stage, item, heard_off(profile))
    assert hearing.runs == []
    assert engines.words == [(StepKind.SYNC, None), (StepKind.RESPLIT, None)]


def test_the_setting_changes_the_resplit_s_key_and_no_other(setup) -> None:  # noqa: F811
    item, profile, _, stage, _ = setup
    stage = hearing_stage(stage, Given(), Hearing())
    used = stage.plan(item, resplit(profile)).plan
    off = stage.plan(item, heard_off(profile)).plan
    assert isinstance(used, SubtitlePlan)
    assert isinstance(off, SubtitlePlan)
    store = stage.results
    sync_used, resplit_used = (store.output(used, used.finished[0], index) for index in (0, 1))
    sync_off, resplit_off = (store.output(off, off.finished[0], index) for index in (0, 1))
    assert sync_used == sync_off
    assert resplit_used != resplit_off
