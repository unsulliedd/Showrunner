"""The user's edits in the plans and in Apply: a planned change until written, laid over the kept result without
rewriting it, beside the video in place of the app's own earlier file or as the next free number."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from showrunner.app.jobs.preview import preview
from showrunner.app.jobs.stages import PlanState, SubtitlesStage, TracksStage
from showrunner.app.jobs.store import JobStore, StepState
from showrunner.core.cue import Cue, write_cues
from showrunner.core.language import Language
from showrunner.core.media import SubtitleFile
from showrunner.stages.subtitles import Output, StepKind
from showrunner.stages.subtitles.edits import Anchor, Decline, Edit

from .test_subtitles import CLEANUP, ENGINES, Bin, beside, final, mux_stage, run, setup, texts  # noqa: F401

EDIT = Edit((Anchor(1.0, 2.0, "MERHABA"),), (Cue(1.0, 2.0, "Merhaba!"),))
CLEANED = "Show Name - S01E01_cleaned.tr.srt"


def edited(edits=(EDIT,), declines=frozenset()):
    return lambda video, finished: (tuple(edits), frozenset(declines))


def stages_with(engines, results, recycle, edits):
    return (
        TracksStage(),
        SubtitlesStage(results, dict.fromkeys(ENGINES, engines), CLEANUP, recycle=recycle, edits=edits),
    )


def written_item(item, tmp_path: Path):
    return replace(item, subtitles=(*item.subtitles, SubtitleFile(tmp_path / CLEANED, Language("tur"))))


def test_an_edit_on_a_written_file_replaces_the_apps_own_earlier_file(setup, tmp_path: Path) -> None:  # noqa: F811 (the fixture)
    item, _, engines, results = setup
    profile, recycle = beside(Output.NEW_FILE), Bin(tmp_path / "bin")
    jobs = JobStore(tmp_path / "jobs.sqlite3")
    assert run(jobs, item, profile, stages_with(engines, results, recycle, None)) == (StepState.DONE, "")
    again = written_item(item, tmp_path)
    given = stages_with(engines, results, recycle, edited())
    (file,) = preview([again], profile, given).files
    plan = file.plan_for("subtitles")
    assert plan is not None
    assert plan.state is PlanState.CHANGES
    (finished,) = plan.plan.finished
    assert (finished.target, finished.overwrites, finished.edits) == (tmp_path / CLEANED, True, (EDIT,))
    kept = final(item, profile, results)
    assert run(jobs, again, profile, given) == (StepState.DONE, "")
    assert texts(tmp_path / CLEANED) == ["Merhaba!"]
    assert texts(tmp_path / "bin" / CLEANED) == ["MERHABA"]
    assert texts(kept) == ["MERHABA"]  # the kept result is never rewritten
    (file,) = preview([again], profile, given).files
    assert file.writes == ()


def test_an_edit_on_a_file_changed_by_hand_is_written_as_the_next_free_number(setup, tmp_path: Path) -> None:  # noqa: F811 (the fixture)
    item, _, engines, results = setup
    profile, recycle = beside(Output.NEW_FILE), Bin(tmp_path / "bin")
    jobs = JobStore(tmp_path / "jobs.sqlite3")
    run(jobs, item, profile, stages_with(engines, results, recycle, None))
    write_cues(tmp_path / CLEANED, [Cue(1.0, 2.0, "by hand")])
    again = written_item(item, tmp_path)
    given = stages_with(engines, results, recycle, edited())
    assert run(jobs, again, profile, given) == (StepState.DONE, "")
    assert texts(tmp_path / CLEANED) == ["by hand"]
    assert texts(tmp_path / "Show Name - S01E01_cleaned (2).tr.srt") == ["Merhaba!"]


def test_the_new_file_takes_the_edited_subtitle_and_the_report_counts_it(setup) -> None:  # noqa: F811 (the fixture)
    item, profile, _engines, results = setup
    mux = mux_stage(results, ENGINES)
    without = mux.plan(item, profile).plan.tracks[-1].content
    with_edits = replace(mux, edits=edited()).plan(item, profile).plan.tracks[-1].content
    assert without == final(item, profile, results)
    assert with_edits != without
    assert with_edits.parent == without.parent


def test_a_declined_cleanup_change_runs_the_files_clean_step_again(setup, tmp_path: Path) -> None:  # noqa: F811 (the fixture)
    item, _, engines, results = setup
    profile, recycle = beside(Output.NEW_FILE), Bin(tmp_path / "bin")
    jobs = JobStore(tmp_path / "jobs.sqlite3")
    run(jobs, item, profile, stages_with(engines, results, recycle, None))
    assert engines.ran[StepKind.CLEAN] == 1
    declined = edited((), {Decline("Hearing impaired", "merhaba")})
    (file,) = preview([written_item(item, tmp_path)], profile, stages_with(engines, results, recycle, declined)).files
    plan = file.plan_for("subtitles")
    assert plan is not None
    assert plan.state is PlanState.CHANGES
    run(jobs, written_item(item, tmp_path), profile, stages_with(engines, results, recycle, declined))
    assert engines.ran[StepKind.CLEAN] == 2


def test_a_second_edit_and_a_revert_after_apply_replace_the_same_file(setup, tmp_path: Path) -> None:  # noqa: F811 (the fixture)
    item, _, engines, results = setup
    profile, recycle = beside(Output.NEW_FILE), Bin(tmp_path / "bin")
    jobs = JobStore(tmp_path / "jobs.sqlite3")
    run(jobs, item, profile, stages_with(engines, results, recycle, None))
    again = written_item(item, tmp_path)
    run(jobs, again, profile, stages_with(engines, results, recycle, edited()))
    second = Edit((Anchor(1.0, 2.0, "MERHABA"),), (Cue(1.0, 2.0, "Selam!"),))
    assert run(jobs, again, profile, stages_with(engines, results, Bin(tmp_path / "bin2"), edited((second,)))) == (
        StepState.DONE,
        "",
    )
    assert texts(tmp_path / CLEANED) == ["Selam!"]
    assert run(jobs, again, profile, stages_with(engines, results, Bin(tmp_path / "bin3"), None)) == (
        StepState.DONE,
        "",
    )
    assert texts(tmp_path / CLEANED) == ["MERHABA"]
    assert not (tmp_path / "Show Name - S01E01_cleaned (2).tr.srt").exists()


def test_the_quality_report_counts_an_edit_before_it_is_written(setup, tmp_path: Path) -> None:  # noqa: F811 (the fixture)
    item, _, engines, results = setup
    profile = beside(Output.NEW_FILE)
    run(JobStore(tmp_path / "jobs.sqlite3"), item, profile, stages_with(engines, results, Bin(tmp_path / "bin"), None))
    work = SubtitlesStage(results, dict.fromkeys(ENGINES, engines), CLEANUP).plan(item, profile).plan
    (finished,) = work.finished
    assert results.quality_report(work, finished).too_short == ()
    short = Edit((Anchor(1.0, 2.0, "MERHABA"),), (Cue(1.0, 1.3, "MERHABA"),))
    assert results.quality_report(work, replace(finished, edits=(short,))).too_short == (0,)
