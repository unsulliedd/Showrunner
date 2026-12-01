"""Where the quality report shows: the Preview subtitle lines, the job's result and the files that need a look."""

from __future__ import annotations

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from showrunner.app.jobs.results import ResultStore
from showrunner.app.jobs.run import JobResult
from showrunner.app.jobs.stages import PlanState, StagePlan
from showrunner.app.library.library import Library
from showrunner.core.language import Language
from showrunner.core.track import SubtitleProperties, Track, TrackKind
from showrunner.stages.subtitles import FinishedSubtitle, ReferenceTrack, Source, Step, StepKind, SubtitlePlan
from showrunner.stages.subtitles.quality import QualityReport
from showrunner.stages.subtitles.quality import write_report as write_quality
from showrunner.stages.subtitles.translate import TranslateReport
from showrunner.stages.subtitles.translate import write_report as write_translation
from showrunner.ui.quick import preview
from showrunner.ui.quick.jobs import quality_text
from showrunner.ui.quick.preview import quality_found, quality_looks
from showrunner.ui.quick.window import WindowController

from .test_choices import open_season, settle
from .test_sync_review import first_file, plan_line, subtitle_job

ENGLISH = Track(2, TrackKind.SUBTITLE, "S_TEXT/UTF8", Language("eng"), subtitle=SubtitleProperties())
TURKISH = FinishedSubtitle(
    Source.TRANSLATION, Language("tur"), (Step(StepKind.TRANSLATE, model="sample:9b"), Step(StepKind.CLEAN)), "srt"
)
PLAN = SubtitlePlan(Path("Show.mkv"), (TURKISH,), ReferenceTrack(ENGLISH))


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ResultStore:
    monkeypatch.setattr(preview, "results_dir", lambda: tmp_path)
    return ResultStore(tmp_path)


def keep(store: ResultStore, found: QualityReport) -> None:
    result = store.final(PLAN, TURKISH)
    result.parent.mkdir(parents=True, exist_ok=True)
    write_quality(result, found)


class Preview:
    def plan_for(self, stage: str) -> StagePlan | None:
        return StagePlan("subtitles", PlanState.CHANGES, PLAN) if stage == "subtitles" else None


def test_the_findings_are_counted_in_words() -> None:
    assert quality_found(QualityReport()) == ""
    assert quality_found(QualityReport(too_fast=(1, 4, 9), overlaps=(2,))) == (
        "3 cues too fast to read · 1 cue overlaps the next"
    )


def test_the_job_and_review_say_what_the_checks_found(store: ResultStore) -> None:
    def quality_rows() -> list[str]:
        rows = preview._subtitle_lines(Preview(), False)  # type: ignore[arg-type]
        return [str(row["text"]) for row in rows if row["label"] == "Quality"]

    assert quality_text(PLAN) == []
    assert quality_rows() == []
    keep(store, QualityReport())
    assert quality_text(PLAN) == []
    assert quality_rows() == []
    keep(store, QualityReport(too_short=(0, 1)))
    assert quality_text(PLAN) == ["Turkish subtitle: 2 cues too short on screen"]
    assert quality_rows() == ["Turkish needs a look: 2 cues too short on screen"]


def test_a_file_needs_a_look_for_a_finding_or_a_window_that_fell_back(store: ResultStore) -> None:
    assert not quality_looks(PLAN)
    keep(store, QualityReport())
    assert not quality_looks(PLAN)
    write_translation(store.output(PLAN, TURKISH, 0), TranslateReport("sample:9b", 4, 4, fell_back=(2,)))
    assert quality_looks(PLAN)
    write_translation(store.output(PLAN, TURKISH, 0), TranslateReport("sample:9b", 4, 4))
    keep(store, QualityReport(overlaps=(3,)))
    assert quality_looks(PLAN)


def test_a_run_s_findings_show_in_the_file_list_the_lines_panel_and_the_library(
    engines: WindowController, library: Library, qtbot: QtBot, store: ResultStore
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    controller.set_subtitle_choice("output", "new-file")
    controller.set_subtitle_choice("sync", "ffsubsync")
    settle(controller, qtbot)
    file, work = first_file(controller)
    path = file.item.file.path
    job = subtitle_job(file, work)
    job.finish(JobResult(()), 2.0)
    assert job.looks() == set()
    assert controller.lines_panel._build()["quality"] == []
    result = store.final(work, work.finished[0])
    result.parent.mkdir(parents=True, exist_ok=True)
    write_quality(result, QualityReport(too_fast=(4,)))
    assert job.looks() == {path}
    assert job.view(3.0)["rows"][0]["review"] == ["Turkish subtitle: 1 cue too fast to read"]
    assert controller.lines_panel._build()["quality"] == [
        {"text": "Turkish subtitle: 1 cue too fast to read", "look": True}
    ]
    controller.set_setting("ffsubsync.unsure_below", "0.2")  # plans again, so the file list reads the report
    settle(controller, qtbot)
    line = plan_line(controller)
    assert (line["found"].endswith("1 cue too fast to read"), line["review"]) == (True, True)


def test_a_kind_switched_off_in_settings_is_counted_but_no_longer_needs_a_look(
    engines: WindowController, library: Library, qtbot: QtBot, store: ResultStore
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    controller.set_subtitle_choice("output", "new-file")
    controller.set_subtitle_choice("sync", "ffsubsync")
    settle(controller, qtbot)
    file, work = first_file(controller)
    job = subtitle_job(file, work)
    job.finish(JobResult(()), 2.0)
    result = store.final(work, work.finished[0])
    result.parent.mkdir(parents=True, exist_ok=True)
    write_quality(result, QualityReport(too_fast=(4,)))
    assert controller.settings.flags == dict.fromkeys(("too_fast", "too_short", "overlaps", "ai_fell_back"), True)
    controller.settings.set_flag("too_fast", False)
    settle(controller, qtbot)
    assert controller.settings.flags["too_fast"] is False
    assert job.looks() == set()
    row = job.view(3.0)["rows"][0]
    assert ("Turkish subtitle: 1 cue too fast to read" in row["result"], row["review"]) == (True, [])
    quality = controller.lines_panel._build()["quality"]
    assert quality == [{"text": "Turkish subtitle: 1 cue too fast to read", "look": False}]
    line = plan_line(controller)
    assert (line["found"].endswith("1 cue too fast to read"), line["review"]) == (True, False)
    review_text = [str(r["text"]) for r in preview._subtitle_lines(file, False) if r["label"] == "Quality"]
    assert review_text == ["Turkish: 1 cue too fast to read"]
    # An AI window that fell back counts only while its switch is on.
    translated = store.output(PLAN, TURKISH, 0)
    translated.parent.mkdir(parents=True, exist_ok=True)
    write_translation(translated, TranslateReport("sample:9b", 4, 4, fell_back=(2,)))
    assert quality_looks(PLAN)
    controller.settings.set_flag("ai_fell_back", False)
    assert not quality_looks(PLAN)
