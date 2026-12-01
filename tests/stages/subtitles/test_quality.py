"""The quality checks of a finished subtitle: reading speed, time on screen and overlaps, and the kept report."""

from __future__ import annotations

import json
from pathlib import Path

from showrunner.app.jobs.results import ResultStore
from showrunner.app.jobs.stages import keep_quality
from showrunner.core.cue import Cue, write_cues
from showrunner.stages.subtitles.quality import QualityReport, characters, check, read_report, report_path


def test_characters_leave_out_spaces_line_breaks_and_styling() -> None:
    assert characters("{\\i1}Hello there,\nfriend{\\i0}") == len("Hellothere,friend")


def test_a_cue_over_25_characters_a_second_is_too_fast() -> None:
    cues = [Cue(0.0, 2.0, "x" * 50), Cue(3.0, 5.0, "x" * 51), Cue(6.0, 6.0, "x"), Cue(7.0, 7.0, "")]
    assert check(cues).too_fast == (1, 2)


def test_a_cue_under_a_second_is_too_short() -> None:
    cues = [Cue(0.0, 1.0, "Yes."), Cue(2.0, 2.9, "No.")]
    assert check(cues).too_short == (1,)


def test_an_overlap_is_marked_on_the_earlier_cue() -> None:
    cues = [Cue(0.0, 2.0, "One."), Cue(1.5, 3.0, "Two."), Cue(3.0, 4.5, "Three.")]
    assert check(cues).overlaps == (0,)


def test_a_clean_subtitle_has_no_problems() -> None:
    assert check([Cue(0.0, 2.0, "Hello."), Cue(2.5, 4.0, "Bye.")]).problems == 0


def test_the_report_is_kept_beside_the_result_and_an_older_revision_is_not_read(tmp_path: Path) -> None:
    result = tmp_path / "result.srt"
    assert read_report(result) is None
    report_path(result).write_text(json.dumps({"too_fast": [1], "revision": 0}), encoding="utf-8")
    assert read_report(result) is None


def test_the_report_is_made_once_for_a_result_and_again_when_it_changes(tmp_path: Path) -> None:
    store = ResultStore(tmp_path)
    result = tmp_path / "result.srt"
    write_cues(result, [Cue(0.0, 0.5, "Hi."), Cue(1.0, 3.0, "Fine.")])
    keep_quality(store, result, None)
    assert read_report(result) == QualityReport(too_short=(0,))
    # A kept report is reused while the result is as it was.
    report_path(result).write_text(json.dumps({"overlaps": [5], "revision": 2}), encoding="utf-8")
    keep_quality(store, result, None)
    assert read_report(result) == QualityReport(overlaps=(5,))
    write_cues(result, [Cue(0.0, 2.0, "Hi."), Cue(1.0, 3.0, "Fine.")])
    keep_quality(store, result, None)
    assert read_report(result) == QualityReport(overlaps=(0,))


def test_a_report_made_with_other_limits_is_made_again(tmp_path: Path) -> None:
    store = ResultStore(tmp_path)
    result = tmp_path / "result.srt"
    write_cues(result, [Cue(0.0, 0.8, "Hi."), Cue(3.0, 5.0, "Fine.")])
    keep_quality(store, result, None)
    assert read_report(result) == QualityReport(too_short=(0,))
    assert read_report(result, (0.5, 25.0)) is None
    keep_quality(store, result, None, (0.5, 25.0))
    assert read_report(result, (0.5, 25.0)) == QualityReport(shortest=0.5)
