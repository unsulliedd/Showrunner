"""A subtitle written beside the video against a reference, after Apply: its kept result is still found, a rerun plans
nothing, and an edit replaces the written file."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from showrunner.app.jobs.stages import PlanState
from showrunner.app.profiles.profile import Profile
from showrunner.core.cue import Cue, read_cues
from showrunner.core.language import Language
from showrunner.core.media import SubtitleFile
from showrunner.stages.subtitles import Lines, SubtitlePlan
from showrunner.stages.subtitles.edits import Anchor, Edit

from .test_resplit_step import OPTIONS, TWO, item, stage

WRITTEN = "Show Name - S01E01_cleaned.tr.srt"


def test_after_apply_the_written_subtitle_keeps_its_result_and_an_edit_replaces_the_file(tmp_path: Path) -> None:
    profile = Profile.defaults("Test").with_options("subtitles", replace(OPTIONS, lines=Lines.BY_TIMING))
    found = stage(tmp_path, None, ai=None)
    made = item(tmp_path, TWO)
    assert found.apply(found.plan(made, profile), None).ok
    again = replace(made, subtitles=(*made.subtitles, SubtitleFile(tmp_path / WRITTEN, Language("tur"))))
    plan = found.plan(again, profile)
    work = plan.plan
    assert isinstance(work, SubtitlePlan)
    assert (plan.state, work.finished) == (PlanState.UNCHANGED, ())
    (earlier,) = work.written_earlier
    assert work.reference is not None  # the reference the written subtitle was made against
    result = found.results.final(work, earlier)
    assert [c.text for c in read_cues(result)] == ["bir0.", "iki0 üç0.", "bir1.", "iki1 üç1."]
    report = found.results.quality_report(work, earlier)
    assert report is not None
    first = read_cues(result)[0]
    edit = Edit((Anchor.of(first),), (Cue(first.start, first.end, "Bir!"),))
    # The Recycle Bin is Windows-only; the replaced file is simply removed here.
    edited = replace(found, edits=lambda video, finished: ((edit,), frozenset()), recycle=_remove)
    plan = edited.plan(again, profile)
    (finished,) = plan.plan.finished
    assert (plan.state, finished.target, finished.overwrites) == (PlanState.CHANGES, tmp_path / WRITTEN, True)
    assert edited.apply(plan, None).ok
    assert read_cues(tmp_path / WRITTEN)[0].text == "Bir!"
    assert not (tmp_path / "Show Name - S01E01_cleaned (2).tr.srt").exists()


def _remove(paths: Sequence[Path]) -> None:
    for path in paths:
        path.unlink()
